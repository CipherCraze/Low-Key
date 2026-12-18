"""
Settings window (tkinter).

Runs as its own process (`main.py --settings`) so Tk never shares a thread with
the tray's Win32 loop. Saving writes config.json; the running ducker notices the
file change and applies it within ~1 second.
"""

from __future__ import annotations

import copy
import ctypes
import logging
import tkinter as tk
from tkinter import messagebox, ttk

import startup
from audio_ducker import APP_NAME, APP_VERSION, DEFAULT_CONFIG, State, load_config, save_config

log = logging.getLogger("settings")

PAD = 10


def _running_audio_apps() -> list[str]:
    """Exe names that currently own an audio session (for the 'ignore' picker)."""
    try:
        from pycaw.pycaw import AudioUtilities
        names = set()
        for s in AudioUtilities.GetAllSessions():
            try:
                if s.Process is not None:
                    names.add(s.Process.name())
            except Exception:
                pass
        return sorted(names, key=str.lower)
    except Exception:
        log.debug("Could not list audio sessions", exc_info=True)
        return []


class PercentSlider(ttk.Frame):
    """Label + 0..100 slider + live value readout, bound to a 0..1 float."""

    def __init__(self, master, text: str, value: float, lo: int = 0, hi: int = 100,
                 suffix: str = "%"):
        super().__init__(master)
        self.suffix = suffix
        self.var = tk.IntVar(value=round(value * 100))
        ttk.Label(self, text=text).grid(row=0, column=0, sticky="w")
        self.readout = ttk.Label(self, width=6, anchor="e", font=("Segoe UI", 10, "bold"))
        self.readout.grid(row=0, column=1, sticky="e")
        scale = ttk.Scale(self, from_=lo, to=hi, orient="horizontal",
                          command=self._changed, length=320)
        scale.set(self.var.get())
        scale.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        self.columnconfigure(0, weight=1)
        self._changed(self.var.get())

    def _changed(self, v) -> None:
        self.var.set(round(float(v)))
        self.readout.config(text=f"{self.var.get()}{self.suffix}")

    def get(self) -> float:
        return self.var.get() / 100.0


class SettingsWindow:
    def __init__(self, config_path: str):
        self.config_path = config_path
        self.cfg = load_config(config_path)

        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} - Settings")
        self.root.resizable(False, False)
        self._set_icon()

        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Section.TLabelframe.Label", font=("Segoe UI", 10, "bold"))

        body = ttk.Frame(self.root, padding=PAD)
        body.grid(sticky="nsew")
        self._build_volume(body).grid(row=0, column=0, sticky="ew")
        self._build_timing(body).grid(row=1, column=0, sticky="ew", pady=(PAD, 0))
        self._build_detection(body).grid(row=2, column=0, sticky="ew", pady=(PAD, 0))
        self._build_general(body).grid(row=3, column=0, sticky="ew", pady=(PAD, 0))
        self._build_buttons(body).grid(row=4, column=0, sticky="ew", pady=(PAD, 0))

        self.root.bind("<Escape>", lambda e: self.root.destroy())
        self.root.update_idletasks()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        x = (self.root.winfo_screenwidth() - w) // 2
        y = (self.root.winfo_screenheight() - h) // 3
        self.root.geometry(f"+{x}+{y}")
        self.root.lift()
        self.root.focus_force()

    def _set_icon(self) -> None:
        try:
            from PIL import ImageTk
            from tray import make_icon
            self._icon = ImageTk.PhotoImage(make_icon(State.NORMAL, 64))
            self.root.iconphoto(True, self._icon)
        except Exception:
            pass

    # ------------------------------------------------------------- sections
    def _build_volume(self, parent) -> ttk.Labelframe:
        f = ttk.Labelframe(parent, text="Volume caps", padding=PAD, style="Section.TLabelframe")
        self.duck = PercentSlider(f, "Spotify volume while other audio plays (ducked)",
                                  self.cfg["duck_level"])
        self.duck.grid(row=0, column=0, sticky="ew")
        self.restore = PercentSlider(f, "Spotify volume when nothing else is playing (normal)",
                                     self.cfg["restore_level"])
        self.restore.grid(row=1, column=0, sticky="ew", pady=(PAD, 0))
        self.restore_prev = tk.BooleanVar(value=self.cfg["restore_to_previous_volume"])
        ttk.Checkbutton(f, variable=self.restore_prev,
                        text="Instead, fade back to whatever volume Spotify had before ducking",
                        command=self._sync_restore_state).grid(row=2, column=0, sticky="w",
                                                               pady=(6, 0))
        self._sync_restore_state()
        f.columnconfigure(0, weight=1)
        return f

    def _sync_restore_state(self) -> None:
        state = "disabled" if self.restore_prev.get() else "!disabled"
        for child in self.restore.winfo_children():
            try:
                child.state([state])
            except tk.TclError:
                pass

    def _spin(self, parent, row: int, label: str, key: str, hint: str, hi: int = 10000,
              step: int = 50) -> tk.StringVar:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=2)
        var = tk.StringVar(value=str(self.cfg[key]))
        ttk.Spinbox(parent, from_=0, to=hi, increment=step, textvariable=var,
                    width=8).grid(row=row, column=1, sticky="w", padx=(8, 4))
        ttk.Label(parent, text=hint, foreground="#666").grid(row=row, column=2, sticky="w")
        return var

    def _build_timing(self, parent) -> ttk.Labelframe:
        f = ttk.Labelframe(parent, text="Timing", padding=PAD, style="Section.TLabelframe")
        self.trigger = self._spin(f, 0, "Duck after", "trigger_delay_ms",
                                  "ms of sustained audio (ignores short pings)")
        self.hold = self._spin(f, 1, "Restore after", "hold_delay_ms",
                               "ms of silence from other apps")
        self.fade = self._spin(f, 2, "Fade-in length", "fade_duration_ms", "ms")
        ttk.Label(f, text="Fade curve").grid(row=3, column=0, sticky="w", pady=2)
        self.curve = tk.StringVar(value=self.cfg["fade_curve"])
        ttk.Combobox(f, textvariable=self.curve, values=("ease_out", "linear"),
                     state="readonly", width=9).grid(row=3, column=1, sticky="w", padx=(8, 4))
        return f

    def _build_detection(self, parent) -> ttk.Labelframe:
        f = ttk.Labelframe(parent, text="Detection", padding=PAD, style="Section.TLabelframe")
        self.threshold = PercentSlider(f, "Sensitivity threshold (lower = reacts to quieter audio)",
                                       self.cfg["peak_threshold"], lo=1, hi=20)
        self.threshold.grid(row=0, column=0, columnspan=3, sticky="ew")

        ttk.Label(f, text="App to duck").grid(row=1, column=0, sticky="w", pady=(PAD, 0))
        self.target = tk.StringVar(value=self.cfg["target_process"])
        ttk.Entry(f, textvariable=self.target, width=24).grid(row=1, column=1, columnspan=2,
                                                              sticky="w", pady=(PAD, 0))

        ttk.Label(f, text="Never duck for these apps (one per line):").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(PAD, 2))
        self.ignored = tk.Text(f, height=5, width=44, font=("Consolas", 9))
        self.ignored.insert("1.0", "\n".join(self.cfg["ignored_apps"]))
        self.ignored.grid(row=3, column=0, columnspan=3, sticky="ew")

        self.pick = tk.StringVar()
        apps = _running_audio_apps()
        picker = ttk.Combobox(f, textvariable=self.pick, values=apps, width=26)
        picker.set("Pick an app playing audio now…" if apps else "")
        picker.grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Button(f, text="Add to list", command=self._add_ignored).grid(
            row=4, column=2, sticky="e", pady=(6, 0))
        f.columnconfigure(2, weight=1)
        return f

    def _add_ignored(self) -> None:
        name = self.pick.get().strip()
        if not name or name.endswith("…"):
            return
        current = self._ignored_list()
        if name.lower() not in (a.lower() for a in current):
            current.append(name)
            self.ignored.delete("1.0", "end")
            self.ignored.insert("1.0", "\n".join(current))

    def _ignored_list(self) -> list[str]:
        return [ln.strip() for ln in self.ignored.get("1.0", "end").splitlines() if ln.strip()]

    def _build_general(self, parent) -> ttk.Labelframe:
        f = ttk.Labelframe(parent, text="General", padding=PAD, style="Section.TLabelframe")
        self.autostart = tk.BooleanVar(value=startup.is_enabled())
        ttk.Checkbutton(f, text="Start automatically when I sign in to Windows",
                        variable=self.autostart).grid(row=0, column=0, sticky="w")
        self.start_paused = tk.BooleanVar(value=self.cfg["start_paused"])
        ttk.Checkbutton(f, text="Start paused", variable=self.start_paused).grid(
            row=1, column=0, sticky="w", pady=(4, 0))
        return f

    def _build_buttons(self, parent) -> ttk.Frame:
        f = ttk.Frame(parent)
        ttk.Label(f, text=f"v{APP_VERSION}", foreground="#888").pack(side="left")
        ttk.Button(f, text="Save", command=self._save, default="active").pack(side="right")
        ttk.Button(f, text="Cancel", command=self.root.destroy).pack(side="right", padx=6)
        ttk.Button(f, text="Reset to defaults", command=self._reset).pack(side="right")
        return f

    # ------------------------------------------------------------- actions
    @staticmethod
    def _int(var: tk.StringVar, fallback: int) -> int:
        try:
            return max(0, int(float(var.get())))
        except ValueError:
            return fallback

    def _collect(self) -> dict:
        cfg = copy.deepcopy(self.cfg)
        cfg.update(
            duck_level=self.duck.get(),
            restore_level=self.restore.get(),
            restore_to_previous_volume=self.restore_prev.get(),
            peak_threshold=self.threshold.get(),
            trigger_delay_ms=self._int(self.trigger, self.cfg["trigger_delay_ms"]),
            hold_delay_ms=self._int(self.hold, self.cfg["hold_delay_ms"]),
            fade_duration_ms=self._int(self.fade, self.cfg["fade_duration_ms"]),
            fade_curve=self.curve.get(),
            target_process=self.target.get().strip() or "Spotify.exe",
            ignored_apps=self._ignored_list(),
            start_paused=self.start_paused.get(),
        )
        return cfg

    def _save(self) -> None:
        cfg = self._collect()
        if not cfg["restore_to_previous_volume"] and cfg["duck_level"] >= cfg["restore_level"]:
            if not messagebox.askyesno(
                    APP_NAME, "The ducked volume is not lower than the normal volume, so "
                              "ducking will have no effect.\n\nSave anyway?", parent=self.root):
                return
        try:
            save_config(self.config_path, cfg)
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Could not save settings:\n{e}", parent=self.root)
            return
        if self.autostart.get() != startup.is_enabled():
            if not startup.set_enabled(self.autostart.get()):
                messagebox.showwarning(APP_NAME, "Settings saved, but the Windows startup "
                                                 "entry could not be changed.", parent=self.root)
        self.root.destroy()

    def _reset(self) -> None:
        if messagebox.askyesno(APP_NAME, "Reset all settings to their defaults?",
                               parent=self.root):
            save_config(self.config_path, copy.deepcopy(DEFAULT_CONFIG))
            self.root.destroy()
            run_settings(self.config_path)  # reopen with fresh values

    def run(self) -> None:
        self.root.mainloop()


def run_settings(config_path: str) -> None:
    try:  # crisp text on high-DPI screens
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    SettingsWindow(config_path).run()
