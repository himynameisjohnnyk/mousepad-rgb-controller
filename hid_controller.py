"""HID lighting control.

Implements the one USB lighting protocol that is published as an open standard:
HID LampArray, defined in the "Lighting and Illumination" usage page (0x59) of
the USB-IF HID Usage Tables 1.4.  Any device that exposes this page describes
its own report layout in its report descriptor, so every byte sent here is
placed according to what the device itself declares.  No command in this module
is guessed.

Proprietary (vendor-defined) HID lighting protocols are deliberately NOT
implemented: they differ per product and must be verified per device before
anything is sent.  See device_database.py.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, Sequence

import hid_descriptor as hd

PAGE = 0x59


def _u(usage: int) -> int:
    return (PAGE << 16) | usage


LAMP_ARRAY = _u(0x01)
# LampArrayAttributesReport
ATTRIBUTES_REPORT = _u(0x02)
LAMP_COUNT = _u(0x03)
BOUNDING_WIDTH = _u(0x04)
BOUNDING_HEIGHT = _u(0x05)
BOUNDING_DEPTH = _u(0x06)
LAMP_ARRAY_KIND = _u(0x07)
MIN_UPDATE_INTERVAL = _u(0x08)
# LampAttributesRequestReport / LampAttributesResponseReport
ATTRIBUTES_REQUEST = _u(0x20)
LAMP_ID = _u(0x21)
ATTRIBUTES_RESPONSE = _u(0x22)
POSITION_X = _u(0x23)
POSITION_Y = _u(0x24)
POSITION_Z = _u(0x25)
LAMP_PURPOSES = _u(0x26)
UPDATE_LATENCY = _u(0x27)
RED_LEVELS = _u(0x28)
GREEN_LEVELS = _u(0x29)
BLUE_LEVELS = _u(0x2A)
INTENSITY_LEVELS = _u(0x2B)
IS_PROGRAMMABLE = _u(0x2C)
INPUT_BINDING = _u(0x2D)
# LampMultiUpdateReport / LampRangeUpdateReport
MULTI_UPDATE = _u(0x50)
RED_CHANNEL = _u(0x51)
GREEN_CHANNEL = _u(0x52)
BLUE_CHANNEL = _u(0x53)
INTENSITY_CHANNEL = _u(0x54)
UPDATE_FLAGS = _u(0x55)
RANGE_UPDATE = _u(0x60)
LAMP_ID_START = _u(0x61)
LAMP_ID_END = _u(0x62)
# LampArrayControlReport
CONTROL_REPORT = _u(0x70)
AUTONOMOUS_MODE = _u(0x71)

UPDATE_COMPLETE = 0x01

KIND_NAMES = {
    0: "Undefined", 1: "Keyboard", 2: "Mouse", 3: "Game controller",
    4: "Peripheral (includes mouse pads)", 5: "Scene", 6: "Notification",
    7: "Chassis", 8: "Wearable", 9: "Furniture", 10: "Art",
    11: "Headset", 12: "Microphone", 13: "Speaker",
}

# A device reporting more lamps than this is treated as faulty rather than queried.
MAX_LAMPS = 2048

RGB = tuple[int, int, int]


class HidIO(Protocol):
    """What the driver needs from a transport.  Buffers start with the report ID."""

    def get_feature_report(self, report_id: int, length: int) -> bytes: ...
    def send_feature_report(self, data: bytes) -> None: ...
    def write(self, data: bytes) -> None: ...


class LampArrayError(RuntimeError):
    pass


@dataclass
class Lamp:
    lamp_id: int
    x_um: int = 0
    y_um: int = 0
    z_um: int = 0
    purposes: int = 0
    latency_us: int = 0
    red_levels: int = 255
    green_levels: int = 255
    blue_levels: int = 255
    intensity_levels: int = 1
    programmable: bool = True
    input_binding: int = 0


@dataclass
class LampArrayInfo:
    lamp_count: int
    width_um: int = 0
    height_um: int = 0
    depth_um: int = 0
    kind: int = 0
    min_update_interval_us: int = 0
    lamps: list[Lamp] = field(default_factory=list)

    @property
    def kind_name(self) -> str:
        return KIND_NAMES.get(self.kind, f"Kind {self.kind}")

    @property
    def programmable_count(self) -> int:
        return sum(1 for lamp in self.lamps if lamp.programmable)


def check_descriptor(desc: hd.ReportDescriptor) -> tuple[bool, list[str]]:
    """Does this descriptor describe a usable LampArray?  Returns (ok, reasons)."""
    reasons: list[str] = []
    if not desc.has_application(LAMP_ARRAY):
        return False, ["No LampArray application collection (usage page 0x59, usage 0x01)."]
    needed = {
        "LampArrayAttributesReport": (ATTRIBUTES_REPORT, [LAMP_COUNT]),
        "LampArrayControlReport": (CONTROL_REPORT, [AUTONOMOUS_MODE]),
    }
    ok = True
    for name, (collection, usages) in needed.items():
        rep = desc.report_for_collection(collection)
        if rep is None:
            reasons.append(f"Missing {name}.")
            ok = False
            continue
        for u in usages:
            if not rep.elements(u):
                reasons.append(f"{name} has no field for usage 0x{u & 0xFFFF:02X}.")
                ok = False
    rng = desc.report_for_collection(RANGE_UPDATE)
    multi = desc.report_for_collection(MULTI_UPDATE)
    if rng is None and multi is None:
        reasons.append("Neither LampRangeUpdateReport nor LampMultiUpdateReport is present.")
        ok = False
    for name, rep in (("LampRangeUpdateReport", rng), ("LampMultiUpdateReport", multi)):
        if rep is None:
            continue
        for u, label in ((RED_CHANNEL, "red"), (GREEN_CHANNEL, "green"), (BLUE_CHANNEL, "blue")):
            if not rep.elements(u):
                reasons.append(f"{name} has no {label} channel.")
                ok = False
    if ok:
        reasons.append("Device declares the standard HID LampArray reports.")
    return ok, reasons


def _scale(value: int, levels: int, logical_max: int) -> int:
    """Map an 8-bit channel value onto the lamp's declared number of levels."""
    if levels <= 0:
        return 0
    return max(0, min(logical_max, round(max(0, min(255, value)) * levels / 255)))


class LampArrayDevice:
    """Driver for one HID LampArray top-level collection."""

    def __init__(self, io: HidIO, descriptor: hd.ReportDescriptor):
        ok, reasons = check_descriptor(descriptor)
        if not ok:
            raise LampArrayError("Not a usable LampArray: " + " ".join(reasons))
        self.io = io
        self.desc = descriptor
        self._attributes = descriptor.report_for_collection(ATTRIBUTES_REPORT, ("feature",))
        self._request = descriptor.report_for_collection(ATTRIBUTES_REQUEST)
        self._response = descriptor.report_for_collection(ATTRIBUTES_RESPONSE, ("feature",))
        self._multi = descriptor.report_for_collection(MULTI_UPDATE)
        self._range = descriptor.report_for_collection(RANGE_UPDATE)
        self._control = descriptor.report_for_collection(CONTROL_REPORT)
        if self._attributes is None:
            raise LampArrayError("LampArrayAttributesReport is not a feature report.")
        self._feature_len = descriptor.max_report_bytes("feature")
        self.info: LampArrayInfo | None = None
        self.reports_sent = 0

    # -- transport helpers -------------------------------------------------
    def _get(self, report: hd.Report) -> hd.ReportBuffer:
        data = bytes(self.io.get_feature_report(report.report_id, self._feature_len))
        if not data:
            raise LampArrayError(f"Device returned no data for feature report {report.report_id}.")
        if self.desc.uses_report_ids and data[0] != report.report_id:
            raise LampArrayError(
                f"Asked for feature report {report.report_id}, device answered with {data[0]}.")
        return hd.ReportBuffer(report, data)

    def _send(self, buf: hd.ReportBuffer) -> None:
        if buf.report.report_type == "feature":
            self.io.send_feature_report(bytes(buf))
        else:
            self.io.write(bytes(buf))
        self.reports_sent += 1

    # -- reading what the device is ----------------------------------------
    def read_info(self) -> LampArrayInfo:
        """Read-only: array attributes and, when offered, per-lamp attributes."""
        buf = self._get(self._attributes)

        def opt(usage: int) -> int:
            return buf.get(usage) if buf.has(usage) else 0

        info = LampArrayInfo(
            lamp_count=buf.get(LAMP_COUNT),
            width_um=opt(BOUNDING_WIDTH), height_um=opt(BOUNDING_HEIGHT),
            depth_um=opt(BOUNDING_DEPTH), kind=opt(LAMP_ARRAY_KIND),
            min_update_interval_us=opt(MIN_UPDATE_INTERVAL),
        )
        if not 0 < info.lamp_count <= MAX_LAMPS:
            raise LampArrayError(f"Device reports an implausible lamp count ({info.lamp_count}).")

        if self._request is not None and self._response is not None:
            # Selecting lamp 0 is the documented way to start reading attributes;
            # each read of the response report then advances to the next lamp.
            req = hd.ReportBuffer(self._request)
            req.set(LAMP_ID, 0)
            self._send(req)
            for index in range(info.lamp_count):
                r = self._get(self._response)

                def val(usage: int, default: int) -> int:
                    return r.get(usage) if r.has(usage) else default

                info.lamps.append(Lamp(
                    lamp_id=val(LAMP_ID, index),
                    x_um=val(POSITION_X, 0), y_um=val(POSITION_Y, 0), z_um=val(POSITION_Z, 0),
                    purposes=val(LAMP_PURPOSES, 0), latency_us=val(UPDATE_LATENCY, 0),
                    red_levels=val(RED_LEVELS, 255), green_levels=val(GREEN_LEVELS, 255),
                    blue_levels=val(BLUE_LEVELS, 255), intensity_levels=val(INTENSITY_LEVELS, 1),
                    programmable=bool(val(IS_PROGRAMMABLE, 1)),
                    input_binding=val(INPUT_BINDING, 0),
                ))
            info.lamps.sort(key=lambda lamp: lamp.lamp_id)
        else:
            info.lamps = [Lamp(lamp_id=i) for i in range(info.lamp_count)]
        self.info = info
        return info

    # -- control -----------------------------------------------------------
    def set_autonomous(self, autonomous: bool) -> None:
        """False = the host (this app) drives the lamps; True = hand them back."""
        buf = hd.ReportBuffer(self._control)
        buf.set(AUTONOMOUS_MODE, 1 if autonomous else 0)
        self._send(buf)

    def _channels(self, lamp: Lamp, color: RGB, report: hd.Report) -> tuple[int, int, int, int]:
        def lmax(usage: int) -> int:
            els = report.elements(usage)
            return els[0].logical_max if els else 0

        r, g, b = color
        if lamp.red_levels == 0 and lamp.green_levels == 0 and lamp.blue_levels == 0:
            # Single-colour lamp: brightness is carried by the intensity channel.
            return 0, 0, 0, _scale(max(r, g, b), lamp.intensity_levels, lmax(INTENSITY_CHANNEL))
        return (_scale(r, lamp.red_levels, lmax(RED_CHANNEL)),
                _scale(g, lamp.green_levels, lmax(GREEN_CHANNEL)),
                _scale(b, lamp.blue_levels, lmax(BLUE_CHANNEL)),
                _scale(255, lamp.intensity_levels, lmax(INTENSITY_CHANNEL)))

    def _require_info(self) -> LampArrayInfo:
        if self.info is None:
            self.read_info()
        assert self.info is not None
        return self.info

    def _send_range(self, start: int, end: int, lamp: Lamp, color: RGB, complete: bool) -> None:
        buf = hd.ReportBuffer(self._range)
        r, g, b, i = self._channels(lamp, color, self._range)
        if buf.has(UPDATE_FLAGS):
            buf.set(UPDATE_FLAGS, UPDATE_COMPLETE if complete else 0)
        buf.set(LAMP_ID_START, start)
        buf.set(LAMP_ID_END, end)
        buf.set(RED_CHANNEL, r)
        buf.set(GREEN_CHANNEL, g)
        buf.set(BLUE_CHANNEL, b)
        if buf.has(INTENSITY_CHANNEL):
            buf.set(INTENSITY_CHANNEL, i)
        self._send(buf)

    def set_all(self, color: RGB) -> None:
        info = self._require_info()
        if self._range is not None and len({(l.red_levels, l.green_levels, l.blue_levels,
                                              l.intensity_levels) for l in info.lamps}) == 1:
            self._send_range(0, info.lamp_count - 1, info.lamps[0], color, True)
        else:
            self.set_lamps([color] * info.lamp_count)

    def set_lamps(self, colors: Sequence[RGB]) -> None:
        """One colour per lamp, indexed by lamp ID."""
        info = self._require_info()
        if len(colors) != info.lamp_count:
            raise ValueError(f"expected {info.lamp_count} colours, got {len(colors)}")
        if self._range is not None and len(set(colors)) == 1:
            self.set_all(colors[0])
            return
        lamps = [lamp for lamp in info.lamps if lamp.programmable]
        if not lamps:
            raise LampArrayError("The device reports that none of its lamps are programmable.")
        if self._multi is None:
            for n, lamp in enumerate(lamps):
                self._send_range(lamp.lamp_id, lamp.lamp_id, lamp, colors[lamp.lamp_id],
                                 n == len(lamps) - 1)
            return
        slots = len(self._multi.elements(LAMP_ID))
        if slots == 0 or len(self._multi.elements(RED_CHANNEL)) < slots:
            raise LampArrayError("LampMultiUpdateReport layout is not usable.")
        for start in range(0, len(lamps), slots):
            batch = lamps[start:start + slots]
            buf = hd.ReportBuffer(self._multi)
            if buf.has(LAMP_COUNT):
                buf.set(LAMP_COUNT, len(batch))
            if buf.has(UPDATE_FLAGS):
                last = start + slots >= len(lamps)
                buf.set(UPDATE_FLAGS, UPDATE_COMPLETE if last else 0)
            has_intensity = len(self._multi.elements(INTENSITY_CHANNEL)) >= slots
            for slot, lamp in enumerate(batch):
                r, g, b, i = self._channels(lamp, colors[lamp.lamp_id], self._multi)
                buf.set(LAMP_ID, lamp.lamp_id, slot)
                buf.set(RED_CHANNEL, r, slot)
                buf.set(GREEN_CHANNEL, g, slot)
                buf.set(BLUE_CHANNEL, b, slot)
                if has_intensity:
                    buf.set(INTENSITY_CHANNEL, i, slot)
            self._send(buf)
