"""HID report descriptor parser.

Parses the item stream defined in the USB HID 1.11 specification (section 6.2.2)
into reports and fields, so that report buffers can be built and decoded *by
usage* instead of by hard-coded byte positions.  Nothing in this module talks to
hardware; it only interprets bytes that were read from a device.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Item types (bType)
_MAIN, _GLOBAL, _LOCAL = 0, 1, 2

# Main item tags
_INPUT, _OUTPUT, _COLLECTION, _FEATURE, _END_COLLECTION = 0x8, 0x9, 0xA, 0xB, 0xC

REPORT_TYPE_NAMES = {_INPUT: "input", _OUTPUT: "output", _FEATURE: "feature"}

COLLECTION_KINDS = {
    0x00: "Physical", 0x01: "Application", 0x02: "Logical", 0x03: "Report",
    0x04: "Named Array", 0x05: "Usage Switch", 0x06: "Usage Modifier",
}

USAGE_PAGE_NAMES = {
    0x01: "Generic Desktop", 0x02: "Simulation", 0x03: "VR", 0x04: "Sport",
    0x05: "Game", 0x06: "Generic Device", 0x07: "Keyboard/Keypad", 0x08: "LED",
    0x09: "Button", 0x0A: "Ordinal", 0x0B: "Telephony", 0x0C: "Consumer",
    0x0D: "Digitizer", 0x0E: "Haptics", 0x0F: "Physical Input Device",
    0x10: "Unicode", 0x12: "Eye and Head Trackers", 0x14: "Auxiliary Display",
    0x20: "Sensors", 0x40: "Medical Instrument", 0x41: "Braille Display",
    0x59: "Lighting and Illumination", 0x80: "Monitor", 0x84: "Power",
    0x85: "Battery System", 0x8C: "Barcode Scanner", 0x8D: "Scale",
    0x90: "Camera Control", 0x91: "Arcade", 0xF1D0: "FIDO Alliance",
}

GENERIC_DESKTOP_USAGES = {
    0x01: "Pointer", 0x02: "Mouse", 0x04: "Joystick", 0x05: "Gamepad",
    0x06: "Keyboard", 0x07: "Keypad", 0x08: "Multi-axis Controller",
    0x80: "System Control",
}


def usage_page_name(page: int) -> str:
    if 0xFF00 <= page <= 0xFFFF:
        return f"Vendor-defined (0x{page:04X})"
    return USAGE_PAGE_NAMES.get(page, f"Page 0x{page:04X}")


def describe_usage(extended_usage: int) -> str:
    page, usage = extended_usage >> 16, extended_usage & 0xFFFF
    name = usage_page_name(page)
    if page == 0x01 and usage in GENERIC_DESKTOP_USAGES:
        return f"{name} / {GENERIC_DESKTOP_USAGES[usage]}"
    if page == 0x0C and usage == 0x01:
        return f"{name} / Consumer Control"
    if page == 0x59 and usage == 0x01:
        return f"{name} / LampArray"
    return f"{name} / usage 0x{usage:04X}"


def is_vendor_page(page: int) -> bool:
    return 0xFF00 <= page <= 0xFFFF


class DescriptorError(ValueError):
    """The bytes are not a well-formed HID report descriptor."""


@dataclass(frozen=True)
class Field:
    """One main item (Input/Output/Feature) of a report."""

    report_type: str            # "input" | "output" | "feature"
    report_id: int              # 0 when the device does not use report IDs
    bit_offset: int             # of the first element, inside the payload (after the ID byte)
    bit_size: int               # size of one element
    count: int                  # number of elements
    usages: tuple[int, ...]     # extended usages; one per element for variable fields
    logical_min: int
    logical_max: int
    flags: int
    collections: tuple[int, ...]  # extended usages of enclosing collections, outermost first

    @property
    def is_constant(self) -> bool:
        return bool(self.flags & 0x01)

    @property
    def is_variable(self) -> bool:
        return bool(self.flags & 0x02)

    @property
    def bit_length(self) -> int:
        return self.bit_size * self.count


@dataclass(frozen=True)
class Element:
    """A single value slot inside a report."""

    usage: int
    bit_offset: int
    bit_size: int
    logical_min: int
    logical_max: int


@dataclass
class Report:
    report_type: str
    report_id: int
    fields: list[Field] = field(default_factory=list)
    bit_length: int = 0

    @property
    def byte_length(self) -> int:
        """Payload size in bytes, not counting the report ID byte."""
        return (self.bit_length + 7) // 8

    def elements(self, usage: int) -> list[Element]:
        """All value slots carrying `usage`, in report order."""
        out: list[Element] = []
        for f in self.fields:
            if not f.is_variable:
                continue
            for i, u in enumerate(f.usages):
                if u == usage:
                    out.append(Element(u, f.bit_offset + i * f.bit_size, f.bit_size,
                                       f.logical_min, f.logical_max))
        return out

    def collection_usages(self) -> set[int]:
        s: set[int] = set()
        for f in self.fields:
            s.update(f.collections)
        return s

    def field_usages(self) -> list[int]:
        seen: list[int] = []
        for f in self.fields:
            for u in f.usages:
                if u not in seen:
                    seen.append(u)
        return seen


@dataclass
class ReportDescriptor:
    raw: bytes
    reports: dict[tuple[str, int], Report]
    application_collections: list[int]
    uses_report_ids: bool

    def reports_of_type(self, report_type: str) -> list[Report]:
        return [r for (t, _), r in sorted(self.reports.items()) if t == report_type]

    def max_report_bytes(self, report_type: str) -> int:
        """Largest buffer (ID byte + payload) for this report type, 0 if none."""
        sizes = [1 + r.byte_length for r in self.reports_of_type(report_type)]
        return max(sizes) if sizes else 0

    def report_for_collection(self, collection_usage: int,
                              types: tuple[str, ...] = ("feature", "output")) -> Report | None:
        """The report whose fields live inside a collection with this usage."""
        for t in types:
            for r in self.reports_of_type(t):
                if collection_usage in r.collection_usages():
                    return r
        return None

    def has_application(self, extended_usage: int) -> bool:
        return extended_usage in self.application_collections


def _signed(value: int, size: int) -> int:
    if size == 0:
        return 0
    sign_bit = 1 << (size * 8 - 1)
    return value - (sign_bit << 1) if value & sign_bit else value


def parse(raw: bytes) -> ReportDescriptor:
    """Parse a report descriptor.  Raises DescriptorError on malformed data."""
    raw = bytes(raw)
    pos = 0
    n = len(raw)

    # Global state
    g = {"page": 0, "lmin": 0, "lmax": 0, "lmax_raw": 0, "lmax_size": 0,
         "size": 0, "count": 0, "id": 0}
    g_stack: list[dict] = []
    # Local state: list of (usage_value, data_size) and optional range
    usages: list[tuple[int, int]] = []
    usage_min: tuple[int, int] | None = None

    collections: list[int] = []
    app_collections: list[int] = []
    reports: dict[tuple[str, int], Report] = {}
    uses_ids = False

    def extend(value: int, size: int) -> int:
        # 4-byte usages carry their own page; shorter ones use the page in
        # effect when the main item is reached.
        return value if size == 4 else (g["page"] << 16) | (value & 0xFFFF)

    while pos < n:
        prefix = raw[pos]
        pos += 1
        if prefix == 0xFE:  # long item: bDataSize, bLongItemTag, data
            if pos + 2 > n:
                raise DescriptorError("truncated long item")
            pos += 2 + raw[pos]
            continue
        size = (0, 1, 2, 4)[prefix & 0x03]
        item_type = (prefix >> 2) & 0x03
        tag = prefix >> 4
        if pos + size > n:
            raise DescriptorError("item data runs past the end of the descriptor")
        data = int.from_bytes(raw[pos:pos + size], "little")
        pos += size

        if item_type == _GLOBAL:
            if tag == 0x0:
                g["page"] = data
            elif tag == 0x1:
                g["lmin"] = _signed(data, size)
            elif tag == 0x2:
                g["lmax"] = _signed(data, size)
                g["lmax_raw"], g["lmax_size"] = data, size
            elif tag == 0x7:
                g["size"] = data
            elif tag == 0x8:
                g["id"] = data
                uses_ids = True
            elif tag == 0x9:
                g["count"] = data
            elif tag == 0xA:
                g_stack.append(dict(g))
            elif tag == 0xB:
                if not g_stack:
                    raise DescriptorError("Pop without a matching Push")
                g = g_stack.pop()
            # physical min/max, unit, unit exponent are not needed here
        elif item_type == _LOCAL:
            if tag == 0x0:
                usages.append((data, size))
            elif tag == 0x1:
                usage_min = (data, size)
            elif tag == 0x2:
                if usage_min is not None:
                    lo, hi = extend(*usage_min), extend(data, size)
                    if hi < lo or hi - lo > 0xFFFF:
                        raise DescriptorError("invalid usage range")
                    usages.extend((u, 4) for u in range(lo, hi + 1))
                    usage_min = None
        elif item_type == _MAIN:
            resolved = [extend(v, s) for v, s in usages]
            if tag == _COLLECTION:
                u = resolved[0] if resolved else 0
                if not collections and data == 0x01:
                    app_collections.append(u)
                collections.append(u)
            elif tag == _END_COLLECTION:
                if not collections:
                    raise DescriptorError("End Collection without a Collection")
                collections.pop()
            elif tag in REPORT_TYPE_NAMES:
                rtype = REPORT_TYPE_NAMES[tag]
                count, bit_size = g["count"], g["size"]
                if count > 0xFFFF or bit_size > 32 * 8:
                    raise DescriptorError("implausible report size or count")
                key = (rtype, g["id"])
                rep = reports.setdefault(key, Report(rtype, g["id"]))
                lmin, lmax = g["lmin"], g["lmax"]
                if lmin >= 0 and lmax < 0:
                    lmax = g["lmax_raw"]  # maximum was written unsigned
                is_variable = bool(data & 0x02)
                if is_variable and resolved:
                    # Fewer usages than elements: the last usage repeats.
                    per_element = resolved[:count]
                    per_element += [resolved[-1]] * (count - len(per_element))
                else:
                    per_element = resolved
                rep.fields.append(Field(rtype, g["id"], rep.bit_length, bit_size, count,
                                        tuple(per_element), lmin, lmax, data,
                                        tuple(collections)))
                rep.bit_length += bit_size * count
            usages = []
            usage_min = None
        # reserved item types are ignored

    if collections:
        raise DescriptorError("unterminated collection")
    return ReportDescriptor(raw, reports, app_collections, uses_ids)


# ---------------------------------------------------------------------------
# Bit-level access to report payloads
# ---------------------------------------------------------------------------

def read_bits(payload: bytes, bit_offset: int, bit_size: int) -> int:
    value = int.from_bytes(payload, "little")
    return (value >> bit_offset) & ((1 << bit_size) - 1)


def write_bits(payload: bytearray, bit_offset: int, bit_size: int, value: int) -> None:
    mask = ((1 << bit_size) - 1) << bit_offset
    whole = int.from_bytes(payload, "little")
    whole = (whole & ~mask) | ((value << bit_offset) & mask)
    payload[:] = whole.to_bytes(len(payload), "little")


class ReportBuffer:
    """A report as sent on the wire: byte 0 is the report ID, then the payload."""

    def __init__(self, report: Report, data: bytes | None = None):
        self.report = report
        size = 1 + report.byte_length
        if data is None:
            self.data = bytearray(size)
            self.data[0] = report.report_id
        else:
            buf = bytearray(data[:size])
            buf.extend(b"\x00" * (size - len(buf)))
            self.data = buf

    def _element(self, usage: int, occurrence: int) -> Element:
        els = self.report.elements(usage)
        if occurrence >= len(els):
            raise KeyError(f"usage 0x{usage:08X} #{occurrence} is not in report "
                           f"{self.report.report_type} {self.report.report_id}")
        return els[occurrence]

    def has(self, usage: int) -> bool:
        return bool(self.report.elements(usage))

    def set(self, usage: int, value: int, occurrence: int = 0) -> None:
        el = self._element(usage, occurrence)
        value = max(el.logical_min, min(el.logical_max, int(value)))
        payload = bytearray(self.data[1:])
        write_bits(payload, el.bit_offset, el.bit_size, value & ((1 << el.bit_size) - 1))
        self.data[1:] = payload

    def get(self, usage: int, occurrence: int = 0) -> int:
        el = self._element(usage, occurrence)
        value = read_bits(bytes(self.data[1:]), el.bit_offset, el.bit_size)
        if el.logical_min < 0 and value & (1 << (el.bit_size - 1)):
            value -= 1 << el.bit_size
        return value

    def __bytes__(self) -> bytes:
        return bytes(self.data)


def summarize(desc: ReportDescriptor) -> list[str]:
    """Human-readable outline of a descriptor, for diagnostics."""
    lines: list[str] = []
    for u in desc.application_collections:
        lines.append(f"Application collection: {describe_usage(u)}")
    for (rtype, rid), rep in sorted(desc.reports.items()):
        data_fields = [f for f in rep.fields if not f.is_constant]
        pages = sorted({u >> 16 for f in rep.fields for u in f.usages})
        page_text = ", ".join(usage_page_name(p) for p in pages) or "no usages"
        lines.append(f"  {rtype} report id {rid}: {rep.byte_length} byte(s), "
                     f"{len(data_fields)} data field(s) of {len(rep.fields)}, {page_text}")
    return lines
