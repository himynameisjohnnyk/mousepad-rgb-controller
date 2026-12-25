"""The lighting engine.

Owns the connection to whichever device shows the colours, and runs on its own
thread: it renders the current effect, sends frames, notices failures and
reports status.  The user interface never touches a device directly.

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
from external_controller import ControllerInfo, ExternalController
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

    def open(self) -> None:
        raise NotImplementedError

    def show(self, frame: list[RGB], animated: bool) -> None:
        raise NotImplementedError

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

    def __init__(self, port: str, label: str, power_limit_ma: int = 400):
        self.label = label
        self.port = port
        self.transport = SerialTransport(port)
        self.controller = ExternalController(self.transport)
        self.info = ControllerInfo()
        self._power_limit = power_limit_ma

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

    def close(self, release: bool = False) -> None:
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
        return out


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

    def _emit(self) -> None:
        self._last_status_emit = time.monotonic()
        self.statusChanged.emit(replace(self.status, facts=list(self.status.facts)))

    def _close_link(self, release: bool) -> None:
        link, self._link = self._link, None
        self._last_frame = None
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
