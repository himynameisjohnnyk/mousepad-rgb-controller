"""The lighting engine.

Owns the connection to whichever device shows the colours, and runs on its own
thread: it renders the current effect, sends frames, notices failures and
reports status.  The user interface never touches a device directly.

A device that can run a look by itself (the add-on controller board with
firmware 2) is handed the look instead of a stream of frames; the engine then
keeps asking it for its status, which is also how a lost connection is noticed.

A "link" wraps one protocol:

* LampArrayLink - HID LampArray (USB or Bluetooth)
* SerialLink    - add-on controller board on a USB serial port
* WledLink      - WLED controller on the network
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Callable

from PySide6.QtCore import QThread, Signal

import effects
import hid_descriptor as hd
from effects import LightingState
from external_controller import ControllerInfo, ControllerStatus, ExternalController
from hid_controller import LampArrayDevice, LampArrayInfo
from network_lighting import WledController
from usb_communication import HidTransport, SerialTransport

log = logging.getLogger("mprgb.engine")

RGB = tuple[int, int, int]
MAX_FPS = 30.0


class Link:
    """An open connection to something that can show colours."""

    protocol = ""
    label = ""
    zones = 0
    max_fps = MAX_FPS
    current_limit_ma: int | None = None     # host-side dimming for USB-powered LED strips
    needs_keepalive = False
    keepalive_seconds = 1.0
    acknowledges = True                     # does the device confirm each command?
    dim_factor = 1.0                        # < 1 when the device itself dimmed the look

    def open(self) -> None:
        raise NotImplementedError

    def show(self, frame: list[RGB], animated: bool) -> None:
        raise NotImplementedError

    def apply_look(self, state: LightingState) -> bool:
        """Let the device run this look by itself.  False: the engine sends frames instead."""
        return False

    def poll(self) -> None:
        """Called every couple of seconds while the device runs the look itself.
        Raises when the device no longer answers."""

    def close(self, release: bool = False) -> None:
        raise NotImplementedError

    def alive(self) -> bool:
        return True

    def facts(self) -> list[str]:
        """What the device reported about itself, for display."""
        return []


class LampArrayLink(Link):
    protocol = "hid-lamparray"

    def __init__(self, path: bytes, label: str):
        self.label = label
        self.transport = HidTransport(path)
        self.device: LampArrayDevice | None = None
        self.info: LampArrayInfo | None = None

    def open(self) -> None:
        self.transport.open()
        try:
            descriptor = hd.parse(self.transport.report_descriptor())
            self.device = LampArrayDevice(self.transport, descriptor)
            self.info = self.device.read_info()
            self.device.set_autonomous(False)       # this app now drives the lamps
        except Exception:
            self.transport.close()
            raise
        self.zones = self.info.lamp_count
        if self.info.min_update_interval_us > 0:
            self.max_fps = min(MAX_FPS, 1_000_000 / self.info.min_update_interval_us)

    def show(self, frame: list[RGB], animated: bool) -> None:
        assert self.device is not None
        self.device.set_lamps(frame)

    def close(self, release: bool = False) -> None:
        if self.device is not None and release and self.transport.is_open:
            try:
                self.device.set_autonomous(True)    # hand the lamps back to the device
            except OSError as exc:
                log.info("Could not hand the lamps back: %s", exc)
        self.transport.close()

    def facts(self) -> list[str]:
        if self.info is None:
            return []
        i = self.info
        out = [f"{i.lamp_count} lamp(s), {i.programmable_count} programmable",
               f"Declared kind: {i.kind_name}"]
        if i.width_um or i.height_um:
            out.append(f"Lit area: {i.width_um / 1000:.0f} × {i.height_um / 1000:.0f} mm")
        if i.min_update_interval_us:
            out.append(f"Fastest update: every {i.min_update_interval_us / 1000:.1f} ms")
        return out


class SerialLink(Link):
    protocol = "mprgb-serial"

    SAVE_AFTER_SECONDS = 5.0     # a look is kept on the board once it has stayed this long

    def __init__(self, port: str, label: str, power_limit_ma: int = 400, keep_on_board: bool = True):
        self.label = label
        self.port = port
        self.transport = SerialTransport(port)
        self.controller = ExternalController(self.transport)
        self.info = ControllerInfo()
        self.board_status: ControllerStatus | None = None
        self.saved_on_board = False
        self._power_limit = power_limit_ma
        self._keep_on_board = keep_on_board
        self._save_at: float | None = None

    def _apply(self, info: ControllerInfo) -> None:
        self.info = info
        self.zones = info.zones
        self.max_fps = min(MAX_FPS, float(info.max_fps))
        limits = [v for v in (self._power_limit, info.limit_ma) if v]
        self.current_limit_ma = min(limits) if (limits and info.led_type == "ws2812") else None

    def open(self) -> None:
        self.transport.open()
        try:
            self._apply(self.controller.handshake())
        except Exception:
            self.transport.close()
            raise

    def configure(self, led_type: str, count: int, order: str) -> ControllerInfo:
        self._apply(self.controller.configure(led_type, count, order))
        return self.info

    def show(self, frame: list[RGB], animated: bool) -> None:
        self.controller.show(frame)
        self._save_at, self.saved_on_board = None, False

    def apply_look(self, state: LightingState) -> bool:
        if not self.controller.apply_look(state):
            return False
        self.saved_on_board = False
        self._save_at = (time.monotonic() + self.SAVE_AFTER_SECONDS) if self._keep_on_board else None
        return True

    def _save_if_due(self, force: bool = False) -> None:
        if self._save_at is not None and (force or time.monotonic() >= self._save_at):
            self._save_at = None
            self.controller.save_look()
            self.saved_on_board = True

    def poll(self) -> None:
        self._save_if_due()
        self.board_status = self.controller.status()
        self.dim_factor = max(0.0, min(1.0, self.board_status.dim_percent / 100.0))

    def close(self, release: bool = False) -> None:
        if self.transport.is_open:
            try:                              # closing right after a change: keep it anyway
                self._save_if_due(force=True)
            except OSError as exc:
                log.info("Could not save the look on the board: %s", exc)
        self.transport.close()

    def facts(self) -> list[str]:
        i = self.info
        if not i.configured:
            return [f"Controller firmware v{i.firmware} on {self.port}",
                    "Not set up yet: it has not been told what LEDs are connected."]
        kind = "addressable LEDs" if i.led_type == "ws2812" else "non-addressable RGB"
        out = [f"Controller firmware v{i.firmware} on {self.port}", f"Drives {kind}"]
        if i.led_type == "ws2812":
            out += [f"{i.count} LED(s), colour order {i.order}",
                    f"Current limited to about {self.current_limit_ma} mA"]
        if i.runs_effects:
            out.append("The board runs the effects itself, so they carry on while this app is closed")
        else:
            out.append("Older controller program: effects are sent from this app and stop when it closes")
        b = self.board_status
        if b is not None:
            doing = {"board": f"running “{b.effect}” by itself", "host": "showing this app's frames",
                     "off": "lights off", "unset": "not set up"}.get(b.mode, b.mode)
            line = f"Board reports: {doing}, on for {_duration(b.uptime_s)}"
            if i.led_type == "ws2812":
                line += f", about {b.current_ma} mA to the LEDs (its own estimate)"
            out.append(line)
        if self.saved_on_board:
            out.append("This look is saved on the board and returns whenever it gets power")
        return out


def _duration(seconds: int) -> str:
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 5400:
        return f"{seconds // 60} min"
    return f"{seconds / 3600:.1f} h"


class WledLink(Link):
    protocol = "wled"
    acknowledges = False

    def __init__(self, host: str, label: str):
        self.label = label
        self.controller = WledController(host)
        self._mode = ""
        self._solid: RGB | None = None

    @property
    def needs_keepalive(self) -> bool:      # type: ignore[override]
        return self._mode == "realtime"

    def open(self) -> None:
        info = self.controller.open()
        self.zones = info.led_count

    def show(self, frame: list[RGB], animated: bool) -> None:
        if not animated and len(set(frame)) == 1:
            if self._mode != "solid" or self._solid != frame[0]:
                self.controller.show_solid(frame[0])    # persists on the controller itself
                self._mode, self._solid = "solid", frame[0]
            return
        self.controller.show(frame)
        self._mode = "realtime"

    def close(self, release: bool = False) -> None:
        self.controller.close()

    def alive(self) -> bool:
        return self.controller.alive()

    def facts(self) -> list[str]:
        i = self.controller.info
        if i is None:
            return []
        return [f"WLED {i.version} at {i.host}", f"{i.led_count} LED(s) configured in WLED",
                "Moving effects are streamed over Wi-Fi and stop if this app closes; "
                "a steady colour stays on the controller."]


@dataclass
class EngineStatus:
    state: str = "idle"              # idle | connecting | connected | needs-setup | error
    device_key: str = ""
    label: str = ""
    protocol: str = ""
    zones: int = 0
    error: str = ""
    frames_sent: int = 0
    last_ok: float = 0.0             # time of the last frame the transport accepted
    acknowledged: bool = True
    dim_factor: float = 1.0          # < 1 when the frame was dimmed to respect the power limit
    on_device: bool = False          # the device runs the look itself (no frames are streamed)
    facts: list[str] = field(default_factory=list)

    @property
    def connected(self) -> bool:
        return self.state in ("connected", "needs-setup")


class LightingEngine(QThread):
    statusChanged = Signal(object)          # EngineStatus (a copy)
    applied = Signal()                      # the current look reached the device
    operationFinished = Signal(str, bool, str)   # name, ok, message

    def __init__(self, parent=None):
        super().__init__(parent)
        self._commands: queue.Queue[Callable[[], None]] = queue.Queue()
        self._wake = threading.Event()
        self._stop = False
        self._lock = threading.Lock()
        self._state = LightingState()
        self._state_version = 0
        self._applied_version = -1
        self._link: Link | None = None
        self._last_frame: list[RGB] | None = None
        self._look_version = -1          # the look last offered to the device to run itself
        self._on_device = False
        self._last_poll = 0.0
        self._last_send = 0.0
        self._last_alive_check = 0.0
        self._last_status_emit = 0.0
        self.status = EngineStatus()

    # -- called from the user-interface thread ---------------------------------
    def set_state(self, state: LightingState) -> None:
        with self._lock:
            self._state = state.copy()
            self._state_version += 1
        self._wake.set()

    def connect_link(self, link: Link, device_key: str) -> None:
        self._commands.put(lambda: self._do_connect(link, device_key))
        self._wake.set()

    def disconnect_link(self, release: bool = False, reason: str = "") -> None:
        self._commands.put(lambda: self._do_disconnect(release, reason))
        self._wake.set()

    def configure_controller(self, led_type: str, count: int, order: str) -> None:
        self._commands.put(lambda: self._do_configure(led_type, count, order))
        self._wake.set()

    def resend(self) -> None:
        """Send the current frame again even if it has not changed."""
        self._commands.put(self._forget_last_frame)
        self._wake.set()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()

    # -- engine thread -----------------------------------------------------------
    def _forget_last_frame(self) -> None:
        self._last_frame = None
        self._look_version = -1
        link = self._link
        if isinstance(link, SerialLink):
            link.controller.forget_look()

    def _emit(self) -> None:
        self._last_status_emit = time.monotonic()
        self.statusChanged.emit(replace(self.status, facts=list(self.status.facts)))

    def _close_link(self, release: bool) -> None:
        link, self._link = self._link, None
        self._last_frame = None
        self._look_version, self._on_device = -1, False
        if link is not None:
            try:
                link.close(release)
            except Exception:
                log.exception("Closing the device failed")

    def _do_connect(self, link: Link, device_key: str) -> None:
        self._close_link(release=False)
        self.status = EngineStatus(state="connecting", device_key=device_key, label=link.label,
                                   protocol=link.protocol)
        self._emit()
        try:
            link.open()
        except Exception as exc:
            log.warning("Could not connect to %s: %s", link.label, exc)
            self.status.state, self.status.error = "error", str(exc)
            self._emit()
            return
        self._link = link
        self._last_alive_check = time.monotonic()
        self.status.state = "connected" if link.zones > 0 else "needs-setup"
        self.status.zones = link.zones
        self.status.acknowledged = link.acknowledges
        self.status.facts = link.facts()
        log.info("Connected to %s (%s, %d zone(s))", link.label, link.protocol, link.zones)
        self._emit()

    def _do_disconnect(self, release: bool, reason: str) -> None:
        had_link = self._link is not None
        self._close_link(release)
        key, label = self.status.device_key, self.status.label
        self.status = EngineStatus(state="error" if reason else "idle", error=reason,
                                   device_key=key if reason else "", label=label if reason else "")
        if had_link or reason:
            self._emit()

    def _do_configure(self, led_type: str, count: int, order: str) -> None:
        link = self._link
        if not isinstance(link, SerialLink):
            self.operationFinished.emit("configure", False,
                                        "No controller board is connected.")
            return
        try:
            info = link.configure(led_type, count, order)
        except Exception as exc:
            self.operationFinished.emit("configure", False, str(exc))
            return
        self._last_frame = None
        self._look_version, self._on_device = -1, False
        self.status.zones = link.zones
        self.status.state = "connected" if link.zones > 0 else "needs-setup"
        self.status.facts = link.facts()
        self._emit()
        self.operationFinished.emit("configure", True,
                                    f"The board now drives {info.zones} zone(s).")

    def _fail(self, exc: Exception) -> None:
        log.warning("Lost the device: %s", exc)
        self._close_link(release=False)
        self.status.state, self.status.error = "error", str(exc)
        self._emit()

    def run(self) -> None:
        started = time.monotonic()
        while not self._stop:
            while True:
                try:
                    command = self._commands.get_nowait()
                except queue.Empty:
                    break
                try:
                    command()
                except Exception:
                    log.exception("Engine command failed")
            link = self._link
            if link is None or link.zones <= 0:
                self._wake.wait(0.25)
                self._wake.clear()
                continue

            with self._lock:
                state, version = self._state, self._state_version
            now = time.monotonic()
            if version != self._look_version:       # a new look: can the device run it itself?
                try:
                    self._on_device = link.apply_look(state)
                except Exception as exc:
                    self._fail(exc)
                    continue
                self._look_version = version
                self.status.on_device = self._on_device
                if self._on_device:
                    self._last_frame = None
                    self._last_poll = now - 1.5      # ask how it is doing shortly
                    self.status.frames_sent += 1
                    self.status.last_ok = time.time()
                    self._applied_version = version
                    self.applied.emit()
            if self._on_device:
                if now - self._last_poll >= 2.0:
                    self._last_poll = now
                    try:
                        link.poll()
                    except Exception as exc:
                        self._fail(exc)
                        continue
                    self.status.last_ok = time.time()
                    self.status.dim_factor = link.dim_factor
                    self.status.facts = link.facts()
                if now - self._last_status_emit > 1.0:
                    self._emit()
                self._wake.wait(0.25)
                self._wake.clear()
                continue
            animated = effects.is_animated(state)
            frame = effects.render(state, now - started, link.zones)
            factor = 1.0
            if link.current_limit_ma:
                frame, factor = effects.limit_current(frame, link.current_limit_ma)
            due = frame != self._last_frame or (
                link.needs_keepalive and now - self._last_send >= link.keepalive_seconds)
            if due:
                try:
                    link.show(frame, animated)
                except Exception as exc:
                    self._fail(exc)
                    continue
                self._last_frame, self._last_send = frame, now
                self.status.frames_sent += 1
                self.status.last_ok = time.time()
                self.status.dim_factor = factor
                if version != self._applied_version:
                    self._applied_version = version
                    self.applied.emit()
            if not link.acknowledges and now - self._last_alive_check > 6.0:
                self._last_alive_check = now
                if not link.alive():
                    self._fail(OSError("The controller stopped answering on the network."))
                    continue
            if now - self._last_status_emit > 1.0:
                self._emit()
            self._wake.wait(1.0 / max(1.0, min(MAX_FPS, link.max_fps)) if animated else 0.2)
            self._wake.clear()
        self._close_link(release=False)
