"""Application settings, data locations, logging and the start-with-Windows option."""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import sys
import tempfile
from collections import deque
from pathlib import Path

APP_NAME = "Mouse Pad RGB Controller"
APP_ID = "MousePadRGB"
VERSION = "0.3.1"
ORG = "MousePadRGB"

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

log = logging.getLogger("mprgb")


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_path(relative: str) -> Path:
    """Files shipped with the app (works both from source and from the built .exe)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative


def data_dir() -> Path:
    """Where this user's settings, profiles and logs live."""
    override = os.environ.get("MOUSEPADRGB_DATA")
    if override:
        path = Path(override)
    elif sys.platform == "win32":
        path = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_ID
    else:
        path = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_ID
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json_atomic(path: Path, payload) -> None:
    """Write JSON so that a crash or power cut cannot leave a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: Path, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        log.warning("Could not read %s (%s); using defaults.", path, exc)
        return default


DEFAULTS = {
    "accent": "#00B4FF",
    "start_minimized": False,
    "minimize_to_tray": True,
    "notify_disconnect": True,
    "restore_on_start": True,
    "scan_network_on_start": False,
    "auto_find": True,           # start using the mouse pad unasked when a scan leaves no doubt
    "auto_skip": [],             # devices the user told the app to stop using
    "first_search_shown": False, # the search's answer was shown once without being asked
    "check_updates_on_start": True,  # read the small "newest version" file when the app starts
    "power_limit_ma": 400,
    "keep_on_board": True,       # save the look on the add-on board so it returns at power-up
    "manual_network_hosts": [],
    "mousepad": None,            # the device the user designated as their mouse pad
    "replug_result": None,       # outcome of the last "find my mouse pad" test
    "pad_observations": {},      # what the user saw and measured on the pad (investigation report)
    "window": {"w": 1180, "h": 760},
}


class Settings:
    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "settings.json")
        self.values = dict(DEFAULTS)
        self.load()

    def load(self) -> None:
        stored = read_json(self.path, {})
        if isinstance(stored, dict):
            for key, value in stored.items():
                if key in DEFAULTS:
                    self.values[key] = value

    def save(self) -> None:
        try:
            write_json_atomic(self.path, self.values)
        except OSError as exc:
            log.error("Could not save settings: %s", exc)

    def get(self, key: str):
        return self.values.get(key, DEFAULTS.get(key))

    def set(self, key: str, value, save: bool = True) -> None:
        self.values[key] = value
        if save:
            self.save()


# ---------------------------------------------------------------------------
# Start with Windows (per-user Run key; nothing is installed as a service)
# ---------------------------------------------------------------------------

def autostart_supported() -> bool:
    return sys.platform == "win32"


def _autostart_command() -> str:
    if is_frozen():
        return f'"{sys.executable}" --minimized'
    return f'"{sys.executable}" "{Path(__file__).resolve().parent / "main.py"}" --minimized'


def autostart_enabled() -> bool:
    if not autostart_supported():
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_ID)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    if not autostart_supported():
        raise OSError("Starting with the computer is only available on Windows.")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, APP_ID, 0, winreg.REG_SZ, _autostart_command())
        else:
            try:
                winreg.DeleteValue(key, APP_ID)
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

class MemoryLog(logging.Handler):
    """Keeps recent log lines so the app can show them and put them in reports."""

    def __init__(self, capacity: int = 500):
        super().__init__()
        self.lines: deque[str] = deque(maxlen=capacity)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:  # logging must never take the app down
            pass


memory_log = MemoryLog()


def setup_logging() -> Path:
    log_dir = data_dir() / "logs"
    log_dir.mkdir(exist_ok=True)
    log_file = log_dir / "app.log"
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    try:
        file_handler = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=512_000, backupCount=2, encoding="utf-8")
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    except OSError:
        pass
    memory_log.setFormatter(fmt)
    root.addHandler(memory_log)
    if not is_frozen() and sys.stderr is not None:      # pythonw.exe has no console at all
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)
    return log_file
