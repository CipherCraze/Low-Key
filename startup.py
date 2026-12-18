"""'Start with Windows' via the per-user Run registry key (no admin rights needed)."""

from __future__ import annotations

import logging
import os
import sys
import winreg

from audio_ducker import APP_ID, app_dir, is_frozen

log = logging.getLogger("startup")

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _pythonw() -> str:
    """pythonw.exe next to the current interpreter (no console window)."""
    exe = sys.executable
    candidate = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return candidate if os.path.exists(candidate) else exe


def launch_command(*extra_args: str) -> list[str]:
    """argv that starts this app, packaged or from source."""
    if is_frozen():
        return [sys.executable, *extra_args]
    return [_pythonw(), os.path.join(app_dir(), "main.py"), *extra_args]


def _command_line() -> str:
    return " ".join(f'"{part}"' for part in launch_command())


def is_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, APP_ID)
            return bool(value)
    except OSError:
        return False


def set_enabled(enabled: bool) -> bool:
    """Add/remove the Run entry. Returns True on success."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_ID, 0, winreg.REG_SZ, _command_line())
                log.info("Start with Windows enabled: %s", _command_line())
            else:
                try:
                    winreg.DeleteValue(key, APP_ID)
                except FileNotFoundError:
                    pass
                log.info("Start with Windows disabled")
        return True
    except OSError as e:
        log.error("Could not update startup entry: %s", e)
        return False


def refresh_if_enabled() -> None:
    """If the exe was moved/updated, keep the Run entry pointing at the current path."""
    if is_enabled():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                current, _ = winreg.QueryValueEx(key, APP_ID)
            if current != _command_line():
                set_enabled(True)
        except OSError:
            pass
