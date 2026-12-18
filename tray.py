"""System tray front-end (pystray + Pillow)."""

from __future__ import annotations

import logging
import os
import subprocess

import pystray
from PIL import Image, ImageDraw, ImageEnhance, ImageOps

import startup
from audio_ducker import APP_NAME, AudioDucker, State, load_config, resource_path

log = logging.getLogger("tray")

_COLORS = {
    State.NORMAL: (30, 215, 96),
    State.RESTORING: (120, 200, 255),
    State.DUCKED: (255, 165, 0),
    State.PAUSED: (128, 128, 128),
}

# Small status dot drawn on the logo (NORMAL shows the plain logo).
_BADGE = {
    State.DUCKED: (255, 150, 0),
    State.RESTORING: (90, 180, 255),
}

_logo_cache: dict[int, Image.Image | None] = {}


def _logo(size: int) -> Image.Image | None:
    """The LowKey logo (assets/icon.png, pre-cropped by tools/make_icon.py), or None."""
    if size not in _logo_cache:
        try:
            src = Image.open(resource_path("assets", "icon.png")).convert("RGBA")
            img = src.resize((size, size), Image.LANCZOS)
            if size <= 48:
                # The logo's soft glow washes out at tray sizes: firm up the
                # alpha and saturate so the key/waveform shape stays readable.
                img = ImageEnhance.Color(img).enhance(1.4)
                img.putalpha(img.getchannel("A").point(lambda a: min(255, int(a * 1.7))))
            _logo_cache[size] = img
        except OSError:
            _logo_cache[size] = None
    img = _logo_cache[size]
    return img.copy() if img is not None else None


def make_icon(state: State, size: int = 64) -> Image.Image:
    """Tray icon: the LowKey logo plus a status dot. Paused = greyed out."""
    img = _logo(size)
    if img is None:
        return _fallback_icon(state, size)
    if state == State.PAUSED:
        alpha = img.getchannel("A")
        grey = ImageOps.grayscale(img).convert("RGBA")
        grey.putalpha(alpha.point(lambda a: a * 0.6))
        return ImageEnhance.Brightness(grey).enhance(0.8)
    color = _BADGE.get(state)
    if color:
        d = ImageDraw.Draw(img)
        r = max(2.5, size * 0.15)
        ring = max(1, round(size / 32))
        cx = size - r - ring
        cy = size - r - ring
        d.ellipse((cx - r - ring, cy - r - ring, cx + r + ring, cy + r + ring),
                  fill=(20, 20, 30, 255))
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=color + (255,))
    return img


def _fallback_icon(state: State, size: int = 64) -> Image.Image:
    """Round badge with three 'speaker wave' bars; colour encodes the state."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, size - 2, size - 2), fill=_COLORS[state] + (255,))
    # bars: tall / medium / short when normal, all short when ducked
    if state == State.DUCKED:
        heights = (0.22, 0.22, 0.22)
    elif state == State.PAUSED:
        heights = (0.0, 0.0, 0.0)
    else:
        heights = (0.30, 0.45, 0.30)
    bar_w = size * 0.11
    gap = size * 0.07
    total = 3 * bar_w + 2 * gap
    x = (size - total) / 2
    cy = size / 2
    for h in heights:
        hh = max(size * 0.05, size * h)
        d.rounded_rectangle((x, cy - hh / 2, x + bar_w, cy + hh / 2), radius=bar_w / 2,
                            fill=(20, 20, 20, 255))
        x += bar_w + gap
    if state == State.PAUSED:  # pause glyph
        w = size * 0.12
        d.rectangle((size * 0.33, size * 0.28, size * 0.33 + w, size * 0.72), fill=(20, 20, 20, 255))
        d.rectangle((size * 0.55, size * 0.28, size * 0.55 + w, size * 0.72), fill=(20, 20, 20, 255))
    return img


class TrayApp:
    def __init__(self, ducker: AudioDucker, config_path: str):
        self.ducker = ducker
        self.config_path = config_path
        self._last_state = None
        self.icon = pystray.Icon(
            "LowKey",
            icon=make_icon(ducker.state),
            title=APP_NAME,
            menu=self._build_menu(),
        )
        ducker.on_status_change = self._on_status_change

    def _build_menu(self) -> pystray.Menu:
        Item = pystray.MenuItem
        return pystray.Menu(
            Item(lambda _: self.ducker.status_text(), None, enabled=False),
            pystray.Menu.SEPARATOR,
            Item("Settings…", self._open_settings, default=True),
            Item(lambda _: "Resume auto-ducking" if self.ducker.paused else "Pause auto-ducking",
                 self._toggle_pause),
            Item("Start with Windows", self._toggle_startup,
                 checked=lambda _: startup.is_enabled()),
            pystray.Menu.SEPARATOR,
            Item("Advanced", pystray.Menu(
                Item("Open config.json", self._open_config),
                Item("Open log folder", self._open_log_folder),
                Item("Reload config", self._reload_config),
            )),
            pystray.Menu.SEPARATOR,
            Item("Exit", self._exit),
        )

    def _open_settings(self, icon, item) -> None:
        # Separate process: Tk must not share a thread with pystray's message loop.
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.Popen(startup.launch_command("--settings", "--config", self.config_path),
                             creationflags=flags, close_fds=True)
        except OSError:
            log.exception("Could not open settings window")

    def _toggle_startup(self, icon, item) -> None:
        startup.set_enabled(not startup.is_enabled())
        self.icon.update_menu()

    def _open_log_folder(self, icon, item) -> None:
        os.startfile(os.path.dirname(os.path.abspath(self.config_path)))

    # Called from the ducker's worker thread.
    def _on_status_change(self, ducker: AudioDucker) -> None:
        try:
            if ducker.state != self._last_state:
                self._last_state = ducker.state
                self.icon.icon = make_icon(ducker.state)
            self.icon.title = f"{APP_NAME}\n{ducker.status_text()}"[:127]
            self.icon.update_menu()
        except Exception:
            log.debug("Tray update failed", exc_info=True)

    def _toggle_pause(self, icon, item) -> None:
        self.ducker.toggle_pause()

    def _open_config(self, icon, item) -> None:
        if not os.path.exists(self.config_path):
            load_config(self.config_path)  # writes defaults
        try:
            os.startfile(self.config_path)  # default .json handler
        except OSError:
            subprocess.Popen(["notepad.exe", self.config_path])

    def _reload_config(self, icon, item) -> None:
        self.ducker.update_config(load_config(self.config_path))
        try:
            self.icon.notify("Config reloaded", APP_NAME)
        except Exception:
            pass

    def _exit(self, icon, item) -> None:
        log.info("Exit requested from tray")
        self.ducker.stop()  # restores Spotify volume if ducked
        self.icon.stop()

    def run(self) -> None:
        self.icon.run()  # blocks until icon.stop()
