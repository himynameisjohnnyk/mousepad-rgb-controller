"""Application core: ties detection, the lighting engine, profiles and settings together.

No widgets here.  The interface observes this object's signals and calls its
methods, so the hardware side stays separate from the screens.
"""
from __future__ import annotations

import logging
import time

from PySide6.QtCore import QObject, QTimer, Signal

import diagnostics
import effects
import hardware_investigation
import settings as app_settings
import updater
from device_database import DeviceDatabase
from effects import LightingState
from hardware_investigation import Evidence, Observations
from lighting_engine import (EngineStatus, LampArrayLink, LightingEngine, Link, SerialLink,
                             WledLink)
from profiles import ProfileStore
from settings import Settings
from usb_communication import BackgroundTasks
from usb_detection import (AutoFind, DetectedDevice, DetectionWorker, ReplugResult, ReplugTest,
                           Snapshot, auto_find)

log = logging.getLogger("mprgb.core")


class AppCore(QObject):
    snapshotChanged = Signal(object)        # Snapshot
    engineChanged = Signal(object)          # EngineStatus
    stateChanged = Signal(object)           # LightingState
    mousepadChanged = Signal()              # the chosen device changed
    notification = Signal(str, str)         # title, text
    networkScanning = Signal(bool)
    replugProgress = Signal()
    investigationFinished = Signal(object, object)   # Investigation | None, error | None
    operationFinished = Signal(str, bool, str)
    updateChecked = Signal(object, str, bool)   # UpdateInfo | None, what went wrong, asked by the user
    updateInstalled = Signal(bool, str)         # installed, message

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.settings = Settings()
        self.db = DeviceDatabase()
        self.profiles = ProfileStore()
        self.tasks = BackgroundTasks(self)

        self.snapshot: Snapshot | None = None
        self.found: AutoFind | None = None                  # the automatic search's latest answer
        self.auto_chosen = ""                               # device picked without being asked
        self.update_info: updater.UpdateInfo | None = None  # the newest version, once asked
        self.update_busy = False
        self.status = EngineStatus()
        self.replug: ReplugTest | None = None
        self.last_investigation: diagnostics.Investigation | None = None
        self.profile_name: str | None = None
        self.override_state: LightingState | None = None    # temporary look (verification)

        last = self.profiles.last
        if last is not None and self.settings.get("restore_on_start"):
            self.state = last.state.copy()
            self.profile_name = last.profile
            self._restoring = True
        else:
            self.state = LightingState()
            self._restoring = False

        self.engine = LightingEngine(self)
        self.engine.statusChanged.connect(self._on_engine_status)
        self.engine.applied.connect(self._on_applied)
        self.engine.operationFinished.connect(self.operationFinished)
        self.engine.set_state(self.state)

        self.detector = DetectionWorker(self.db, lambda: self.settings.get("manual_network_hosts"), self)
        self.detector.snapshotReady.connect(self._on_snapshot)
        self.detector.networkScanStarted.connect(lambda: self.networkScanning.emit(True))
        self.detector.networkScanFinished.connect(lambda _n: self.networkScanning.emit(False))

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(900)
        self._save_timer.timeout.connect(self._remember)
        self._retry_timer = QTimer(self)
        self._retry_timer.setInterval(8000)
        self._retry_timer.timeout.connect(self._retry_connection)
        self._was_connected = False
        self._lost_at = 0.0
        self._connect_attempt_key = ""
        self._shut_down = False

    # -- lifecycle -----------------------------------------------------------
    def start(self) -> None:
        self.engine.start()
        pad = self.mousepad
        wants_network = bool(pad and pad.get("bus") == "network")
        self.detector.start()
        if wants_network or self.settings.get("scan_network_on_start"):
            self.detector.rescan(network=True)
        self._retry_timer.start()

    def shutdown(self) -> None:
        if self._shut_down:
            return
        self._shut_down = True
        self._retry_timer.stop()
        self._save_timer.stop()
        self._remember()
        pad = self.mousepad
        if pad and self.status.connected:
            self.db.set_software(pad["match_id"], "shutdown", True,
                                 "Last look was sent before closing.")
        self.detector.stop()
        self.engine.stop()
        self.detector.wait(4000)
        self.engine.wait(4000)
        self.tasks.shutdown()

    # -- lighting state --------------------------------------------------------
    def set_state(self, state: LightingState, profile: str | None = None,
                  keep_profile: bool = False) -> None:
        self.state = state.copy()
        if not keep_profile:
            self.profile_name = profile
        if self.override_state is None:
            self.engine.set_state(self.state)
        self.stateChanged.emit(self.state)
        self._save_timer.start()

    def update_state(self, **changes) -> None:
        state = self.state.copy()
        for key, value in changes.items():
            setattr(state, key, value)
        # Editing a loaded profile means the lights no longer match it exactly.
        self.set_state(state, profile=None)

    def set_override(self, state: LightingState | None) -> None:
        """Temporarily show something else (used by the verification checks)."""
        self.override_state = state.copy() if state is not None else None
        self.engine.set_state(self.override_state or self.state)

    def _remember(self) -> None:
        pad = self.mousepad
        applied = bool(self.status.connected and self.status.frames_sent)
        self.profiles.remember(self.state, self.profile_name,
                               pad["match_id"] if pad else None, applied)

    @property
    def zones(self) -> int:
        """Zones of the connected device, or 0 when nothing controllable is connected."""
        return self.status.zones if self.status.connected else 0

    # -- profiles --------------------------------------------------------------
    def save_profile(self, name: str, overwrite: bool = False) -> None:
        profile = self.profiles.save(name, self.state, overwrite)
        self.profile_name = profile.name
        self._remember()
        self.stateChanged.emit(self.state)

    def load_profile(self, name: str) -> None:
        self.set_state(self.profiles.get(name).state, profile=name)

    # -- the chosen mouse pad ----------------------------------------------------
    @property
    def mousepad(self) -> dict | None:
        pad = self.settings.get("mousepad")
        return pad if isinstance(pad, dict) and pad.get("match_id") else None

    def mousepad_device(self) -> DetectedDevice | None:
        pad = self.mousepad
        if not pad or self.snapshot is None:
            return None
        return self.snapshot.find_match(pad["match_id"]) or self.snapshot.by_key(pad.get("key", ""))

    def can_choose(self, device: DetectedDevice) -> tuple[bool, str]:
        if device.support in ("supported", "candidate"):
            return True, ""
        return False, device.support_reason

    def choose_device(self, device: DetectedDevice) -> None:
        ok, reason = self.can_choose(device)
        if not ok:
            raise ValueError(reason)
        self.engine.disconnect_link(release=True)
        self._set_auto_skip(device.match_id, False)
        self.settings.set("mousepad", {
            "key": device.key, "match_id": device.match_id, "name": device.name,
            "bus": device.bus, "protocol": device.protocol,
            "host": device.network.host if device.network else None})
        self.db.describe_device(device.match_id, device.name, device.protocol)
        self._connect_attempt_key = ""
        self.mousepadChanged.emit()
        self._evaluate_connection()

    def forget_device(self) -> None:
        pad = self.mousepad
        if pad:                                 # told to stop: do not pick it up again unasked
            self._set_auto_skip(pad["match_id"], True)
        self.auto_chosen = ""
        self.engine.disconnect_link(release=True)
        self.settings.set("mousepad", None)
        self._was_connected = False
        self.mousepadChanged.emit()

    # -- the automatic search ------------------------------------------------------
    def _set_auto_skip(self, match_id: str, skip: bool) -> None:
        listed = [m for m in (self.settings.get("auto_skip") or []) if m != match_id]
        if skip:
            listed.append(match_id)
        if listed != (self.settings.get("auto_skip") or []):
            self.settings.set("auto_skip", listed)
        if self.snapshot is not None:
            self.found = auto_find(self.snapshot, listed)

    def _auto_choose(self) -> None:
        """Start using the mouse pad without being asked, when the scan leaves no doubt."""
        found = self.found
        if (found is None or found.pick is None or self.mousepad is not None
                or not self.settings.get("auto_find")):
            return
        device = found.pick
        log.info("The automatic search picked %s (%s).", device.name, device.match_id)
        self.choose_device(device)
        self.auto_chosen = device.match_id
        self.notification.emit("Mouse pad found",
                               f"{device.name} was found automatically. Connecting to its lighting.")

    def search(self, network: bool = False) -> float:
        """Look again now.  Returns the time of the request: a scan that started later answers it."""
        asked = time.time()
        self.detector.rescan(network=network)
        return asked

    def make_link(self, device: DetectedDevice) -> Link:
        if device.protocol == "hid-lamparray" and device.lamparray_interfaces:
            return LampArrayLink(device.lamparray_interfaces[0].path, device.name)
        if device.protocol == "mprgb-serial":
            port = next((p for p in device.ports if self.db.is_controller_board_vendor(p.vid)),
                        device.ports[0] if device.ports else None)
            if port is None:
                raise ValueError("The board has no serial port to talk to.")
            return SerialLink(port.device, device.name, int(self.settings.get("power_limit_ma")),
                              keep_on_board=bool(self.settings.get("keep_on_board")))
        if device.protocol == "wled" and device.network is not None:
            return WledLink(device.network.host, device.name)
        raise ValueError("No supported lighting protocol for this device.")

    def _evaluate_connection(self) -> None:
        """Connect when the chosen device is present; let go when it is not."""
        pad = self.mousepad
        if pad is None or self.snapshot is None:
            return
        device = self.mousepad_device()
        busy = self.status.state in ("connecting", "connected", "needs-setup")
        if device is None:
            # A network controller is not re-listed by every USB scan; the engine watches it.
            if busy and pad.get("bus") != "network":
                self.engine.disconnect_link(reason="The device was disconnected.")
            return
        key = pad["match_id"]
        self.db.set_software(key, "detection", True, f"Found as {device.name} over {device.bus_label}.")
        ident = f"{device.manufacturer or 'Unknown maker'}, ID {device.id_text}"
        self.db.set_software(key, "identification", True, ident)
        if busy or self._connect_attempt_key == device.key + str(self.snapshot.when):
            return
        self._connect_attempt_key = device.key + str(self.snapshot.when)
        try:
            link = self.make_link(device)
        except ValueError as exc:
            log.warning("Cannot connect to %s: %s", device.name, exc)
            return
        self.engine.connect_link(link, key)

    def _retry_connection(self) -> None:
        pad = self.mousepad
        if pad is None or self.status.state in ("connecting", "connected", "needs-setup"):
            return
        if pad.get("bus") == "network":
            self.detector.rescan(network=True)
        elif self.mousepad_device() is not None:
            self._connect_attempt_key = ""
            self._evaluate_connection()

    # -- events from the workers -------------------------------------------------
    def _on_snapshot(self, snapshot: Snapshot) -> None:
        self.snapshot = snapshot
        self.found = auto_find(snapshot, self.settings.get("auto_skip") or [])
        if self.replug is not None and self.replug.state != ReplugTest.DONE:
            self.replug.feed(snapshot)
            self.replugProgress.emit()
        self._auto_choose()
        self.snapshotChanged.emit(snapshot)
        self._evaluate_connection()

    def _on_engine_status(self, status: EngineStatus) -> None:
        previous, self.status = self.status, status
        pad = self.mousepad
        key = pad["match_id"] if pad else ""
        if status.connected and not previous.connected:
            if key:
                info = self.db.protocol(status.protocol)
                self.db.set_software(key, "interface", True,
                                     f"Opened using {info.name if info else status.protocol}.")
                self.db.set_software(key, "communication", True,
                                     "; ".join(status.facts[:2]) or "The device answered.")
                if self._was_connected:
                    self.db.set_software(key, "reconnect", True,
                                         "Reconnected and the look was sent again.")
                    self.notification.emit("Mouse pad reconnected",
                                           f"{status.label} is back; restoring your lighting.")
            self._was_connected = True
        if previous.connected and not status.connected and status.state == "error":
            self._lost_at = time.time()
            if self.settings.get("notify_disconnect"):
                self.notification.emit("Mouse pad disconnected",
                                       f"{previous.label or 'The lighting device'} is no longer "
                                       "reachable. Lighting will be restored when it returns.")
        if status.state == "error" and previous.state == "connecting" and key:
            self.db.set_software(key, "interface", False, status.error)
        if status.frames_sent and not previous.frames_sent and key:
            detail = ("The device acknowledged the command." if status.acknowledged else
                      "Sent; this protocol gives no acknowledgement.")
            self.db.set_software(key, "command", True, detail)
        self.engineChanged.emit(status)

    def _on_applied(self) -> None:
        pad = self.mousepad
        if not pad:
            return
        key = pad["match_id"]
        shown = self.override_state or self.state
        self.db.set_software(key, "color", True, "A colour frame was accepted by the device.")
        if shown.brightness < 100:
            self.db.set_software(key, "brightness", True, f"Sent at {shown.brightness}% brightness.")
        if effects.is_animated(shown):
            name = effects.EFFECTS[shown.effect].name
            self.db.set_software(key, "effects", True,
                                 f"The device accepted “{name}” and runs it itself." if self.status.on_device
                                 else f"“{name}” frames are being sent.")
        if self._restoring:
            self._restoring = False
            self.db.set_software(key, "restart", True, "The saved look was sent again after starting.")
        self._save_timer.start()

    # -- scanning ----------------------------------------------------------------
    def rescan(self, network: bool = False) -> None:
        self.detector.rescan(network=network)

    def add_network_host(self, host: str) -> None:
        hosts = list(self.settings.get("manual_network_hosts") or [])
        if host not in hosts:
            hosts.append(host)
            self.settings.set("manual_network_hosts", hosts)
        self.rescan(network=True)

    # -- unplug / replug test ------------------------------------------------------
    def replug_start(self) -> bool:
        if self.snapshot is None:
            return False
        self.replug = ReplugTest()
        self.replug.start(self.snapshot)
        return True

    def replug_confirm_unplugged(self) -> None:
        if self.replug is not None:
            self.replug.confirm_unplugged()
            self.rescan()

    def replug_finish(self) -> ReplugResult | None:
        if self.replug is None:
            return None
        result = self.replug.finish()
        self.settings.set("replug_result", {
            "verdict": result.verdict, "when": time.strftime("%Y-%m-%d %H:%M"),
            "devices": [f"{d.name} [{d.id_text}] {d.support}" for d in result.devices]})
        return result

    def replug_cancel(self) -> None:
        self.replug = None

    # -- investigation ---------------------------------------------------------------
    def investigate(self, device: DetectedDevice) -> None:
        # The chosen device's link owns its interface; release it while it is being read.
        pad = self.mousepad
        if pad and pad["match_id"] == device.match_id and self.status.connected:
            self.engine.disconnect_link(release=False)

        def done(result, error):
            if result is not None:
                self.last_investigation = result
            self.investigationFinished.emit(result, error)
            self._connect_attempt_key = ""
            self._evaluate_connection()

        self.tasks.run(lambda: diagnostics.investigate(device, self.db), done)

    def report_text(self) -> str:
        return (diagnostics.build_report(self.snapshot, self.status, self.settings.values,
                                         self.db, self.last_investigation)
                + "\n\n" + self.hardware_report().text())

    # -- updates ---------------------------------------------------------------------------
    @property
    def can_update(self) -> bool:
        """Only the downloaded package can replace its own program files."""
        return updater.portable_root() is not None

    def update_blocker(self, info: updater.UpdateInfo | None = None) -> str:
        """Why the newest version cannot be installed from inside the program ("" = it can)."""
        info = info or self.update_info
        root = updater.portable_root()
        if root is None:
            return "This copy was not started from the downloaded package, so it cannot update itself."
        if info is not None and info.needs_runtime > updater.runtime_level(root):
            return (f"Version {info.version} needs the complete package to be downloaded again; "
                    "it cannot be installed from inside the program.")
        return ""

    def _run_update_task(self, work, finished) -> None:
        def guarded():
            try:
                return work(), ""
            except updater.UpdateError as exc:
                return None, str(exc)

        def done(result, error):
            self.update_busy = False
            info, problem = result if result is not None else (None, "Something went wrong; "
                                                                "the details are in the log.")
            finished(info, problem)

        self.update_busy = True
        self.tasks.run(guarded, done)

    def check_for_update(self, asked: bool = True) -> bool:
        if self.update_busy:
            return False

        def finished(info, problem):
            if info is not None:
                self.update_info = info
            self.updateChecked.emit(info, problem, asked)

        self._run_update_task(updater.check, finished)
        return True

    def install_update(self) -> bool:
        root, info = updater.portable_root(), self.update_info
        if self.update_busy or root is None or info is None:
            return False
        self._run_update_task(lambda: updater.update(root, info=info),
                              lambda done, problem: self.updateInstalled.emit(
                                  done is not None, problem or f"Version {done.version} is installed."))
        return True

    # -- hardware investigation ----------------------------------------------------------
    @property
    def observations(self) -> Observations:
        return Observations.from_dict(self.settings.get("pad_observations"))

    def set_observations(self, observations: Observations) -> None:
        self.settings.set("pad_observations", observations.to_dict())

    def investigation_evidence(self) -> Evidence:
        """What this program itself has established about the mouse pad so far."""
        evidence = Evidence()
        found = self.found
        if found is not None:
            evidence.search = found.verdict
            evidence.looked_at = found.looked_at
            evidence.possible = [f"{d.name} [{d.id_text}]" for d in found.usable + found.possible][:6]
        replug = self.settings.get("replug_result")
        if isinstance(replug, dict) and replug.get("verdict") in ("power-only", "found"):
            devices = [str(d) for d in replug.get("devices") or []]
            evidence.replug = replug["verdict"]
            evidence.replug_when = str(replug.get("when") or "")
            evidence.replug_devices = [d.rsplit(" ", 1)[0] for d in devices]
            evidence.replug_controllable = any(d.endswith((" supported", " candidate")) for d in devices)
        status, pad = self.status, self.mousepad
        if pad and status.connected:
            if status.protocol in ("mprgb-serial", "wled"):
                evidence.board = (status.label or pad.get("name", "")) + "."
            elif status.protocol == "hid-lamparray":
                device = next((d for d in (self.snapshot.devices if self.snapshot else [])
                               if d.match_id == pad.get("match_id")), None)
                # A keyboard or mouse with lights of its own is not the mouse pad answering.
                if device is not None and not device.protected:
                    evidence.pad_device = status.label or device.name
        return evidence

    def hardware_report(self) -> hardware_investigation.Report:
        return hardware_investigation.build_report(self.observations, self.investigation_evidence())

    # -- physical verification ---------------------------------------------------------
    def record_physical(self, feature: str, verified: bool, detail: str = "") -> None:
        pad = self.mousepad
        if pad:
            self.db.set_physical(pad["match_id"], feature, verified, detail)
            self.engineChanged.emit(self.status)

    def verification_rows(self) -> list[tuple[str, str, str, str]]:
        pad = self.mousepad
        return self.db.summary(pad["match_id"]) if pad else []

    # -- settings shortcuts ----------------------------------------------------------------
    def set_autostart(self, enabled: bool) -> None:
        app_settings.set_autostart(enabled)
