"""
LowKey - core ducking engine.

Runs a background thread that polls the peak meter of every WASAPI audio
session on the default output device. When a non-Spotify app produces
sustained audio, Spotify's *per-session* volume (ISimpleAudioVolume) is
dropped to the duck level; when everything else goes quiet, it fades back.

The master Windows volume is never touched.
"""

from __future__ import annotations

import copy
import gc
import json
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

import comtypes
import psutil
from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

log = logging.getLogger("ducker")

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

DEFAULT_CONFIG: dict = {
    "target_process": "Spotify.exe",
    "duck_level": 0.10,
    "restore_level": 0.80,
    "restore_to_previous_volume": False,
    "peak_threshold": 0.02,
    "trigger_delay_ms": 400,
    "hold_delay_ms": 1200,
    "interrupt_delay_ms": 0,
    "fade_duration_ms": 1500,
    "fade_curve": "ease_out",
    "poll_interval_ms": 40,
    "session_refresh_ms": 1000,
    "start_paused": False,
    "ignored_apps": [
        "explorer.exe",
        "ShellExperienceHost.exe",
        "StartMenuExperienceHost.exe",
        "SystemSettings.exe",
        "SndVol.exe",
        "FxSound.exe",
    ],
}


APP_NAME = "LowKey"
APP_ID = "LowKey"  # registry Run value, mutex prefix and %APPDATA% folder name
APP_VERSION = "1.0.0"
_LEGACY_APP_ID = "SpotifyAutoDucker"  # pre-rename builds; settings are migrated once


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> str:
    """Folder containing the program (the .exe when frozen, else this file)."""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def data_dir() -> str:
    """Where config.json and the log live.

    * Running from source: the project folder.
    * Packaged .exe with a config.json beside it: that folder ("portable mode").
    * Packaged .exe otherwise: %APPDATA%\\LowKey (always writable,
      even if the exe sits in Program Files).
    """
    if not is_frozen() or os.path.exists(os.path.join(app_dir(), "config.json")):
        return app_dir()
    roaming = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(roaming, APP_ID)
    os.makedirs(path, exist_ok=True)
    # Carry settings over from the pre-rename %APPDATA%\SpotifyAutoDucker folder.
    new_cfg = os.path.join(path, "config.json")
    old_cfg = os.path.join(roaming, _LEGACY_APP_ID, "config.json")
    if not os.path.exists(new_cfg) and os.path.exists(old_cfg):
        try:
            import shutil
            shutil.copy2(old_cfg, new_cfg)
        except OSError:
            pass
    return path


def resource_path(*parts: str) -> str:
    """Path to a bundled read-only asset (inside the PyInstaller bundle when frozen)."""
    base = getattr(sys, "_MEIPASS", None) or app_dir()
    return os.path.join(base, *parts)


def default_config_path() -> str:
    return os.path.join(data_dir(), "config.json")


def save_config(path: str, cfg: dict) -> None:
    """Write config atomically (so the running monitor never reads half a file)."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


def load_config(path: str) -> dict:
    """Load config.json, filling gaps with defaults. Creates the file if missing.

    Invalid values fall back to defaults rather than crashing the app.
    """
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if not os.path.exists(path):
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_CONFIG, f, indent=2)
            log.info("Created default config at %s", path)
        except OSError as e:
            log.warning("Could not write default config (%s); using defaults", e)
        return cfg

    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            user = json.load(f)
        if not isinstance(user, dict):
            raise ValueError("config root must be a JSON object")
    except (OSError, ValueError) as e:
        log.error("Failed to read %s (%s); using defaults", path, e)
        return cfg

    for key, default in DEFAULT_CONFIG.items():
        if key not in user:
            continue
        val = user[key]
        try:
            if isinstance(default, bool):
                cfg[key] = bool(val)
            elif isinstance(default, (int, float)):
                cfg[key] = type(default)(val)
            elif isinstance(default, list):
                cfg[key] = [str(x) for x in val]
            else:
                cfg[key] = str(val)
        except (TypeError, ValueError):
            log.warning("Invalid value for %r in config: %r (using %r)", key, val, default)

    for k in ("duck_level", "restore_level", "peak_threshold"):
        cfg[k] = _clamp01(cfg[k])
    for k in ("trigger_delay_ms", "hold_delay_ms", "interrupt_delay_ms", "fade_duration_ms"):
        cfg[k] = max(0, cfg[k])
    cfg["poll_interval_ms"] = max(10, min(200, cfg["poll_interval_ms"]))
    cfg["session_refresh_ms"] = max(200, cfg["session_refresh_ms"])
    if cfg["fade_curve"] not in ("linear", "ease_out"):
        cfg["fade_curve"] = "ease_out"
    return cfg


# --------------------------------------------------------------------------- #
# Session bookkeeping
# --------------------------------------------------------------------------- #


class State(Enum):
    NORMAL = "Normal"
    DUCKED = "Ducked"
    RESTORING = "Restoring"
    PAUSED = "Paused"


@dataclass
class TrackedSession:
    key: str                     # session instance identifier (unique per session)
    pid: int
    name: str                    # process exe name, e.g. "chrome.exe"
    session: object              # pycaw AudioSession (holds COM pointers)
    meter: Optional[object] = None
    volume: Optional[object] = None


@dataclass
class SpotifyVolState:
    last_set: Optional[float] = None    # last volume *we* applied
    before_duck: Optional[float] = None  # volume right before we ducked
    fade_from: Optional[float] = None
    fade_to: Optional[float] = None


def _ease(t: float, curve: str) -> float:
    t = max(0.0, min(1.0, t))
    if curve == "linear":
        return t
    return 1.0 - (1.0 - t) ** 3  # cubic ease-out


# --------------------------------------------------------------------------- #
# Ducker
# --------------------------------------------------------------------------- #

_COM_ERRORS = (comtypes.COMError, OSError, ValueError, AttributeError)

# If the user changes Spotify's volume by more than this while we manage it,
# we treat it as a manual override and stop fighting them.
_OVERRIDE_TOLERANCE = 0.03


class AudioDucker:
    def __init__(
        self,
        config: dict,
        on_status_change: Optional[Callable[["AudioDucker"], None]] = None,
        debug: bool = False,
        config_path: Optional[str] = None,
    ):
        self.cfg = config
        self.debug = debug
        self.on_status_change = on_status_change
        # When set, config.json is watched and re-applied automatically on save.
        self.config_path = config_path
        self._config_mtime = self._mtime()
        self._last_config_check = 0.0

        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._pending_pause: Optional[bool] = None   # set from UI thread
        self._pending_config: Optional[dict] = None  # set from UI thread

        self.state = State.PAUSED if config.get("start_paused") else State.NORMAL
        self.spotify_running = False

        # worker-thread-only data
        self._sessions: dict[str, TrackedSession] = {}
        self._spotify_vol: dict[str, SpotifyVolState] = {}
        self._name_cache: dict[int, str] = {}
        self._last_refresh = 0.0
        self._need_refresh = True
        self._active_since: Optional[float] = None
        self._quiet_since: Optional[float] = None
        self._fade_start = 0.0
        self._override_latched = False  # user overrode during duck; wait for quiet
        self._last_debug_dump = 0.0

    # ----------------------------------------------------------- public API
    @property
    def paused(self) -> bool:
        return self.state == State.PAUSED

    def status_text(self) -> str:
        s = self.state
        if s == State.PAUSED:
            text = "Paused"
        elif s == State.DUCKED:
            text = f"Active - Ducked ({round(self.cfg['duck_level'] * 100)}%)"
        elif s == State.RESTORING:
            text = f"Active - Restoring to {round(self.cfg['restore_level'] * 100)}%"
        else:
            text = f"Active - Normal ({round(self.cfg['restore_level'] * 100)}%)"
        if not self.spotify_running and s != State.PAUSED:
            text += " - Spotify not playing"
        return text

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="AudioDucker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the worker. It restores Spotify's volume (if ducked) before exiting."""
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout)

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._pending_pause = paused

    def toggle_pause(self) -> None:
        self.set_paused(not self.paused)

    def update_config(self, cfg: dict) -> None:
        with self._lock:
            self._pending_config = cfg

    # --------------------------------------------------------- worker thread
    def _run(self) -> None:
        # COM must be initialised on every thread that touches it.
        comtypes.CoInitialize()
        log.info("Audio monitor started (target=%s)", self.cfg["target_process"])
        self._notify()
        try:
            while not self._stop.is_set():
                t0 = time.monotonic()
                try:
                    self._tick(t0)
                except Exception:  # never let the monitor die
                    log.exception("Unexpected error in monitor loop; refreshing sessions")
                    self._need_refresh = True
                    self._stop.wait(0.5)
                elapsed = time.monotonic() - t0
                self._stop.wait(max(0.0, self.cfg["poll_interval_ms"] / 1000.0 - elapsed))
        finally:
            try:
                if self.state in (State.DUCKED, State.RESTORING):
                    log.info("Exiting while ducked: restoring Spotify volume")
                    self._restore_now()
            except Exception:
                log.exception("Failed to restore volume on exit")
            # Release every COM pointer before uninitialising.
            self._sessions.clear()
            gc.collect()
            comtypes.CoUninitialize()
            log.info("Audio monitor stopped")

    def _mtime(self) -> Optional[float]:
        if not self.config_path:
            return None
        try:
            return os.stat(self.config_path).st_mtime
        except OSError:
            return None

    def _watch_config(self, now: float) -> None:
        if not self.config_path or now - self._last_config_check < 1.0:
            return
        self._last_config_check = now
        m = self._mtime()
        if m is not None and m != self._config_mtime:
            self._config_mtime = m
            log.info("config.json changed on disk - reloading")
            self.update_config(load_config(self.config_path))

    def _tick(self, now: float) -> None:
        self._watch_config(now)
        self._apply_pending()

        if self._need_refresh or (now - self._last_refresh) * 1000 >= self.cfg["session_refresh_ms"]:
            self._refresh_sessions()
            self._last_refresh = now
            self._need_refresh = False

        spotify, others = self._split_sessions()
        was_running = self.spotify_running
        self.spotify_running = bool(spotify)
        if was_running != self.spotify_running:
            log.info("Spotify session %s", "detected" if spotify else "gone")
            self._notify()

        peaks = self._read_peaks(others)
        threshold = self.cfg["peak_threshold"]
        loud = {name: p for name, p in peaks.items() if p > threshold}
        other_active = bool(loud)

        if other_active:
            self._quiet_since = None
            if self._active_since is None:
                self._active_since = now
        else:
            self._active_since = None
            if self._quiet_since is None:
                self._quiet_since = now

        if self.debug and (now - self._last_debug_dump) >= 0.25:
            self._last_debug_dump = now
            self._debug_dump(peaks, spotify)

        if self.state == State.PAUSED:
            return

        active_ms = (now - self._active_since) * 1000 if self._active_since else 0.0
        quiet_ms = (now - self._quiet_since) * 1000 if self._quiet_since else 0.0

        if self._override_latched:
            # User manually changed Spotify's volume while ducked. Leave it
            # alone until other audio has been quiet for the hold delay.
            if quiet_ms >= self.cfg["hold_delay_ms"]:
                self._override_latched = False
                log.info("Override released (other audio quiet)")
            return

        if self.state == State.NORMAL:
            if other_active and active_ms >= self.cfg["trigger_delay_ms"]:
                self._duck(spotify, reason=", ".join(f"{n}={p:.3f}" for n, p in loud.items()))

        elif self.state == State.DUCKED:
            if self._detect_override(spotify):
                return
            self._apply_duck_to_new_sessions(spotify)
            if not other_active and quiet_ms >= self.cfg["hold_delay_ms"]:
                self._begin_fade(spotify, now)

        elif self.state == State.RESTORING:
            if self._detect_override(spotify):
                return
            if other_active and active_ms >= self.cfg["interrupt_delay_ms"]:
                log.info("Interrupted mid-fade by %s -> snapping back to duck level",
                         ", ".join(loud))
                self._duck(spotify, reason="interrupt", remember=False)
            else:
                self._fade_step(spotify, now)

    # ------------------------------------------------------- pending actions
    def _apply_pending(self) -> None:
        with self._lock:
            pause, self._pending_pause = self._pending_pause, None
            cfg, self._pending_config = self._pending_config, None

        if cfg is not None:
            old_target = self.cfg["target_process"].lower()
            self.cfg = cfg
            log.info("Config reloaded: %s", json.dumps(cfg))
            if cfg["target_process"].lower() != old_target:
                self._need_refresh = True
            if self.state == State.DUCKED:
                spotify, _ = self._split_sessions()
                self._set_all(spotify, cfg["duck_level"], only_if_above=True)
            self._notify()

        if pause is True and self.state != State.PAUSED:
            if self.state in (State.DUCKED, State.RESTORING):
                self._restore_now()
            self._set_state(State.PAUSED)
        elif pause is False and self.state == State.PAUSED:
            self._active_since = self._quiet_since = None
            self._override_latched = False
            self._set_state(State.NORMAL)

    # ---------------------------------------------------------- sessions
    def _process_name(self, pid: int) -> str:
        name = self._name_cache.get(pid)
        if name is None:
            try:
                name = psutil.Process(pid).name()
            except (psutil.Error, OSError):
                name = ""
            self._name_cache[pid] = name
        return name

    def _refresh_sessions(self) -> None:
        try:
            raw = AudioUtilities.GetAllSessions()
        except _COM_ERRORS as e:
            log.warning("GetAllSessions failed: %s", e)
            self._sessions.clear()
            return

        ignored = {a.lower() for a in self.cfg["ignored_apps"]}
        fresh: dict[str, TrackedSession] = {}
        live_pids: set[int] = set()

        for s in raw:
            try:
                pid = s.ProcessId
                if pid == 0:
                    continue  # "System Sounds" session
                key = s.InstanceIdentifier or f"pid:{pid}"
                live_pids.add(pid)
                name = self._process_name(pid)
                if not name or name.lower() in ignored:
                    continue
                existing = self._sessions.get(key)
                if existing is not None and existing.pid == pid:
                    fresh[key] = existing  # keep already-queried COM interfaces
                    continue
                fresh[key] = TrackedSession(key=key, pid=pid, name=name, session=s)
                if self.debug:
                    log.debug("New session: %s (pid %d)", name, pid)
            except _COM_ERRORS as e:
                log.debug("Skipping unreadable session: %s", e)

        # drop stale caches
        for pid in list(self._name_cache):
            if pid not in live_pids:
                del self._name_cache[pid]
        for key in list(self._spotify_vol):
            if key not in fresh:
                del self._spotify_vol[key]
        self._sessions = fresh

    def _split_sessions(self):
        target = self.cfg["target_process"].lower()
        spotify, others = [], []
        for ts in self._sessions.values():
            (spotify if ts.name.lower() == target else others).append(ts)
        return spotify, others

    def _drop(self, ts: TrackedSession, err: Exception) -> None:
        log.debug("Session %s (pid %d) errored (%s); dropping", ts.name, ts.pid, err)
        self._sessions.pop(ts.key, None)
        self._need_refresh = True

    def _read_peaks(self, sessions) -> dict[str, float]:
        """Max peak per process name."""
        peaks: dict[str, float] = {}
        for ts in sessions:
            try:
                if ts.meter is None:
                    ts.meter = ts.session._ctl.QueryInterface(IAudioMeterInformation)
                p = float(ts.meter.GetPeakValue())
            except _COM_ERRORS as e:
                self._drop(ts, e)
                continue
            peaks[ts.name] = max(peaks.get(ts.name, 0.0), p)
        return peaks

    def _get_vol(self, ts: TrackedSession) -> Optional[float]:
        try:
            if ts.volume is None:
                ts.volume = ts.session.SimpleAudioVolume
            return float(ts.volume.GetMasterVolume())
        except _COM_ERRORS as e:
            self._drop(ts, e)
            return None

    def _set_vol(self, ts: TrackedSession, level: float) -> bool:
        level = _clamp01(level)
        try:
            if ts.volume is None:
                ts.volume = ts.session.SimpleAudioVolume
            ts.volume.SetMasterVolume(level, None)
        except _COM_ERRORS as e:
            self._drop(ts, e)
            return False
        self._spotify_vol.setdefault(ts.key, SpotifyVolState()).last_set = level
        return True

    def _set_all(self, spotify, level: float, only_if_above: bool = False) -> None:
        for ts in spotify:
            if only_if_above:
                cur = self._get_vol(ts)
                if cur is None or cur <= level:
                    continue
            self._set_vol(ts, level)

    # ---------------------------------------------------------- transitions
    def _set_state(self, new: State) -> None:
        if new != self.state:
            log.info("State: %s -> %s", self.state.value, new.value)
            self.state = new
            self._notify()

    def _notify(self) -> None:
        if self.on_status_change:
            try:
                self.on_status_change(self)
            except Exception:
                log.exception("Status callback failed")

    def _duck(self, spotify, reason: str, remember: bool = True) -> None:
        duck = self.cfg["duck_level"]
        for ts in spotify:
            cur = self._get_vol(ts)
            if cur is None:
                continue
            st = self._spotify_vol.setdefault(ts.key, SpotifyVolState())
            if remember:
                st.before_duck = cur
            if cur > duck:
                self._set_vol(ts, duck)
            else:
                st.last_set = cur  # already at/below duck level (e.g. user set 0%)
        log.info("Ducking Spotify to %d%% (%s)", round(duck * 100), reason)
        self._set_state(State.DUCKED)

    def _apply_duck_to_new_sessions(self, spotify) -> None:
        """Spotify restarted or opened another session while ducked."""
        duck = self.cfg["duck_level"]
        for ts in spotify:
            st = self._spotify_vol.get(ts.key)
            if st is None or st.last_set is None:
                cur = self._get_vol(ts)
                if cur is None:
                    continue
                st = self._spotify_vol.setdefault(ts.key, SpotifyVolState())
                st.before_duck = cur
                if cur > duck:
                    self._set_vol(ts, duck)
                else:
                    st.last_set = cur

    def _detect_override(self, spotify) -> bool:
        for ts in spotify:
            st = self._spotify_vol.get(ts.key)
            if st is None or st.last_set is None:
                continue
            cur = self._get_vol(ts)
            if cur is not None and abs(cur - st.last_set) > _OVERRIDE_TOLERANCE:
                log.info("Manual volume change detected on Spotify (%.2f -> %.2f); "
                         "backing off until other audio stops", st.last_set, cur)
                self._override_latched = True
                self._spotify_vol.clear()
                self._set_state(State.NORMAL)
                return True
        return False

    def _target_for(self, st: SpotifyVolState) -> float:
        if self.cfg["restore_to_previous_volume"] and st.before_duck is not None:
            return st.before_duck
        return self.cfg["restore_level"]

    def _begin_fade(self, spotify, now: float) -> None:
        for ts in spotify:
            st = self._spotify_vol.setdefault(ts.key, SpotifyVolState())
            start = st.last_set if st.last_set is not None else self._get_vol(ts)
            if start is None:
                continue
            st.fade_from = start
            # Never fade *down*: if the user's level is already above target, keep it.
            st.fade_to = max(start, self._target_for(st))
        self._fade_start = now
        log.info("Other audio quiet for %d ms -> fading Spotify up over %d ms",
                 self.cfg["hold_delay_ms"], self.cfg["fade_duration_ms"])
        self._set_state(State.RESTORING)
        self._fade_step(spotify, now)

    def _fade_step(self, spotify, now: float) -> None:
        dur = self.cfg["fade_duration_ms"] / 1000.0
        t = 1.0 if dur <= 0 else (now - self._fade_start) / dur
        k = _ease(t, self.cfg["fade_curve"])
        for ts in spotify:
            st = self._spotify_vol.get(ts.key)
            if st is None or st.fade_from is None or st.fade_to is None:
                continue  # session appeared mid-fade; leave its volume alone
            self._set_vol(ts, st.fade_from + (st.fade_to - st.fade_from) * k)
        if t >= 1.0:
            log.info("Fade complete")
            self._spotify_vol.clear()
            self._set_state(State.NORMAL)

    def _restore_now(self) -> None:
        """Instant restore (used on pause and exit)."""
        spotify, _ = self._split_sessions()
        for ts in spotify:
            st = self._spotify_vol.get(ts.key) or SpotifyVolState()
            cur = self._get_vol(ts)
            if cur is None:
                continue
            target = self._target_for(st)
            if cur < target:
                self._set_vol(ts, target)
        self._spotify_vol.clear()

    # ---------------------------------------------------------- debug
    def _debug_dump(self, peaks: dict[str, float], spotify) -> None:
        others = " ".join(
            f"{n}={p:.3f}{'*' if p > self.cfg['peak_threshold'] else ''}"
            for n, p in sorted(peaks.items())
        ) or "(none)"
        vols = []
        for ts in spotify:
            v = self._get_vol(ts)
            vols.append(f"{v:.2f}" if v is not None else "?")
        sp = ",".join(vols) if vols else "not running"
        log.debug("[%-9s] Spotify vol=%s | others: %s", self.state.value, sp, others)
