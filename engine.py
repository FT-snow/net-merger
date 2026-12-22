"""Net Merger engine: spreads connections across Wi-Fi and a USB-tethered phone."""
import asyncio
import base64
import concurrent.futures
import ctypes
import datetime
import json
import os
import re
import socket
import ssl
import struct
import subprocess
import threading
import time
import winreg
from pathlib import Path
from urllib.parse import urlsplit

import psutil

HERE = Path(os.environ["LOCALAPPDATA"]) / "NetMerger"
HERE.mkdir(exist_ok=True)
CONFIG_FILE = HERE / "config.json"
USAGE_FILE = HERE / "usage.json"
BACKUP_FILE = HERE / "proxy_backup.json"

DEFAULTS = {"port": 8899, "mobile_limit_mb": 1024, "wifi_only_sites": [], "auto_merge": True}
CONNECT_TIMEOUT = 6
SPEEDTEST_BYTES = 3_000_000
RETRY_AFTER = 20
DROP_GRACE = 10  # seconds a line may vanish before merging pauses
RETEST_WIFI_AFTER = 300
BUSY_SECONDS = 2
FAST_LINE_BIAS = 1.3  # above 1 favours the faster line, so nothing waits on the slow one
IP_UNICAST_IF = 31
MOBILE_RE = re.compile(r"NDIS|NCM|Apple Mobile|Tether|Mobile Broadband|Personal Area Network", re.I)
VIRTUAL_RE = re.compile(r"Hyper-V|Virtual|VPN|TAP-|WireGuard|Wintun|Tunnel|WARP", re.I)

DISCOVER_PS = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$out = foreach ($r in Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue) {
  $a = Get-NetAdapter -InterfaceIndex $r.ifIndex -ErrorAction SilentlyContinue
  $i = Get-NetIPAddress -InterfaceIndex $r.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($a -and $a.Status -eq 'Up' -and $i) {
    [pscustomobject]@{ name = $a.Name; desc = $a.InterfaceDescription; index = [int]$r.ifIndex; ip = $i.IPAddress; medium = "$($a.PhysicalMediaType)"; metric = [int]$r.RouteMetric + [int]$r.InterfaceMetric }
  }
}
ConvertTo-Json -Compress -InputObject @($out)
"""


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------- Windows proxy

REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
REG_NAMES = ("ProxyEnable", "ProxyServer", "ProxyOverride", "AutoConfigURL")
BYPASS = ";".join(
    ["localhost", "127.*", "10.*", "192.168.*", "169.254.*"]
    + [f"172.{n}.*" for n in range(16, 32)]
    + ["<local>"]
)


def _reg_read():
    values = {}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as key:
        for name in REG_NAMES:
            try:
                values[name] = list(winreg.QueryValueEx(key, name))
            except FileNotFoundError:
                values[name] = None
    return values


def _reg_write(values):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
        for name, item in values.items():
            if item is None:
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
            else:
                winreg.SetValueEx(key, name, 0, item[1], item[0])
    wininet = ctypes.windll.wininet
    wininet.InternetSetOptionW(None, 39, None, 0)  # settings changed
    wininet.InternetSetOptionW(None, 37, None, 0)  # refresh


def enable_proxy(port):
    # The backup is written first so a crash can always be undone.
    if not BACKUP_FILE.exists():
        save_json(BACKUP_FILE, {"ours": f"127.0.0.1:{port}", "old": _reg_read()})
    _reg_write({
        "ProxyEnable": [1, winreg.REG_DWORD],
        "ProxyServer": [f"127.0.0.1:{port}", winreg.REG_SZ],
        "ProxyOverride": [BYPASS, winreg.REG_SZ],
        "AutoConfigURL": None,
    })


def restore_proxy():
    backup = load_json(BACKUP_FILE, None)
    if not backup:
        return
    current = _reg_read()["ProxyServer"]
    # If something else changed the proxy meanwhile, leave its setting alone.
    if current and current[0] == backup["ours"]:
        _reg_write(backup["old"])
    BACKUP_FILE.unlink(missing_ok=True)


# ----------------------------------------------------------------------- Lines

class Conn:
    def __init__(self):
        self.writer = None
        self.last = time.monotonic()


class Line:
    def __init__(self, kind, label):
        self.kind = kind
        self.label = label
        self.name = ""
        self.ip = None
        self.index = 0
        self.state = "missing"  # missing, checking, ok, login, down
        self.mbps = 0.0
        self.tested = False
        self.last_test = -1e9
        self.metric = 0
        self.rate_down = 0.0
        self.rate_up = 0.0
        self.sustained = 0.0
        self.conns = set()

    def busy(self):
        # Browsers keep many idle connections open, so only recent traffic counts as load.
        now = time.monotonic()
        return sum(now - conn.last < BUSY_SECONDS for conn in self.conns)

    def close_all(self):
        for conn in list(self.conns):
            if conn.writer:
                conn.writer.transport.abort()

    async def connect(self, address):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setblocking(False)
            sock.setsockopt(socket.IPPROTO_IP, IP_UNICAST_IF, struct.pack("!I", self.index))
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.bind((self.ip, 0))
            loop = asyncio.get_running_loop()
            await asyncio.wait_for(loop.sock_connect(sock, address), CONNECT_TIMEOUT)
            return sock
        except BaseException:
            sock.close()
            raise


async def resolve(host, port):
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
    return infos[0][4]


POLICY_PATH = r"SOFTWARE\Policies\Microsoft\Windows\WcmSvc\GroupPolicy"


def windows_allows_both():
    """By default Windows avoids holding Wi-Fi and a wired (or tethered) connection together."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, POLICY_PATH) as key:
            return winreg.QueryValueEx(key, "fMinimizeConnections")[0] == 0
    except FileNotFoundError:
        return False


def allow_both(wifi_index):
    """Ask for admin rights, then let Windows keep both lines and use Wi-Fi first for other apps."""
    command = (f"$k = 'HKLM:\\{POLICY_PATH}'; if (-not (Test-Path $k)) {{ New-Item $k -Force | Out-Null }}; "
               "Set-ItemProperty $k fMinimizeConnections 0 -Type DWord; "
               f"Set-NetIPInterface -InterfaceIndex {int(wifi_index)} -AddressFamily IPv4 -InterfaceMetric 5")
    encoded = base64.b64encode(command.encode("utf-16-le")).decode()
    ctypes.windll.shell32.ShellExecuteW(
        None, "runas", "powershell.exe", f"-NoProfile -WindowStyle Hidden -EncodedCommand {encoded}", None, 0)


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def starts_with_windows():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, "NetMerger")[0])
    except FileNotFoundError:
        return False


def set_start_with_windows(command):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if command:
            winreg.SetValueEx(key, "NetMerger", 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, "NetMerger")
            except FileNotFoundError:
                pass


def adapter_signature():
    """Cheap snapshot that changes as soon as an adapter appears, drops or gets a new address."""
    stats = psutil.net_if_stats()
    return {(name, item.address) for name, items in psutil.net_if_addrs().items() for item in items
            if item.family == socket.AF_INET and name in stats and stats[name].isup}


def discover():
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", DISCOVER_PS],
        capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    found = {"wifi": None, "mobile": None}
    for adapter in json.loads(result.stdout.decode("utf-8", "replace") or "[]"):
        if MOBILE_RE.search(adapter["desc"]):
            found["mobile"] = found["mobile"] or adapter
        elif not VIRTUAL_RE.search(adapter["desc"]):
            is_wifi = "802.11" in adapter["medium"]
            if found["wifi"] is None or is_wifi:
                found["wifi"] = adapter
    return found


# ---------------------------------------------------------------------- Engine

class Engine:
    def __init__(self, config):
        self.config = config
        self.wifi = Line("wifi", "Wi-Fi")
        self.mobile = Line("mobile", "Mobile (USB)")
        self.lines = [self.wifi, self.mobile]
        self.running = False
        self.paused = False  # the user pressed Stop; wait for the next tether
        self.both_since = None
        self.missing_since = None
        self.testing = False
        self.server = None
        self.clients = set()
        usage = load_json(USAGE_FILE, {})
        self.usage_day = datetime.date.today().isoformat()
        self.mobile_bytes = usage.get("bytes", 0) if usage.get("day") == self.usage_day else 0
        self.loop = asyncio.new_event_loop()
        self.loop.set_default_executor(concurrent.futures.ThreadPoolExecutor(32))
        self.loop.set_exception_handler(lambda loop, context: None)

    def start_thread(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.background = [self.loop.create_task(job()) for job in
                           (self._discover_loop, self._health_loop, self._tick_loop, self._speed_loop, self._auto_loop)]
        self.loop.run_forever()

    def call(self, coro, timeout=15):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    # -- accounting

    def over_limit(self):
        return self.mobile_bytes >= self.config["mobile_limit_mb"] * 1_000_000

    def save_usage(self):
        save_json(USAGE_FILE, {"day": self.usage_day, "bytes": self.mobile_bytes})

    # -- background jobs

    async def _discover_loop(self):
        while True:
            seen = adapter_signature()
            try:
                found = await self.loop.run_in_executor(None, discover)
                self.apply(found)
            except Exception:
                pass
            for _ in range(30):
                await asyncio.sleep(0.5)
                if adapter_signature() != seen:
                    break

    async def _auto_loop(self):
        while True:
            await asyncio.sleep(0.5)
            try:
                await self.auto_step()
            except Exception:
                pass

    async def auto_step(self):
        if not self.mobile.ip:
            self.paused = False
        if not self.config["auto_merge"]:
            return
        both = all(line.state == "ok" for line in self.lines) and not self.over_limit()
        now = time.monotonic()
        if both:
            self.missing_since = None
            if not self.running and not self.paused:
                await self.merge()
        elif self.running:
            self.missing_since = self.missing_since or now
            if now - self.missing_since > DROP_GRACE:
                self.missing_since = None
                await self.standby()

    async def merge(self):
        await self.start()
        await self.loop.run_in_executor(None, enable_proxy, self.config["port"])

    async def standby(self):
        """Give Windows its own settings back, but let open connections finish."""
        self.running = False
        await self.loop.run_in_executor(None, restore_proxy)

    def apply(self, found):
        for line in self.lines:
            adapter = found[line.kind]
            ip = adapter["ip"] if adapter else None
            index = adapter["index"] if adapter else 0
            line.metric = adapter["metric"] if adapter else 0
            if (ip, index) == (line.ip, line.index):
                continue
            line.close_all()
            line.ip, line.index = ip, index
            line.name = adapter["name"] if adapter else ""
            line.mbps, line.tested, line.last_test = 0.0, False, -1e9
            line.state = "checking" if ip else "missing"
            if ip:
                self.loop.create_task(self._first_check(line))

    async def _first_check(self, line):
        # A fresh tether often needs a few seconds before it carries traffic.
        ip = line.ip
        for _ in range(6):
            await self.check(line)
            if line.ip != ip or line.state == "ok":
                return
            await asyncio.sleep(1.5)

    async def _health_loop(self):
        while True:
            await asyncio.sleep(15)
            await asyncio.gather(*(self.check(line) for line in self.lines if line.ip),
                                 return_exceptions=True)

    async def check(self, line):
        state = "down"
        try:
            state = await asyncio.wait_for(self._probe(line), 10)
        except Exception:
            try:
                (await line.connect(("1.1.1.1", 443))).close()
                state = "ok"
            except Exception:
                pass
        if line.ip:
            line.state = state

    async def _probe(self, line):
        address = await resolve("www.msftconnecttest.com", 80)
        reader, writer = await asyncio.open_connection(sock=await line.connect(address))
        try:
            request = (b"GET /connecttest.txt HTTP/1.1\r\nHost: www.msftconnecttest.com\r\n"
                       b"Connection: close\r\n\r\n")
            writer.write(request)
            body = await reader.read(4096)
            while chunk := await reader.read(4096):
                body += chunk
                if len(body) > 65536:
                    break
            return "ok" if b"Microsoft Connect Test" in body else "login"
        finally:
            writer.close()

    async def _tick_loop(self):
        # Whole-adapter counters, so traffic from apps that bypass the merger shows up too.
        last, then, ticks = {}, time.monotonic(), 0
        while True:
            await asyncio.sleep(0.25)
            now = time.monotonic()
            span, then = now - then, now
            counters = psutil.net_io_counters(pernic=True)
            for line in self.lines:
                nic = counters.get(line.name) if line.ip else None
                old = last.get(line)
                last[line] = (line.name, nic)
                if not nic or not old or old[0] != line.name or not old[1]:
                    line.rate_down = line.rate_up = line.sustained = 0.0
                    continue
                down = max(0, nic.bytes_recv - old[1].bytes_recv)
                up = max(0, nic.bytes_sent - old[1].bytes_sent)
                line.rate_down += (down * 8 / span / 1e6 - line.rate_down) * 0.4
                line.rate_up += (up * 8 / span / 1e6 - line.rate_up) * 0.4
                # Averaged over a few seconds, so a short spike does not count as real speed.
                line.sustained += (down * 8 / span / 1e6 - line.sustained) * 0.1
                if line.tested:
                    line.mbps = max(line.mbps, line.sustained)
                if line is self.mobile:
                    self.mobile_bytes += down + up
            today = datetime.date.today().isoformat()
            if today != self.usage_day:
                self.usage_day, self.mobile_bytes = today, 0
            if self.over_limit():
                self.mobile.close_all()
            ticks += 1
            if ticks % 40 == 0:
                try:
                    self.save_usage()
                except OSError:
                    pass

    # -- speed test, used to decide how much traffic each line gets

    async def _speed_loop(self):
        while True:
            await asyncio.sleep(0.5)
            if not self.running:
                continue
            now = time.monotonic()
            todo = []
            for line in self.lines:
                age = now - line.last_test
                stale = line is self.wifi and age > RETEST_WIFI_AFTER and line.rate_down < 1
                if line.state != "ok" or (line is self.mobile and self.over_limit()):
                    continue
                if (not line.tested and age > RETRY_AFTER) or (line.tested and stale):
                    line.last_test = now
                    todo.append(line)
            if todo:
                self.testing = any(not line.tested for line in todo)
                await asyncio.gather(*(self._measure(line) for line in todo), return_exceptions=True)
                self.testing = False

    async def _measure(self, line):
        host = "speed.cloudflare.com"
        sock = await line.connect(await asyncio.wait_for(resolve(host, 443), 10))
        reader, writer = await asyncio.wait_for(asyncio.open_connection(
            sock=sock, ssl=ssl.create_default_context(), server_hostname=host), 10)
        got, began = 0, time.monotonic()
        try:
            writer.write(f"GET /__down?bytes={SPEEDTEST_BYTES} HTTP/1.1\r\nHost: {host}\r\n"
                         "User-Agent: NetMerger\r\nConnection: close\r\n\r\n".encode())
            async with asyncio.timeout(10):
                while chunk := await reader.read(65536):
                    got += len(chunk)
        except TimeoutError:
            pass
        finally:
            writer.close()
        if got > 100_000:
            result = got * 8 / (time.monotonic() - began) / 1e6
            line.mbps = (line.mbps + result) / 2 if line.tested else result
            line.tested = True

    # -- choosing a line

    def choose(self, host):
        usable = [line for line in self.lines
                  if line.ip and not (line is self.mobile and self.over_limit())]
        healthy = [line for line in usable if line.state in ("ok", "checking")]
        rest = [line for line in usable if line not in healthy]
        known = [line.mbps for line in healthy if line.tested]
        guess = sum(known) / len(known) if known else 10  # an untested line gets a fair share
        healthy.sort(key=lambda line: (line.busy() + 1)
                     / max(line.mbps if line.tested else guess, 0.5) ** FAST_LINE_BIAS)
        order = healthy + rest
        if any(host == site or host.endswith("." + site) for site in self.config["wifi_only_sites"]):
            order.sort(key=lambda line: line is not self.wifi)
        return order

    async def open_upstream(self, host, port):
        address = await resolve(host, port)
        error = OSError("no usable connection")
        for line in self.choose(host):
            conn = Conn()
            line.conns.add(conn)
            try:
                return line, conn, await line.connect(address)
            except (OSError, TimeoutError) as exc:
                line.conns.discard(conn)
                error = exc
            except BaseException:
                line.conns.discard(conn)
                raise
        raise error

    # -- proxy server

    async def start(self):
        if self.server is None:
            self.server = await asyncio.start_server(self.handle, "127.0.0.1", self.config["port"], limit=131072)
        self.running = True

    async def stop(self):
        self.running = False
        if self.server:
            self.server.close()
            self.server = None
        for writer in list(self.clients):
            writer.transport.abort()
        for line in self.lines:
            line.close_all()
        self.save_usage()

    async def handle(self, reader, writer):
        self.clients.add(writer)
        line = conn = upstream = None
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
            request, *headers = head[:-4].decode("latin-1").split("\r\n")
            method, target, version = request.split(" ", 2)
            if method.upper() == "CONNECT":
                host, _, port = target.rpartition(":")
                port, first = int(port), None
            else:
                url = urlsplit(target)
                if url.scheme != "http" or not url.hostname:
                    writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    await writer.drain()
                    return
                host, port = url.hostname, url.port or 80
                path = (url.path or "/") + (f"?{url.query}" if url.query else "")
                upgrade = any(h.lower().startswith("upgrade:") for h in headers)
                drop = ("proxy-connection:", "proxy-authorization:") + (() if upgrade else ("connection:",))
                kept = [h for h in headers if not h.lower().startswith(drop)]
                if not upgrade:
                    kept.append("Connection: close")
                first = "\r\n".join([f"{method} {path} {version}", *kept, "", ""]).encode("latin-1")
            try:
                line, conn, sock = await self.open_upstream(host.strip("[]").lower(), port)
            except (OSError, TimeoutError, UnicodeError):
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return
            up_reader, upstream = await asyncio.open_connection(sock=sock)
            conn.writer = upstream
            if first is None:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                upstream.write(first)
            await asyncio.gather(
                self.pump(reader, upstream, conn),
                self.pump(up_reader, writer, conn),
            )
        except (OSError, ValueError, EOFError, TimeoutError, asyncio.LimitOverrunError):
            pass
        finally:
            self.clients.discard(writer)
            if line:
                line.conns.discard(conn)
            if upstream:
                upstream.close()
            writer.close()

    @staticmethod
    async def pump(reader, writer, conn):
        while data := await reader.read(65536):
            conn.last = time.monotonic()
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
