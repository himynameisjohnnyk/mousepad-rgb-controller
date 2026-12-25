"""Diagnostics: read-first investigation, reports, and physical verification.

Two rules shape this module:

1. Investigation reads before it writes.  For a device the user picked, it reads
   descriptors and, where a *published* protocol defines an identification step,
   performs exactly that step.  It never tries commands to "see what happens".
2. A command the device accepted is not proof that the LEDs changed.  Only the
   person looking at the mouse pad can confirm that, so physical checks ask a
   question whose answer the program cannot know in advance.
"""
from __future__ import annotations

import platform
import random
import sys
import time
from dataclasses import dataclass, field

import hid_controller
import hid_descriptor as hd
import network_lighting
from device_database import DeviceDatabase
from external_controller import ExternalController
from settings import APP_NAME, VERSION, memory_log
from usb_communication import HidTransport, SerialTransport
from usb_detection import DetectedDevice, Snapshot

RGB = tuple[int, int, int]


def system_summary() -> list[str]:
    lines = [f"{APP_NAME} {VERSION}",
             f"System: {platform.system()} {platform.release()} ({platform.version()})",
             f"Python {platform.python_version()} ({'packaged app' if getattr(sys, 'frozen', False) else 'source'})"]
    for module, label in (("PySide6", "Qt bindings"), ("hid", "hidapi"), ("usb", "pyusb"),
                          ("serial", "pyserial")):
        try:
            mod = __import__(module)
            lines.append(f"{label}: {getattr(mod, '__version__', 'unknown version')}")
        except Exception as exc:
            lines.append(f"{label}: NOT AVAILABLE ({exc})")
    return lines


def describe_device(device: DetectedDevice) -> list[str]:
    """Everything the scan learned about one device, as plain text lines."""
    lines = [f"{device.name}",
             f"  Connection: {device.bus_label}" + ("  (built into the computer)" if device.built_in else ""),
             f"  Manufacturer: {device.manufacturer or 'not reported'}",
             f"  Vendor ID : Product ID: {device.id_text}"]
    if device.serial:
        lines.append(f"  Serial / address: {device.serial}")
    lines.append("  Communicates with the computer: yes (it appears in the device list)")
    lines.append(f"  Functions: {', '.join(device.kinds) or 'none recognised'}")
    lines.append(f"  Lighting control: {SUPPORT_LABELS.get(device.support, device.support)}")
    lines.append(f"    {device.support_reason}")
    if device.usb is not None:
        u = device.usb
        lines.append(f"  USB {u.usb_version} device, device class 0x{u.dev_class:02X}, "
                     f"asks for up to {u.max_power_ma} mA")
        if u.error:
            lines.append(f"    (descriptor read incomplete: {u.error})")
        for intf in u.interfaces:
            lines.append(f"    Interface {intf.number}: {intf.class_name} "
                         f"(class 0x{intf.cls:02X}, subclass 0x{intf.subclass:02X}, "
                         f"protocol 0x{intf.protocol:02X})")
            for ep in intf.endpoints:
                lines.append(f"      Endpoint 0x{ep.address:02X} {ep.direction} {ep.transfer}, "
                             f"{ep.max_packet} bytes, interval {ep.interval}")
    elif device.bus == "usb":
        lines.append("  USB descriptors: not readable for this device")
    for h in device.hid:
        where = f"interface {h.interface_number}" if h.interface_number >= 0 else "HID"
        lines.append(f"  HID collection ({where}): {h.usage_text} "
                     f"[page 0x{h.usage_page:04X}, usage 0x{h.usage:04X}]")
    for p in device.ports:
        lines.append(f"  Serial port: {p.device} ({p.description})")
    if device.network is not None:
        n = device.network
        lines.append(f"  Network address: {n.host}, WLED {n.version}, {n.led_count} LED(s)")
    for node in device.nodes:
        lines.append(f"  Windows node: {node.instance_id}")
        details = [x for x in (node.description, node.device_class and f"class {node.device_class}",
                               node.service and f"driver {node.service}", node.location) if x]
        if details:
            lines.append("    " + ", ".join(details))
    return lines


SUPPORT_LABELS = {
    "supported": "Supported",
    "candidate": "Possible add-on controller board (needs to identify itself)",
    "unknown-protocol": "Not supported: private protocol",
    "none": "Not possible: no lighting interface",
}


@dataclass
class Investigation:
    device_key: str
    name: str
    lines: list[str] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    conclusion: str = ""
    protocol: str | None = None
    controllable: bool = False
    when: str = ""

    def text(self) -> str:
        out = [f"Investigation of {self.name} ({self.when})", ""]
        out += self.lines + ["", "Findings:"] + [f"  - {f}" for f in self.findings]
        out += ["", f"Conclusion: {self.conclusion}"]
        return "\n".join(out)


def investigate(device: DetectedDevice, db: DeviceDatabase) -> Investigation:
    """Read-first look at one device chosen by the user.  Blocking; run it off the UI thread."""
    inv = Investigation(device.key, device.name, when=time.strftime("%Y-%m-%d %H:%M:%S"))
    inv.lines = describe_device(device)
    vendor_interfaces = 0

    for h in device.hid:
        title = f"HID collection {h.usage_text}"
        if h.usage_page == 0x01 and h.usage in (0x02, 0x06):
            inv.lines.append(f"{title}: left alone. Windows reserves keyboard and mouse input "
                             "for itself, and this is not a lighting interface.")
            continue
        transport = HidTransport(h.path)
        try:
            transport.open()
            raw = transport.report_descriptor()
        except OSError as exc:
            inv.lines.append(f"{title}: could not be opened for reading ({exc}).")
            transport.close()
            continue
        try:
            inv.lines.append(f"{title}: report descriptor, {len(raw)} bytes")
            inv.lines.append("  " + raw.hex())
            try:
                desc = hd.parse(raw)
            except hd.DescriptorError as exc:
                inv.lines.append(f"  could not be interpreted: {exc}")
                continue
            inv.lines += ["  " + line for line in hd.summarize(desc)]
            outputs = desc.reports_of_type("output")
            features = desc.reports_of_type("feature")
            if h.is_lamparray:
                ok, reasons = hid_controller.check_descriptor(desc)
                inv.findings += reasons
                if ok:
                    # Reading attributes is the identification step the standard defines.
                    info = hid_controller.LampArrayDevice(transport, desc).read_info()
                    inv.findings.append(
                        f"LampArray answered: {info.lamp_count} lamp(s), "
                        f"{info.programmable_count} programmable, kind “{info.kind_name}”.")
                    inv.protocol, inv.controllable = "hid-lamparray", True
            elif h.is_vendor_defined:
                vendor_interfaces += 1
                largest = max([1 + r.byte_length for r in outputs + features] or [0])
                inv.findings.append(
                    f"Vendor-defined collection (page 0x{h.usage_page:04X}) accepts "
                    f"{len(outputs)} output and {len(features)} feature report type(s), "
                    f"largest {largest} bytes. This is a possible lighting-control channel, "
                    "but its commands are not published.")
        except OSError as exc:
            inv.lines.append(f"  reading stopped: {exc}")
        finally:
            transport.close()

    for port in device.ports:
        if not db.is_controller_board_vendor(port.vid):
            inv.lines.append(f"Serial port {port.device}: left alone (not a known controller board).")
            continue
        transport = SerialTransport(port.device)
        try:
            transport.open()
            info = ExternalController(transport).handshake()
            inv.findings.append(
                f"{port.device} identified itself as the add-on controller (firmware "
                f"v{info.firmware}, {info.zones} zone(s) configured).")
            inv.protocol, inv.controllable = "mprgb-serial", True
        except OSError as exc:
            inv.findings.append(
                f"{port.device} is a microcontroller board but did not answer as the add-on "
                f"controller ({exc}). The controller firmware may not be installed on it.")
        finally:
            transport.close()

    if device.network is not None:
        info = network_lighting.probe(device.network.host)
        if info is not None:
            inv.findings.append(f"{info.host} answered as WLED {info.version} "
                                f"with {info.led_count} LED(s).")
            inv.protocol, inv.controllable = "wled", True
        else:
            inv.findings.append(f"{device.network.host} no longer answers as a WLED controller.")

    if device.usb is not None:
        vendor_usb = [i for i in device.usb.interfaces if i.cls == 0xFF]
        for intf in vendor_usb:
            eps = ", ".join(f"0x{e.address:02X} {e.direction} {e.transfer}" for e in intf.endpoints)
            inv.findings.append(
                f"USB interface {intf.number} is vendor-specific ({eps or 'no endpoints'}). "
                "Not touched: using it would require replacing its Windows driver.")

    if inv.controllable:
        name = db.protocol(inv.protocol).name if db.protocol(inv.protocol) else inv.protocol
        inv.conclusion = (f"Lighting can be controlled using {name}. Physical confirmation "
                          "(that the LEDs really change) is still a separate step.")
    elif vendor_interfaces or device.support == "unknown-protocol":
        inv.conclusion = ("The device has its own controller and a private control channel, but "
                          "its lighting commands are unknown. It stays unsupported until the "
                          "exact protocol for this product is confirmed; sending guessed "
                          "commands could misconfigure it.")
    else:
        if not inv.findings:
            inv.findings.append("No lighting-control interface of any kind was found.")
        inv.conclusion = ("This device communicates with the computer but has no interface "
                          "through which its lighting could be controlled.")
    return inv


POWER_ONLY_EXPLANATION = (
    "Nothing in the computer's device list changed when the mouse pad was unplugged and "
    "plugged back in. That means its USB cable carries electricity to the lights but no data: "
    "there is no controller inside that a computer can talk to, so no program can change its "
    "colours directly. The colours can only be changed with the button on the pad, or by "
    "wiring the pad's LEDs to an add-on controller board that this app does control."
)


def build_report(snapshot: Snapshot | None, engine_status, settings_values: dict,
                 db: DeviceDatabase, investigation: Investigation | None = None) -> str:
    out = ["=== Mouse Pad RGB Controller diagnostic report ===",
           time.strftime("Generated %Y-%m-%d %H:%M:%S"), ""]
    out += system_summary() + [""]
    replug = settings_values.get("replug_result")
    out.append("Unplug/replug test: " + (
        f"{replug.get('verdict')} on {replug.get('when')}" if isinstance(replug, dict)
        else "not run yet"))
    pad = settings_values.get("mousepad")
    out.append("Chosen mouse pad device: " + (
        f"{pad.get('name')} [{pad.get('match_id')}] via {pad.get('protocol')}"
        if isinstance(pad, dict) else "none"))
    if engine_status is not None:
        out.append(f"Lighting connection: {engine_status.state}"
                   + (f" ({engine_status.error})" if engine_status.error else "")
                   + (f", {engine_status.frames_sent} frame(s) sent" if engine_status.frames_sent else ""))
        if isinstance(pad, dict) and pad.get("key"):
            out += ["", "Verification for the chosen device:"]
            for label, software, physical, detail in db.summary(pad["key"]):
                out.append(f"  {label}: software {software}; physically {physical}"
                           + (f" - {detail}" if detail else ""))
    out.append("")
    if snapshot is None:
        out.append("No device scan has completed yet.")
    else:
        out.append(f"Devices found ({len(snapshot.devices)}), "
                   f"network scanned: {'yes' if snapshot.network_scanned else 'no'}")
        for note in snapshot.notes:
            out.append(f"  note: {note}")
        for device in snapshot.devices:
            out.append("")
            out += describe_device(device)
    if investigation is not None:
        out += ["", investigation.text()]
    out += ["", "Recent log:"] + ["  " + line for line in list(memory_log.lines)[-40:]]
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Physical verification
# ---------------------------------------------------------------------------

CHALLENGE_COLORS: list[tuple[str, RGB]] = [
    ("Red", (255, 0, 0)), ("Green", (0, 255, 0)), ("Blue", (0, 0, 255)),
    ("Yellow", (255, 190, 0)), ("Purple", (170, 0, 255)), ("White", (255, 255, 255)),
]
NO_CHANGE = "The lights did not change"


class ColorChallenge:
    """Shows colours picked at random and asks what the person actually sees.

    The colour is never displayed on screen, so the only way to answer every
    round correctly is for the LEDs to really show it.
    """

    def __init__(self, rounds: int = 3, rng: random.Random | None = None):
        rng = rng or random.Random()
        self.sequence = rng.sample(CHALLENGE_COLORS, rounds)
        self.answers: list[str] = []

    @property
    def finished(self) -> bool:
        return len(self.answers) >= len(self.sequence)

    @property
    def round_number(self) -> int:
        return min(len(self.answers) + 1, len(self.sequence))

    def current(self) -> tuple[str, RGB]:
        return self.sequence[min(len(self.answers), len(self.sequence) - 1)]

    def choices(self) -> list[str]:
        return [name for name, _ in CHALLENGE_COLORS] + [NO_CHANGE]

    def answer(self, choice: str) -> bool:
        expected = self.current()[0]
        self.answers.append(choice)
        return choice == expected

    @property
    def passed(self) -> bool:
        return self.finished and all(a == name for a, (name, _) in zip(self.answers, self.sequence))

    def summary(self) -> str:
        pairs = [f"sent {name}, saw {answer}" for answer, (name, _) in zip(self.answers, self.sequence)]
        return "; ".join(pairs)
