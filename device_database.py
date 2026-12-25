"""Device compatibility database.

Two parts:

* The bundled database (data/devices.json): the lighting protocols this app can
  speak and where each one comes from, plus products whose lighting has been
  confirmed on real hardware.  It contains no guessed commands.
* The local record (devices_local.json in the user's data folder): what was
  found and what the user physically confirmed on THIS computer.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

from settings import data_dir, read_json, resource_path, write_json_atomic

log = logging.getLogger("mprgb.database")

# Features tracked per device.  "software" is what the program could observe;
# "physical" is only ever set from what the person looking at the LEDs reports.
FEATURES: list[tuple[str, str, bool]] = [
    # key, label, can it be confirmed by looking at the lights?
    ("detection", "Device detection", False),
    ("identification", "Device identification", False),
    ("interface", "Interface selection", False),
    ("communication", "Two-way communication", False),
    ("command", "Lighting command transmission", False),
    ("color", "Colour changes", True),
    ("brightness", "Brightness changes", True),
    ("effects", "Lighting effects", True),
    ("reconnect", "Disconnect and reconnect", True),
    ("shutdown", "Application shutdown", True),
    ("restart", "Application restart (restore)", True),
]
FEATURE_LABELS = {key: label for key, label, _ in FEATURES}
PHYSICAL_FEATURES = {key for key, _, physical in FEATURES if physical}

SOFTWARE_STATES = ("not-run", "pass", "fail")
PHYSICAL_STATES = ("unverified", "verified", "failed")


@dataclass(frozen=True)
class ProtocolInfo:
    key: str
    name: str
    summary: str
    buses: tuple[str, ...]
    basis: str
    zones: str


class DeviceDatabase:
    def __init__(self, bundled: Path | None = None, local: Path | None = None):
        self.bundled_path = bundled or resource_path("data/devices.json")
        self.local_path = local or (data_dir() / "devices_local.json")
        raw = read_json(self.bundled_path, {})
        self._raw = raw if isinstance(raw, dict) else {}
        self.protocols: dict[str, ProtocolInfo] = {}
        for key, p in self._raw.get("protocols", {}).items():
            self.protocols[key] = ProtocolInfo(key, p.get("name", key), p.get("summary", ""),
                                               tuple(p.get("buses", [])), p.get("basis", ""),
                                               p.get("zones", ""))
        self._vendors = {k.upper(): v for k, v in self._raw.get("usb_vendors", {}).items()}
        self._board_vendors = {int(k, 16): v for k, v in
                               self._raw.get("controller_board_vendors", {}).items()}
        self._devices = [d for d in self._raw.get("devices", []) if isinstance(d, dict)]
        local_raw = read_json(self.local_path, {})
        self._local: dict = local_raw if isinstance(local_raw, dict) else {}
        self._local.setdefault("records", {})

    # -- bundled knowledge ---------------------------------------------------
    def vendor_name(self, vid: int | None) -> str:
        return "" if vid is None else self._vendors.get(f"{vid:04X}", "")

    def is_controller_board_vendor(self, vid: int | None) -> bool:
        return vid in self._board_vendors

    def controller_board_vendor_ids(self) -> set[int]:
        return set(self._board_vendors)

    def protocol(self, key: str) -> ProtocolInfo | None:
        return self.protocols.get(key)

    def verified_product(self, vid: int | None, pid: int | None) -> dict | None:
        """A product whose lighting protocol was confirmed on real hardware, if listed."""
        if vid is None or pid is None:
            return None
        for d in self._devices:
            try:
                if int(d["vid"], 16) == vid and int(d["pid"], 16) == pid:
                    return d
            except (KeyError, ValueError, TypeError):
                continue
        return None

    # -- what happened on this computer ---------------------------------------
    def record(self, device_key: str) -> dict:
        rec = self._local["records"].setdefault(device_key, {})
        rec.setdefault("features", {})
        return rec

    def describe_device(self, device_key: str, name: str, protocol: str | None) -> None:
        rec = self.record(device_key)
        rec["name"] = name
        rec["protocol"] = protocol
        rec.setdefault("first_seen", time.strftime("%Y-%m-%d %H:%M"))
        self.save()

    def feature(self, device_key: str, feature: str) -> dict:
        rec = self.record(device_key)
        return rec["features"].setdefault(
            feature, {"software": "not-run", "physical": "unverified", "detail": "", "when": ""})

    def set_software(self, device_key: str, feature: str, passed: bool, detail: str = "") -> None:
        f = self.feature(device_key, feature)
        f["software"] = "pass" if passed else "fail"
        f["detail"] = detail
        f["when"] = time.strftime("%Y-%m-%d %H:%M")
        if not passed and f["physical"] == "verified":
            f["physical"] = "unverified"     # a failure invalidates an older confirmation
        self.save()

    def set_physical(self, device_key: str, feature: str, verified: bool, detail: str = "") -> None:
        if feature not in PHYSICAL_FEATURES:
            raise ValueError(f"{feature} cannot be confirmed by looking at the lights")
        f = self.feature(device_key, feature)
        f["physical"] = "verified" if verified else "failed"
        f["physical_detail"] = detail
        f["physical_when"] = time.strftime("%Y-%m-%d %H:%M")
        self.save()

    def physically_verified(self, device_key: str, feature: str = "color") -> bool:
        return self.feature(device_key, feature).get("physical") == "verified"

    def summary(self, device_key: str) -> list[tuple[str, str, str, str]]:
        """(label, software state, physical state, detail) for every feature."""
        rows = []
        for key, label, physical in FEATURES:
            f = self.feature(device_key, key)
            rows.append((label, f.get("software", "not-run"),
                         f.get("physical", "unverified") if physical else "n/a",
                         f.get("detail", "")))
        return rows

    def save(self) -> None:
        try:
            write_json_atomic(self.local_path, self._local)
        except OSError as exc:
            log.error("Could not save the local device record: %s", exc)
