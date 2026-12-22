import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine as core


def make_engine(wifi=85, mobile=22, **config):
    engine = core.Engine({**core.DEFAULTS, **config})
    engine.mobile_bytes = 0
    for line, mbps in ((engine.wifi, wifi), (engine.mobile, mobile)):
        line.ip, line.state, line.mbps, line.tested = "127.0.0.1", "ok", mbps, True
    return engine


def burst(engine, count):
    picked = []
    for _ in range(count):
        line = engine.choose("example.com")[0]
        line.conns.add(core.Conn())
        picked.append(line.kind)
    return picked


class ChooseTests(unittest.TestCase):
    def test_slow_phone_gets_a_small_share(self):
        self.assertIn(burst(make_engine(), 12).count("mobile"), (1, 2))

    def test_equal_lines_split_evenly(self):
        self.assertEqual(burst(make_engine(20, 20), 12).count("mobile"), 6)

    def test_fast_phone_carries_slow_wifi(self):
        self.assertGreaterEqual(burst(make_engine(5, 20), 12).count("mobile"), 9)

    def test_untested_line_still_gets_used(self):
        engine = make_engine()
        engine.wifi.tested, engine.wifi.mbps = False, 0
        self.assertIn("wifi", burst(engine, 4))

    def test_idle_connections_are_not_load(self):
        engine = make_engine(20, 20)
        for _ in range(40):
            conn = core.Conn()
            conn.last -= 60
            engine.wifi.conns.add(conn)
        self.assertEqual(engine.wifi.busy(), 0)

    def test_mobile_limit(self):
        engine = make_engine(mobile_limit_mb=1)
        engine.mobile_bytes = 1_000_000
        self.assertEqual(engine.choose("example.com"), [engine.wifi])

    def test_wifi_only_sites(self):
        engine = make_engine(1, 100, wifi_only_sites=["bank.com"])
        self.assertIs(engine.choose("www.bank.com")[0], engine.wifi)
        self.assertIs(engine.choose("notbank.com")[0], engine.mobile)


class AutoTests(unittest.TestCase):
    def setUp(self):
        self.engine = make_engine()
        self.calls = []

        async def merge():
            self.engine.running = True
            self.calls.append("merge")

        async def standby():
            self.engine.running = False
            self.calls.append("standby")

        self.engine.merge, self.engine.standby = merge, standby

    def step(self):
        asyncio.run(self.engine.auto_step())

    def test_starts_when_both_lines_work(self):
        self.step()
        self.assertEqual(self.calls, ["merge"])

    def test_short_drop_is_ignored_and_long_drop_pauses(self):
        self.step()
        self.engine.mobile.state = "missing"
        self.step()
        self.assertEqual(self.calls, ["merge"])
        self.engine.missing_since -= core.DROP_GRACE + 1
        self.step()
        self.assertEqual(self.calls, ["merge", "standby"])

    def test_stop_lasts_until_next_tether(self):
        self.engine.paused = True
        self.step()
        self.assertEqual(self.calls, [])
        self.engine.mobile.ip, self.engine.mobile.state = None, "missing"
        self.step()
        self.engine.mobile.ip, self.engine.mobile.state = "127.0.0.1", "ok"
        self.step()
        self.assertEqual(self.calls, ["merge"])


class ProxySettingTests(unittest.TestCase):
    def test_backup_and_restore(self):
        store = {"ProxyEnable": [0, 4], "ProxyServer": None, "ProxyOverride": None, "AutoConfigURL": None}
        before = dict(store)
        saved = core._reg_read, core._reg_write, core.BACKUP_FILE
        core._reg_read, core._reg_write = lambda: dict(store), store.update
        core.BACKUP_FILE = Path(tempfile.mkdtemp()) / "backup.json"
        try:
            core.enable_proxy(8899)
            self.assertEqual(store["ProxyServer"][0], "127.0.0.1:8899")
            core.restore_proxy()
            self.assertEqual(store, before)
            self.assertFalse(core.BACKUP_FILE.exists())
        finally:
            core._reg_read, core._reg_write, core.BACKUP_FILE = saved


if __name__ == "__main__":
    unittest.main()
