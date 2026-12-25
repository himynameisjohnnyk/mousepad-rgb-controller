"""Device detection: USB, Bluetooth and lighting controllers on the local network.

Everything in this module is read-only.  It combines four views of the machine:

* Windows Plug and Play (windows_pnp.py)  - every USB / HID / Bluetooth device node
* libusb (pyusb)                          - raw USB device, interface and endpoint descriptors
* hidapi                                  - HID interfaces and what each one is used for
* serial port list                        - USB serial ports (add-on controller boards)

and, on request, WLED controllers found on the network (network_lighting.py).

A device that only draws power from USB never appears in any of these, which is
exactly how the unplug/replug test at the bottom tells the two cases apart.
"""
from __future__ import annotations

import logging
import re
import sys
import threading
import time
from dataclasses import dataclass, field

from PySide6.QtCore import QThread, Signal

import hid_descriptor as hd
import network_lighting
import windows_pnp
from device_database import DeviceDatabase
from network_lighting import WledInfo
from windows_pnp import PnpNode

log = logging.getLogger("mprgb.detect")

LAMPARRAY_PAGE, LAMPARRAY_USAGE = 0x59, 0x01

USB_CLASS_NAMES = {
    0x00: "Defined per interface", 0x01: "Audio", 0x02: "Communications (serial)",
    0x03: "HID", 0x05: "Physical", 0x06: "Image", 0x07: "Printer", 0x08: "Mass storage",
    0x09: "Hub", 0x0A: "CDC data", 0x0B: "Smart card", 0x0D: "Content security",
    0x0E: "Video", 0x0F: "Personal healthcare", 0x10: "Audio/Video", 0x11: "Billboard",
    0xDC: "Diagnostic", 0xE0: "Wireless controller", 0xEF: "Miscellaneous",
    0xFE: "Application specific", 0xFF: "Vendor specific",
}
ENDPOINT_TYPES = {0: "control", 1: "isochronous", 2: "bulk", 3: "interrupt"}

_USB_ROOT = re.compile(r"^USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})\\([^\\]+)$")
_HID_USB = re.compile(r"^HID\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})")
_BT_PATTERNS = (
    re.compile(r"^BTHENUM\\DEV_([0-9A-F]{12})"),
    re.compile(r"^BTHLE\\DEV_([0-9A-F]{12})"),
    re.compile(r"^BTHLEDEVICE\\.*_([0-9A-F]{12})\\"),
    re.compile(r"^BTHENUM\\\{.*[&_]([0-9A-F]{12})_C[0-9A-F]{8}$"),
)

# Device kinds this app must never send lighting data to on the strength of a guess.
PROTECTED_KINDS = {"Keyboard", "Mouse", "Storage", "Audio", "Camera", "USB hub",
                   "Bluetooth adapter", "Game controller", "Security key", "Printer",
                   "Network adapter", "Touchpad / touchscreen", "Headset"}


@dataclass
class HidInterface:
    path: bytes
    vid: int
    pid: int
    usage_page: int
    usage: int
    interface_number: int = -1
    manufacturer: str = ""
    product: str = ""
    serial: str = ""
    bus: str = "usb"            # usb | bluetooth | other

    @property
    def instance_id(self) -> str:
        """Windows device instance ID derived from the HID path ('' elsewhere)."""
        text = self.path.decode("utf-8", "replace")
        if not text.startswith("\\\\?\\"):
            return ""
        body = text[4:].rsplit("#{", 1)[0]     # Bluetooth HID IDs contain a "{...}" of their own
        return body.replace("#", "\\").upper()

    @property
    def is_lamparray(self) -> bool:
        return self.usage_page == LAMPARRAY_PAGE and self.usage == LAMPARRAY_USAGE

    @property
    def is_vendor_defined(self) -> bool:
        return hd.is_vendor_page(self.usage_page)

    @property
    def usage_text(self) -> str:
        return hd.describe_usage((self.usage_page << 16) | self.usage)


@dataclass
class UsbEndpoint:
    address: int
    transfer: str
    max_packet: int
    interval: int

    @property
    def direction(self) -> str:
        return "IN" if self.address & 0x80 else "OUT"


@dataclass
class UsbInterface:
    number: int
    alternate: int
    cls: int
    subclass: int
    protocol: int
    endpoints: list[UsbEndpoint] = field(default_factory=list)

    @property
    def class_name(self) -> str:
        return USB_CLASS_NAMES.get(self.cls, f"Class 0x{self.cls:02X}")


@dataclass
class UsbDescriptor:
    vid: int
    pid: int
    bcd_usb: int = 0
    bcd_device: int = 0
    dev_class: int = 0
    bus: int = 0
    address: int = 0
    port_path: tuple[int, ...] = ()
    max_power_ma: int = 0
    interfaces: list[UsbInterface] = field(default_factory=list)
    error: str = ""

    @property
    def usb_version(self) -> str:
        return f"{self.bcd_usb >> 8}.{(self.bcd_usb >> 4) & 0xF}{self.bcd_usb & 0xF}"


@dataclass
class SerialPortInfo:
    device: str
    vid: int | None = None
    pid: int | None = None
    serial: str = ""
    description: str = ""
    manufacturer: str = ""


@dataclass
class DetectedDevice:
    key: str
    bus: str                              # usb | bluetooth | network
    name: str
    manufacturer: str = ""
    vid: int | None = None
    pid: int | None = None
    serial: str = ""
    built_in: bool = False
    kinds: list[str] = field(default_factory=list)
    nodes: list[PnpNode] = field(default_factory=list)
    usb: UsbDescriptor | None = None
    hid: list[HidInterface] = field(default_factory=list)
    ports: list[SerialPortInfo] = field(default_factory=list)
    network: WledInfo | None = None
    protocol: str | None = None           # key into the device database, when one applies
    support: str = "none"                 # supported | candidate | unknown-protocol | none
    support_reason: str = ""

    @property
    def id_text(self) -> str:
        if self.vid is None or self.pid is None:
            return "—"
        return f"{self.vid:04X}:{self.pid:04X}"

    @property
    def match_id(self) -> str:
        """Identity that survives moving the device to another USB port."""
        if self.bus == "network":
            return self.key
        vid = f"{self.vid:04X}" if self.vid is not None else "----"
        pid = f"{self.pid:04X}" if self.pid is not None else "----"
        return f"{self.bus}:{vid}:{pid}:{self.serial}"

    @property
    def protected(self) -> bool:
        return any(k in PROTECTED_KINDS for k in self.kinds)

    @property
    def lamparray_interfaces(self) -> list[HidInterface]:
        return [h for h in self.hid if h.is_lamparray]

    @property
    def bus_label(self) -> str:
        return {"usb": "USB", "bluetooth": "Bluetooth", "network": "Network (Wi-Fi)"}.get(
            self.bus, self.bus)


@dataclass
class Snapshot:
    when: float
    devices: list[DetectedDevice]
    notes: list[str] = field(default_factory=list)      # things the scan could not read
    network_scanned: bool = False
    started: float = 0.0                                # when this scan began looking

    def by_key(self, key: str) -> DetectedDevice | None:
        return next((d for d in self.devices if d.key == key), None)

    def find_match(self, match_id: str) -> DetectedDevice | None:
        return next((d for d in self.devices if d.match_id == match_id), None)

    def lighting_devices(self) -> list[DetectedDevice]:
        return [d for d in self.devices if d.support in ("supported", "candidate")]


# ---------------------------------------------------------------------------
# Raw scans
# ---------------------------------------------------------------------------

def scan_usb_descriptors() -> tuple[list[UsbDescriptor], str]:
    """USB descriptors via libusb.  Reads cached descriptors only; opens nothing."""
    try:
        import usb.core
        backend = None
        try:
            import libusb_package
            backend = libusb_package.get_libusb1_backend()
        except Exception:
            backend = None
        found = list(usb.core.find(find_all=True, backend=backend))
    except Exception as exc:
        return [], f"USB descriptors unavailable ({exc})"
    result: list[UsbDescriptor] = []
    for dev in found:
        try:
            info = UsbDescriptor(vid=dev.idVendor, pid=dev.idProduct, bcd_usb=dev.bcdUSB,
                                 bcd_device=dev.bcdDevice, dev_class=dev.bDeviceClass,
                                 bus=dev.bus or 0, address=dev.address or 0,
                                 port_path=tuple(dev.port_numbers or ()))
        except Exception as exc:
            log.debug("Skipping a USB device that could not be described: %s", exc)
            continue
        try:
            for cfg in dev:
                unit = 8 if info.bcd_usb >= 0x0300 else 2
                info.max_power_ma = max(info.max_power_ma, cfg.bMaxPower * unit)
                for intf in cfg:
                    entry = UsbInterface(intf.bInterfaceNumber, intf.bAlternateSetting,
                                         intf.bInterfaceClass, intf.bInterfaceSubClass,
                                         intf.bInterfaceProtocol)
                    for ep in intf:
                        entry.endpoints.append(UsbEndpoint(
                            ep.bEndpointAddress, ENDPOINT_TYPES.get(ep.bmAttributes & 3, "?"),
                            ep.wMaxPacketSize, ep.bInterval))
                    info.interfaces.append(entry)
                break   # the first configuration is the one in use on virtually every device
        except Exception as exc:
            info.error = str(exc)
        result.append(info)
    return result, ""


_HID_BUS = {1: "usb", 2: "bluetooth"}


def scan_hid() -> tuple[list[HidInterface], str]:
    """HID interfaces via hidapi (enumeration only)."""
    try:
        import hid
        entries = hid.enumerate()
    except Exception as exc:
        return [], f"HID list unavailable ({exc})"
    result: list[HidInterface] = []
    for e in entries:
        path = e.get("path") or b""
        if isinstance(path, str):
            path = path.encode("utf-8")
        bus = _HID_BUS.get(e.get("bus_type", 1), "other")
        upper = path.upper()
        if b"BTHENUM" in upper or b"BTHLEDEVICE" in upper or b"{00001124-" in upper \
                or b"{00001812-" in upper:
            bus = "bluetooth"
        result.append(HidInterface(
            path=path, vid=e.get("vendor_id", 0), pid=e.get("product_id", 0),
            usage_page=e.get("usage_page", 0), usage=e.get("usage", 0),
            interface_number=e.get("interface_number", -1),
            manufacturer=(e.get("manufacturer_string") or "").strip(),
            product=(e.get("product_string") or "").strip(),
            serial=(e.get("serial_number") or "").strip(), bus=bus))
    return result, ""


def scan_serial_ports() -> list[SerialPortInfo]:
    try:
        from serial.tools import list_ports
        ports = list(list_ports.comports())
    except Exception as exc:
        log.debug("Serial port list unavailable: %s", exc)
        return []
    return [SerialPortInfo(p.device, p.vid, p.pid, p.serial_number or "",
                           p.description or "", p.manufacturer or "") for p in ports]


def quick_signature() -> frozenset:
    """Cheap fingerprint used to notice that something was plugged in or removed."""
    parts: set = set()
    if windows_pnp.IS_WINDOWS:
        try:
            parts.update(windows_pnp.signature())
        except OSError as exc:
            log.debug("PnP signature failed: %s", exc)
    else:
        usb_list, _ = scan_usb_descriptors()
        parts.update(("usb", d.vid, d.pid, d.bus, d.address) for d in usb_list)
        hid_list, _ = scan_hid()
        parts.update(("hid", h.path) for h in hid_list)
    parts.update(("port", p.device) for p in scan_serial_ports())
    return frozenset(parts)


# ---------------------------------------------------------------------------
# Putting the views together
# ---------------------------------------------------------------------------

def bluetooth_address(instance_id: str) -> str:
    for pattern in _BT_PATTERNS:
        m = pattern.search(instance_id)
        if m:
            return m.group(1)
    return ""


def _clean_maker(text: str) -> str:
    text = (text or "").strip()
    return "" if text.startswith("(") else text     # "(Standard system devices)" etc.


def _kinds(device: DetectedDevice) -> list[str]:
    kinds: list[str] = []

    def add(kind: str) -> None:
        if kind not in kinds:
            kinds.append(kind)

    for h in device.hid:
        page, usage = h.usage_page, h.usage
        if h.is_lamparray:
            add("Lighting (LampArray)")
        elif page == 0x01 and usage == 0x06:
            add("Keyboard")
        elif page == 0x01 and usage == 0x02:
            add("Mouse")
        elif page == 0x01 and usage in (0x04, 0x05, 0x08):
            add("Game controller")
        elif page == 0x0D:
            add("Touchpad / touchscreen")
        elif page == 0x0B:
            add("Headset")
        elif page == 0xF1D0:
            add("Security key")
    if device.usb is not None:
        if device.usb.dev_class == 0x09:
            add("USB hub")
        for intf in device.usb.interfaces:
            if intf.cls == 0x09:
                add("USB hub")
            elif intf.cls == 0x01:
                add("Audio")
            elif intf.cls == 0x08:
                add("Storage")
            elif intf.cls in (0x0E, 0x06):
                add("Camera")
            elif intf.cls == 0x07:
                add("Printer")
            elif intf.cls == 0xE0 and intf.subclass == 0x01:
                add("Bluetooth adapter")
            elif intf.cls == 0x03 and intf.subclass == 0x01 and intf.protocol == 0x01:
                add("Keyboard")
            elif intf.cls == 0x03 and intf.subclass == 0x01 and intf.protocol == 0x02:
                add("Mouse")
            elif intf.cls in (0x02, 0x0A):
                add("Serial port")
    class_map = {"KEYBOARD": "Keyboard", "MOUSE": "Mouse", "MEDIA": "Audio",
                 "AUDIOENDPOINT": "Audio", "CAMERA": "Camera", "IMAGE": "Camera",
                 "DISKDRIVE": "Storage", "WPD": "Storage", "BLUETOOTH": "Bluetooth adapter",
                 "NET": "Network adapter", "PRINTER": "Printer", "PORTS": "Serial port",
                 "BIOMETRIC": "Security key", "SMARTCARDREADER": "Security key"}
    for node in device.nodes:
        cls = node.device_class.upper()
        if cls in class_map:
            # A Bluetooth mouse's own nodes are class "Bluetooth"; that is not an adapter.
            if not (cls == "BLUETOOTH" and device.bus == "bluetooth"):
                add(class_map[cls])
        if cls == "USB" and node.service.lower().startswith("usbhub"):
            add("USB hub")
        if node.instance_id.startswith("USBSTOR\\"):
            add("Storage")
    if device.ports:
        add("Serial port")
    if any(h.is_vendor_defined for h in device.hid):
        add("Vendor-defined HID")
    if device.usb is not None and any(i.cls == 0xFF for i in device.usb.interfaces):
        add("Vendor-specific USB")
    if device.network is not None:
        add("WLED controller")
    return kinds


def _assess(device: DetectedDevice, db: DeviceDatabase) -> None:
    """Decide whether lighting can be controlled, and say why or why not."""
    if device.network is not None:
        device.protocol, device.support = "wled", "supported"
        device.support_reason = (f"Identified itself as WLED {device.network.version} with "
                                 f"{device.network.led_count} LED(s).")
        return
    if device.lamparray_interfaces:
        device.protocol, device.support = "hid-lamparray", "supported"
        device.support_reason = ("Exposes the standard HID LampArray lighting interface "
                                 "(usage page 0x59). Its report layout is read from the device.")
        return
    board_ports = [p for p in device.ports if db.is_controller_board_vendor(p.vid)]
    if board_ports or (device.ports and db.is_controller_board_vendor(device.vid)):
        device.protocol, device.support = "mprgb-serial", "candidate"
        device.support_reason = ("A microcontroller board with a serial port. It is only used "
                                 "after it identifies itself as running the controller firmware.")
        return
    if any(h.is_vendor_defined for h in device.hid):
        device.support = "unknown-protocol"
        pages = sorted({f"0x{h.usage_page:04X}" for h in device.hid if h.is_vendor_defined})
        device.support_reason = (
            "Has a vendor-defined HID interface (usage page " + ", ".join(pages) + "). "
            "Manufacturers often put lighting control there, but the commands are private to "
            "each product. This app does not guess them: nothing is sent until the exact "
            "protocol for this product has been confirmed.")
        return
    if device.usb is not None and any(i.cls == 0xFF for i in device.usb.interfaces):
        device.support = "unknown-protocol"
        device.support_reason = (
            "Has a vendor-specific USB interface. Reaching it would mean replacing the "
            "device's Windows driver and knowing the manufacturer's private commands, so "
            "this app leaves it alone.")
        return
    device.support = "none"
    if "USB hub" in device.kinds and len(device.kinds) == 1:
        device.support_reason = "A USB hub. It passes other devices through and has no lighting interface."
    elif device.kinds:
        device.support_reason = ("Talks to the computer, but only as: " + ", ".join(device.kinds)
                                 + ". It exposes no interface for lighting control.")
    else:
        device.support_reason = "Talks to the computer, but exposes no interface for lighting control."


def build_devices(nodes: list[PnpNode], usb_list: list[UsbDescriptor],
                  hid_list: list[HidInterface], ports: list[SerialPortInfo],
                  network: list[WledInfo], db: DeviceDatabase) -> list[DetectedDevice]:
    by_id = {n.instance_id: n for n in nodes}
    devices: dict[str, DetectedDevice] = {}

    def usb_device(root: PnpNode) -> DetectedDevice:
        m = _USB_ROOT.match(root.instance_id)
        vid, pid, tail = int(m.group(1), 16), int(m.group(2), 16), m.group(3)
        return DetectedDevice(key=root.instance_id, bus="usb", name=root.best_name,
                              vid=vid, pid=pid, serial="" if "&" in tail else tail,
                              built_in=root.built_in)

    def root_key(node: PnpNode) -> str | None:
        current: PnpNode | None = node
        for _ in range(12):
            if current is None:
                break
            if _USB_ROOT.match(current.instance_id):
                if current.instance_id not in devices:
                    devices[current.instance_id] = usb_device(current)
                return current.instance_id
            address = bluetooth_address(current.instance_id)
            if address:
                key = f"BT:{address}"
                if key not in devices:
                    devices[key] = DetectedDevice(key=key, bus="bluetooth",
                                                  name=current.best_name, serial=address)
                return key
            current = by_id.get(current.parent)
        m = _HID_USB.match(node.instance_id)        # parent link missing: match by VID/PID
        if m:
            vid, pid = int(m.group(1), 16), int(m.group(2), 16)
            for dev in devices.values():
                if dev.bus == "usb" and dev.vid == vid and dev.pid == pid:
                    return dev.key
        return None

    # Roots first so that fallback matching can find them.
    for node in nodes:
        if _USB_ROOT.match(node.instance_id):
            devices[node.instance_id] = usb_device(node)
    node_owner: dict[str, str] = {}
    for node in nodes:
        key = root_key(node)
        if key is None:
            continue
        devices[key].nodes.append(node)
        node_owner[node.instance_id] = key
        if devices[key].bus == "bluetooth" and node.instance_id.startswith(
                ("BTHENUM\\DEV_", "BTHLE\\DEV_")) and node.best_name:
            devices[key].name = node.best_name

    # HID interfaces
    loose_hid: dict[tuple, DetectedDevice] = {}
    for h in hid_list:
        owner = node_owner.get(h.instance_id)
        if owner is None and nodes:
            owner = next((d.key for d in devices.values()
                          if d.bus == h.bus == "usb" and d.vid == h.vid and d.pid == h.pid), None)
        if owner is not None:
            devices[owner].hid.append(h)
            continue
        if h.bus == "other":
            continue                                 # built-in I2C/SPI devices such as touchpads
        group = (h.bus, h.vid, h.pid, h.serial)
        dev = loose_hid.get(group)
        if dev is None:
            dev = DetectedDevice(key=f"{h.bus}:{h.vid:04X}:{h.pid:04X}:{h.serial}", bus=h.bus,
                                 name=h.product or "HID device", vid=h.vid, pid=h.pid,
                                 serial=h.serial)
            loose_hid[group] = dev
        dev.hid.append(h)

    # USB descriptors
    unclaimed = list(usb_list)
    for dev in list(devices.values()) + list(loose_hid.values()):
        if dev.bus != "usb" or dev.vid is None:
            continue
        match = next((u for u in unclaimed if u.vid == dev.vid and u.pid == dev.pid), None)
        if match is not None:
            dev.usb = match
            unclaimed.remove(match)
    for u in unclaimed:
        if nodes:
            continue    # Windows already listed every real device; what is left are root hubs
        key = f"usb:{u.bus}-{'.'.join(map(str, u.port_path)) or u.address}:{u.vid:04X}:{u.pid:04X}"
        devices[key] = DetectedDevice(key=key, bus="usb", name="USB device", vid=u.vid,
                                      pid=u.pid, usb=u)
    for dev in loose_hid.values():
        devices.setdefault(dev.key, dev)

    # Serial ports
    for port in ports:
        if port.vid is None:
            continue
        owner = next((d for d in devices.values() if d.bus == "usb" and d.vid == port.vid
                      and d.pid == port.pid and (not port.serial or not d.serial
                                                 or d.serial.upper() == port.serial.upper())), None)
        if owner is None:
            key = f"usb-serial:{port.device}"
            owner = devices.setdefault(key, DetectedDevice(
                key=key, bus="usb", name=port.description or port.device, vid=port.vid,
                pid=port.pid, serial=port.serial))
        owner.ports.append(port)

    # Network controllers
    for info in network:
        devices[info.key] = DetectedDevice(key=info.key, bus="network", name=info.name,
                                           manufacturer="WLED", serial=info.mac, network=info)

    result = list(devices.values())
    for dev in result:
        first = next((h for h in dev.hid if h.product), None)
        if first is not None and (not dev.name or dev.name in ("USB device", "HID device")
                                  or dev.name.lower().startswith(("usb composite", "usb input"))):
            dev.name = first.product
        if not dev.manufacturer:
            dev.manufacturer = (next((h.manufacturer for h in dev.hid if h.manufacturer), "")
                                or db.vendor_name(dev.vid)
                                or next((_clean_maker(n.manufacturer) for n in dev.nodes
                                         if _clean_maker(n.manufacturer)), ""))
        dev.kinds = _kinds(dev)
        _assess(dev, db)
    order = {"supported": 0, "candidate": 1, "unknown-protocol": 2, "none": 3}
    result.sort(key=lambda d: (order.get(d.support, 9), d.built_in, d.bus, d.name.lower()))
    return result


def full_scan(db: DeviceDatabase, network: list[WledInfo] | None = None,
              network_scanned: bool = False) -> Snapshot:
    started = time.time()
    notes: list[str] = []
    nodes: list[PnpNode] = []
    if windows_pnp.IS_WINDOWS:
        try:
            nodes = windows_pnp.scan()
        except OSError as exc:
            notes.append(f"Windows device list unavailable ({exc})")
    usb_list, usb_note = scan_usb_descriptors()
    hid_list, hid_note = scan_hid()
    notes.extend(n for n in (usb_note, hid_note) if n)
    devices = build_devices(nodes, usb_list, hid_list, scan_serial_ports(), network or [], db)
    return Snapshot(time.time(), devices, notes, network_scanned, started)


# ---------------------------------------------------------------------------
# Background detection
# ---------------------------------------------------------------------------

class DetectionWorker(QThread):
    """Watches for devices coming and going without ever blocking the interface."""

    snapshotReady = Signal(object)          # Snapshot
    networkScanStarted = Signal()
    networkScanFinished = Signal(int)       # number of controllers found

    POLL_SECONDS = 1.5

    def __init__(self, db: DeviceDatabase, extra_hosts=lambda: [], parent=None):
        super().__init__(parent)
        self.db = db
        self._extra_hosts = extra_hosts
        self._wake = threading.Event()
        self._stop = False
        self._force = True
        self._want_network = False
        self._network: list[WledInfo] = []
        self._network_scanned = False

    def rescan(self, network: bool = False) -> None:
        self._force = True
        if network:
            self._want_network = True
        self._wake.set()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()

    def run(self) -> None:
        last_signature = None
        while not self._stop:
            try:
                signature = quick_signature()
            except Exception:
                log.exception("Could not read the device list")
                signature = None
            if self._want_network:
                self._want_network = False
                self.networkScanStarted.emit()
                try:
                    self._network = network_lighting.discover(extra_hosts=list(self._extra_hosts()))
                except Exception:
                    log.exception("Network discovery failed")
                    self._network = []
                self._network_scanned = True
                self._force = True
                self.networkScanFinished.emit(len(self._network))
            if self._force or signature != last_signature:
                self._force = False
                last_signature = signature
                try:
                    snapshot = full_scan(self.db, self._network, self._network_scanned)
                except Exception:
                    log.exception("Device scan failed")
                else:
                    if not self._stop:
                        self.snapshotReady.emit(snapshot)
            self._wake.wait(self.POLL_SECONDS)
            self._wake.clear()


# ---------------------------------------------------------------------------
# The unplug / replug test
# ---------------------------------------------------------------------------

@dataclass
class ReplugResult:
    verdict: str                          # "power-only" | "found"
    devices: list[DetectedDevice] = field(default_factory=list)

    @property
    def best(self) -> DetectedDevice | None:
        order = {"supported": 0, "candidate": 1, "unknown-protocol": 2, "none": 3}
        ranked = sorted(self.devices, key=lambda d: order.get(d.support, 9))
        return ranked[0] if ranked else None


class ReplugTest:
    """Find which device (if any) the computer loses when the mouse pad is unplugged.

    A pad that only takes power makes no difference to the device list at all.
    The answer does not depend on how fast the buttons are pressed: every scan
    from start to finish is compared with the starting list, and the "unplugged"
    step only completes once a scan that began after the button press has come in.
    """

    IDLE, WAIT_UNPLUG, CHECK_UNPLUG, WAIT_REPLUG, DONE = (
        "idle", "wait-unplug", "check-unplug", "wait-replug", "done")

    def __init__(self) -> None:
        self.state = self.IDLE
        self._baseline: dict[str, DetectedDevice] = {}
        self._confirmed_at = 0.0
        self.removed: dict[str, DetectedDevice] = {}     # were there at the start, went away
        self.added: dict[str, DetectedDevice] = {}       # were not there at the start
        self.returned: set[str] = set()                  # removed ones that are back now
        self.result: ReplugResult | None = None

    @staticmethod
    def _wired(snapshot: Snapshot) -> dict[str, DetectedDevice]:
        return {d.key: d for d in snapshot.devices if d.bus == "usb"}

    def start(self, snapshot: Snapshot) -> None:
        self._baseline = self._wired(snapshot)
        self.removed, self.added, self.returned, self.result = {}, {}, set(), None
        self.state = self.WAIT_UNPLUG

    def feed(self, snapshot: Snapshot) -> None:
        if self.state in (self.IDLE, self.DONE):
            return
        current = self._wired(snapshot)
        for key, device in self._baseline.items():
            if key not in current:
                self.removed.setdefault(key, device)
        for key, device in current.items():
            if key not in self._baseline:
                self.added[key] = device
            elif key in self.removed:
                self.removed[key] = device               # back again: keep the freshest details
        self.returned = {key for key in self.removed if key in current}
        if self.state == self.CHECK_UNPLUG and snapshot.started >= self._confirmed_at:
            self.state = self.WAIT_REPLUG

    def confirm_unplugged(self, now: float | None = None) -> None:
        """The person says the cable is out.  A scan begun after this moment must arrive
        before the test moves on, so a quick click cannot hide a device that vanished."""
        if self.state == self.WAIT_UNPLUG:
            self._confirmed_at = time.time() if now is None else now
            self.state = self.CHECK_UNPLUG

    def finish(self) -> ReplugResult:
        changed: dict[str, DetectedDevice] = {}
        for device in list(self.removed.values()) + list(self.added.values()):
            changed[device.match_id] = device
        devices = list(changed.values())
        # A hub that carries other devices is not the pad itself.
        non_hubs = [d for d in devices if d.kinds != ["USB hub"]]
        self.result = ReplugResult("found" if devices else "power-only", non_hubs or devices)
        self.state = self.DONE
        return self.result


# ---------------------------------------------------------------------------
# The automatic search
# ---------------------------------------------------------------------------

_PAD_NAME = re.compile(r"mouse\s*-?\s*(pad|mat)|desk\s*-?\s*(pad|mat)|\bmat\b|blade\s*-?\s*hawks?",
                       re.IGNORECASE)
_LIGHT_NAME = re.compile(r"\b(a?rgb|leds?|lights?|lighting|lamp|glow)\b", re.IGNORECASE)


def looks_like_mouse_pad(device: DetectedDevice) -> bool:
    """The device calls itself a mouse pad / mat.  A hint for sorting, never a reason to send."""
    return bool(_PAD_NAME.search(f"{device.name} {device.manufacturer}"))


def unidentified(device: DetectedDevice) -> bool:
    """Plugged in, but it never told Windows what it is ("Unknown USB Device")."""
    return device.bus == "usb" and device.vid == 0


@dataclass
class AutoFind:
    """What one scan says about where the mouse pad is.

    Worked out from the scan alone: nothing is opened and nothing is sent to any
    device to reach this answer.
    """
    verdict: str                                   # found | choose | possible | not-seen
    pick: DetectedDevice | None = None             # usable without asking: it can only be lighting
    usable: list[DetectedDevice] = field(default_factory=list)     # lighting that can be controlled
    possible: list[DetectedDevice] = field(default_factory=list)   # may be the pad; no control
    others: list[DetectedDevice] = field(default_factory=list)     # everything else that was seen
    network_scanned: bool = False

    @property
    def looked_at(self) -> int:
        return len(self.usable) + len(self.possible) + len(self.others)


def auto_find(snapshot: Snapshot, skip=()) -> AutoFind:
    """Sort what the computer can see into usable lighting, possible mouse pads, and the rest.

    Only a device that declares the standard lighting interface and is nothing else
    (not also a keyboard, a mouse, ...) is picked without asking.  A keyboard with
    controllable lights, a controller board or a network controller is offered as a
    choice instead: the scan cannot tell whether that is the mouse pad, and this app
    does not start talking to a device on a guess.  `skip` lists devices the user
    told the app to stop using.

    A mouse pad whose cable only carries power is in no list at all, so "not-seen"
    is the most this can say about it; the unplug/replug test is what confirms it.
    """
    result = AutoFind("not-seen", network_scanned=snapshot.network_scanned)
    for device in snapshot.devices:
        if device.built_in or device.kinds == ["USB hub"]:
            continue
        if device.support in ("supported", "candidate"):
            result.usable.append(device)
        elif (looks_like_mouse_pad(device) or unidentified(device)
              or (not device.protected and (device.support == "unknown-protocol"
                                            or _LIGHT_NAME.search(device.name)))):
            result.possible.append(device)
        else:
            result.others.append(device)
    result.usable.sort(key=lambda d: (not looks_like_mouse_pad(d), d.support != "supported"))
    result.possible.sort(key=lambda d: not looks_like_mouse_pad(d))

    only_lighting = [d for d in result.usable if d.protocol == "hid-lamparray"
                     and not d.protected and d.match_id not in skip]
    if len(only_lighting) > 1:
        only_lighting = [d for d in only_lighting if looks_like_mouse_pad(d)]
    if len(only_lighting) == 1:
        result.pick = only_lighting[0]

    if result.pick is not None:
        result.verdict = "found"
    elif result.usable:
        result.verdict = "choose"
    elif result.possible:
        result.verdict = "possible"
    return result
