# Net Merger

A small Windows app that uses your Wi-Fi and your phone's mobile data at the same time.
Tether your phone by USB and it starts merging by itself.

## What it does

- Sends each new connection through Wi-Fi or your phone, based on how fast each line is.
- Starts when both lines work, and pauses when one goes away for more than 10 seconds.
- Shows live speeds for both lines.
- Stops sending traffic through your phone at a daily limit you choose (1024 MB by default).
- Puts your Windows proxy setting back when it stops.

## What to expect

It splits connections, not single downloads. Several downloads or tabs at once can go faster, but
one connection still uses one line.

It helps most when the two lines have similar speeds, or when Wi-Fi is the slow one. If your Wi-Fi is
much faster than your phone, merging may not help and can be slower. In an early test with 76 Mbps
Wi-Fi and an 18 Mbps phone, merging averaged 64 Mbps. The sharing logic has been changed since then
and has not been measured again on a real phone yet.

Only apps that follow the Windows proxy setting are merged. Most browsers do. Most games and calls don't.

## Install

You need Windows 10 or 11 and [Python 3.11 or newer](https://www.python.org/downloads/).

```powershell
git clone https://github.com/FT-snow/net-merger.git
cd net-merger
powershell -ExecutionPolicy Bypass -File build.ps1
```

This installs the app for your user and adds desktop and Start menu shortcuts. To run it without
building:

```powershell
py -3 -m pip install -r requirements.txt
py -3 app.py
```

## Use

1. Connect the laptop to Wi-Fi.
2. Turn off Wi-Fi on the phone, plug it in by USB and turn on USB tethering.
3. Wait for **Merging**.

Closing the window keeps the app running near the clock. Right-click its icon to quit.
Tick **Open with Windows** to have it always ready.

### One-time setup button

By default Windows avoids keeping two internet connections open, and may drop Wi-Fi while your phone is
tethered. The button asks for admin permission, then sets the `fMinimizeConnections` policy to 0 and the
Wi-Fi interface metric to 5. To undo both, run this as admin:

```powershell
Remove-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WcmSvc\GroupPolicy' fMinimizeConnections
Set-NetIPInterface -InterfaceAlias 'Wi-Fi' -AddressFamily IPv4 -AutomaticMetric Enabled
```

## Good to know

- The daily limit covers merged traffic only. Other apps can still use your phone's data after it is reached.
- Phone usage is counted only while the app is open.
- Speed tests use about 3 MB per line. Wi-Fi is tested again every 5 minutes while merging.
- IPv4 only.
- Some sites may sign you out when your address changes. Add them to `wifi_only_sites` in
  `%LOCALAPPDATA%\NetMerger\config.json`, for example `["mybank.com"]`, and restart the app.
- If the app crashes and your internet stops working, open it again or run `Fix Internet.bat`.
- If you use WSL, starting and stopping may show a proxy popup. Add `autoProxy=false` under `[wsl2]` in
  `%USERPROFILE%\.wslconfig`, then run `wsl --shutdown`.
- Check your network's rules and your mobile plan's tethering terms first.

## Tests

```powershell
py -3 tests\test_engine.py
```

## Licence

The code is [MIT](LICENSE). It uses PyQt6, which is GPL v3, so a packaged build you share must follow the GPL.
