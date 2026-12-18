"""
LowKey - auto-ducks Spotify when other apps play audio.

Entry point:

    pythonw main.py                     # silent, tray only
    python  main.py --debug             # tray + live log of sessions/peaks/states
    python  main.py --debug --no-tray   # console only (Ctrl+C to quit)
    python  main.py --settings          # open the settings window
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler

from audio_ducker import (APP_ID, APP_NAME, APP_VERSION, AudioDucker,
                          default_config_path, load_config)

_ERROR_ALREADY_EXISTS = 183


def setup_logging(debug: bool, log_dir: str) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    fmt = logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)-5s %(name)s: %(message)s",
                            datefmt="%H:%M:%S")
    try:
        fh = RotatingFileHandler(os.path.join(log_dir, "ducker.log"),
                                 maxBytes=512 * 1024, backupCount=1, encoding="utf-8")
        fh.setLevel(logging.INFO)  # keep the file small; per-tick peaks go to console only
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    if sys.stderr is not None:  # None under pythonw / --noconsole builds
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(logging.DEBUG if debug else logging.INFO)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    for noisy in ("PIL", "comtypes", "pystray"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def acquire_mutex(name: str):
    """Return a mutex handle, or None if another process already holds it."""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, f"Local\\{APP_ID}_{name}")
    if kernel32.GetLastError() == _ERROR_ALREADY_EXISTS:
        return None
    return handle


def install_console_ctrl_handler(callback) -> object:
    """Handle Ctrl+C / console close even while the main thread is blocked
    inside the tray's Win32 message loop."""
    HandlerRoutine = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

    def handler(_ctrl_type):
        threading.Thread(target=callback, daemon=True).start()
        return True

    fn = HandlerRoutine(handler)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(fn, True)
    return fn  # caller must keep a reference alive


def message_box(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x40)  # MB_ICONINFORMATION


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME}: auto-duck Spotify when other apps play audio.")
    parser.add_argument("--debug", action="store_true",
                        help="log sessions, peak levels and state transitions in real time")
    parser.add_argument("--no-tray", action="store_true",
                        help="run without the tray icon (console mode; Ctrl+C to quit)")
    parser.add_argument("--settings", action="store_true", help="open the settings window")
    parser.add_argument("--config", default=None, help="path to config.json")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    args = parser.parse_args()

    config_path = os.path.abspath(args.config or default_config_path())
    first_run = not os.path.exists(config_path)
    setup_logging(args.debug, os.path.dirname(config_path))
    log = logging.getLogger("main")

    if args.settings:
        if acquire_mutex("Settings") is None:
            return 0  # a settings window is already open
        load_config(config_path)  # creates defaults if missing
        from settings_ui import run_settings
        run_settings(config_path)
        return 0

    mutex = acquire_mutex("Main")
    if mutex is None:
        log.error("%s is already running.", APP_NAME)
        if sys.stderr is None:
            message_box(f"{APP_NAME} is already running.\n\n"
                        "Look for its icon in the system tray (you may need to click ^).")
        return 1

    cfg = load_config(config_path)
    log.info("%s %s - config: %s", APP_NAME, APP_VERSION, config_path)
    ducker = AudioDucker(cfg, debug=args.debug, config_path=config_path)

    import startup
    startup.refresh_if_enabled()

    if args.no_tray:
        done = threading.Event()
        _keep = install_console_ctrl_handler(done.set)
        ducker.start()
        log.info("Running in console mode - press Ctrl+C to quit")
        try:
            while not done.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass
        ducker.stop()
        return 0

    from tray import TrayApp  # imported lazily so --no-tray works without pystray

    app = TrayApp(ducker, config_path)

    def shutdown():
        ducker.stop()
        app.icon.stop()

    def on_ready(icon):
        icon.visible = True
        if first_run:
            try:
                icon.notify("Running in the system tray. Double-click the icon to open "
                            "settings and turn on 'Start with Windows'.", APP_NAME)
            except Exception:
                pass

    _keep = install_console_ctrl_handler(shutdown) if sys.stderr is not None else None
    ducker.start()
    try:
        app.icon.run(setup=on_ready)
    finally:
        ducker.stop()  # idempotent; ensures volume restore on any exit path
    return 0


if __name__ == "__main__":
    sys.exit(main())
