<p align="center">
  <img src="assets/icon.png" width="128" alt="LowKey logo">
</p>

<h1 align="center">LowKey</h1>

<p align="center"><b>Keeps your music low-key while something else is talking.</b></p>

LowKey is a lightweight Windows 10/11 tray app. It **turns Spotify down when another app plays audio** (YouTube, VLC, games, calls) and **fades it back up** when that audio stops.

- Changes only Spotify's own volume (the slider in the Windows Volume Mixer). Your master volume is never touched.
- Ignores short sounds such as notification pings and chimes.
- Volume levels, timing and ignored apps are all set from a settings window.
- Can start automatically with Windows.

> LowKey is an independent project. It is not affiliated with or endorsed by Spotify AB.

## Download

1. Grab **`LowKey.exe`** from the [Releases](../../releases) page.
2. Run it. The LowKey icon appears in the system tray; click `^` next to the clock if it's hidden.
3. Double-click the icon to open **Settings**. Set your volumes and tick **Start automatically when I sign in to Windows**.

Windows SmartScreen may warn you the first time, because the exe isn't code-signed. Click **More info → Run anyway**.

## Settings

| Setting | Default | What it does |
|---|---|---|
| Volume while other audio plays | 10% | Spotify's volume while it is ducked |
| Volume when nothing else is playing | 80% | The level Spotify fades back to |
| Fade back to previous volume | off | Restore whatever Spotify was at before ducking, instead of the fixed level |
| Duck after | 400 ms | How long other audio must last before Spotify is ducked. Filters out pings |
| Restore after | 1200 ms | How long other apps must be silent before the fade-in starts |
| Fade-in length | 1500 ms | Duration of the fade back up |
| Sensitivity threshold | 2% | How loud another app must be to count as "playing" |
| App to duck | `Spotify.exe` | Change this to duck a different player instead |
| Never duck for these apps | see below | Apps that never trigger ducking. Use the picker to add any app that's playing audio right now |
| Start with Windows | off | Adds a per-user startup entry (no admin rights needed) |

Saved settings apply instantly, with no restart needed.

**If you use an audio enhancer** (FxSound, Equalizer APO front-ends, Voicemeeter and so on), add it to the ignore list. These apps replay *all* system audio, including Spotify's, so Spotify would end up ducking itself. `FxSound.exe` is in the list by default.

## How it behaves

| Situation | Result |
|---|---|
| Another app plays sustained audio | Spotify drops **instantly** to the ducked level |
| Other apps go quiet | After the hold delay, Spotify fades smoothly back up (ease-out curve) |
| Audio starts again mid-fade | The fade is cancelled and Spotify snaps back down |
| You move Spotify's mixer slider while it's ducked | LowKey backs off until the other audio stops |
| Spotify is already quieter than the duck level | It is never raised |
| Spotify is closed or restarted | Detected automatically, with no crash |
| You pause or exit LowKey while Spotify is ducked | Spotify's volume is restored right away |

## Tray menu

**Settings…** (or double-click the icon) · **Pause / Resume** · **Start with Windows** · **Advanced** (open config.json, open the log folder, reload config) · **Exit**

The icon shows the state: plain logo = normal, orange dot = ducked, blue dot = fading back up, greyed out = paused.

## Where files are stored

| How you run it | config.json and ducker.log |
|---|---|
| Release `.exe` | `%APPDATA%\LowKey\` |
| Release `.exe` with a `config.json` next to it | Same folder as the exe ("portable mode") |
| From source | Project folder |

---

## Running from source

Requires Python 3.10+ on Windows.

```powershell
pip install -r requirements.txt
python tools/make_icon.py          # renders assets/icon.png + icon.ico from the logo

pythonw main.py                    # tray app, no console
python  main.py --debug            # tray + live log of sessions, peak levels and states
python  main.py --debug --no-tray  # console only, Ctrl+C to quit
python  main.py --settings         # settings window only
```

`--debug` prints a line every 250 ms. A `*` marks a session above the threshold:

```
[Normal   ] Spotify vol=0.80 | others: chrome.exe=0.000 vlc.exe=0.000
[Normal   ] Spotify vol=0.80 | others: chrome.exe=0.214* vlc.exe=0.000
INFO ducker: Ducking Spotify to 10% (chrome.exe=0.214)
```

## Building the .exe

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

This produces `dist\LowKey.exe`. The script runs:

```powershell
pip install -r requirements.txt pyinstaller
python tools/make_icon.py
pyinstaller --noconfirm --clean --onefile --windowed --name LowKey --icon assets/icon.ico --add-data "assets/icon.png;assets" --hidden-import pystray._win32 main.py
```

### Publishing a release

The GitHub Actions workflow (`.github/workflows/build.yml`) builds the exe on every push. Pushing a version tag also creates a GitHub Release with `LowKey.exe` attached:

```powershell
git tag v1.0.0
git push origin v1.0.0
```

Remember to update `APP_VERSION` in `audio_ducker.py` before you tag.

## Project layout

```
main.py                 entry point: CLI flags, logging, single-instance guard
audio_ducker.py         WASAPI monitoring and the duck/fade state machine (COM-initialised worker thread)
tray.py                 system-tray icon and menu (pystray)
settings_ui.py          settings window (tkinter, runs as its own process)
startup.py              "Start with Windows" via HKCU\...\Run
tools/make_icon.py      renders assets/icon.png and icon.ico from assets/lowkey logo.png
build.ps1               PyInstaller build
```

## License

[MIT](LICENSE) © 2026 Noel
