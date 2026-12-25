"""Windows Plug and Play enumeration (read-only).

Asks Windows which devices are present, using SetupAPI and the Configuration
Manager.  This only reads what Windows already knows about each device; it never
opens a device, sends anything to it, or touches its driver.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass, field

IS_WINDOWS = sys.platform == "win32"

# Device tree branches worth reading: USB, HID (any bus) and Bluetooth.
WANTED_PREFIXES = ("USB\\", "HID\\", "USBSTOR\\", "BTHENUM\\", "BTHLE\\", "BTHLEDEVICE\\")

DIGCF_PRESENT = 0x02
DIGCF_ALLCLASSES = 0x04

SPDRP_DEVICEDESC = 0
SPDRP_HARDWAREID = 1
SPDRP_SERVICE = 4
SPDRP_CLASS = 7
SPDRP_MFG = 11
SPDRP_FRIENDLYNAME = 12
SPDRP_LOCATION_INFORMATION = 13
SPDRP_REMOVAL_POLICY = 31

REG_SZ, REG_EXPAND_SZ, REG_DWORD, REG_MULTI_SZ = 1, 2, 4, 7
DEVPROP_TYPE_STRING = 0x12
ERROR_INSUFFICIENT_BUFFER = 122
CR_SUCCESS = 0

REMOVAL_EXPECT_NO_REMOVAL = 1


@dataclass
class PnpNode:
    instance_id: str
    parent: str = ""
    description: str = ""          # from the driver, e.g. "USB Input Device"
    friendly_name: str = ""
    bus_description: str = ""      # what the device calls itself on the bus
    manufacturer: str = ""
    device_class: str = ""
    service: str = ""
    location: str = ""
    hardware_ids: list[str] = field(default_factory=list)
    removal_policy: int | None = None

    @property
    def best_name(self) -> str:
        return self.bus_description or self.friendly_name or self.description or self.instance_id

    @property
    def built_in(self) -> bool:
        return self.removal_policy == REMOVAL_EXPECT_NO_REMOVAL


if IS_WINDOWS:
    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", GUID),
                    ("DevInst", wintypes.DWORD), ("Reserved", ctypes.c_size_t)]

    class DEVPROPKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wintypes.ULONG)]

    def _propkey(d1: int, d2: int, d3: int, d4: bytes, pid: int) -> "DEVPROPKEY":
        return DEVPROPKEY(GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4)), pid)

    # DEVPKEY_Device_BusReportedDeviceDesc {540b947e-8b40-45bc-a8a2-6a0b894cbda2}, 4
    _KEY_BUS_DESC = _propkey(0x540B947E, 0x8B40, 0x45BC,
                             bytes([0xA8, 0xA2, 0x6A, 0x0B, 0x89, 0x4C, 0xBD, 0xA2]), 4)

    _setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    _cfgmgr = ctypes.WinDLL("cfgmgr32", use_last_error=True)

    _HDEVINFO = ctypes.c_void_p
    _PDATA = ctypes.POINTER(SP_DEVINFO_DATA)
    _PDWORD = ctypes.POINTER(wintypes.DWORD)

    _SetupDiGetClassDevsW = _setupapi.SetupDiGetClassDevsW
    _SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
    _SetupDiGetClassDevsW.restype = _HDEVINFO

    _SetupDiEnumDeviceInfo = _setupapi.SetupDiEnumDeviceInfo
    _SetupDiEnumDeviceInfo.argtypes = [_HDEVINFO, wintypes.DWORD, _PDATA]
    _SetupDiEnumDeviceInfo.restype = wintypes.BOOL

    _SetupDiGetDeviceInstanceIdW = _setupapi.SetupDiGetDeviceInstanceIdW
    _SetupDiGetDeviceInstanceIdW.argtypes = [_HDEVINFO, _PDATA, ctypes.c_void_p, wintypes.DWORD, _PDWORD]
    _SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL

    _SetupDiGetDeviceRegistryPropertyW = _setupapi.SetupDiGetDeviceRegistryPropertyW
    _SetupDiGetDeviceRegistryPropertyW.argtypes = [_HDEVINFO, _PDATA, wintypes.DWORD, _PDWORD,
                                                   ctypes.c_void_p, wintypes.DWORD, _PDWORD]
    _SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL

    _SetupDiDestroyDeviceInfoList = _setupapi.SetupDiDestroyDeviceInfoList
    _SetupDiDestroyDeviceInfoList.argtypes = [_HDEVINFO]
    _SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

    try:
        _SetupDiGetDevicePropertyW = _setupapi.SetupDiGetDevicePropertyW
        _SetupDiGetDevicePropertyW.argtypes = [_HDEVINFO, _PDATA, ctypes.POINTER(DEVPROPKEY),
                                               ctypes.POINTER(wintypes.ULONG), ctypes.c_void_p,
                                               wintypes.DWORD, _PDWORD, wintypes.DWORD]
        _SetupDiGetDevicePropertyW.restype = wintypes.BOOL
    except AttributeError:      # very old Windows
        _SetupDiGetDevicePropertyW = None

    _CM_Get_Parent = _cfgmgr.CM_Get_Parent
    _CM_Get_Parent.argtypes = [_PDWORD, wintypes.DWORD, wintypes.ULONG]
    _CM_Get_Parent.restype = wintypes.DWORD

    _CM_Get_Device_IDW = _cfgmgr.CM_Get_Device_IDW
    _CM_Get_Device_IDW.argtypes = [wintypes.DWORD, ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG]
    _CM_Get_Device_IDW.restype = wintypes.DWORD

    _INVALID_HANDLE = ctypes.c_void_p(-1).value

    def _open_present_devices():
        handle = _SetupDiGetClassDevsW(None, None, None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
        if handle is None or handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def _instance_id(handle, data) -> str:
        buf = ctypes.create_unicode_buffer(512)
        needed = wintypes.DWORD(0)
        if not _SetupDiGetDeviceInstanceIdW(handle, ctypes.byref(data), buf, len(buf),
                                            ctypes.byref(needed)):
            if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER:
                return ""
            buf = ctypes.create_unicode_buffer(needed.value + 1)
            if not _SetupDiGetDeviceInstanceIdW(handle, ctypes.byref(data), buf, len(buf),
                                                ctypes.byref(needed)):
                return ""
        return buf.value

    def _registry_property(handle, data, prop):
        size = 1024
        for _ in range(2):
            buf = ctypes.create_string_buffer(size)
            regtype = wintypes.DWORD(0)
            needed = wintypes.DWORD(0)
            if _SetupDiGetDeviceRegistryPropertyW(handle, ctypes.byref(data), prop,
                                                  ctypes.byref(regtype), buf, size,
                                                  ctypes.byref(needed)):
                raw = buf.raw[:needed.value] if needed.value else buf.raw
                if regtype.value in (REG_SZ, REG_EXPAND_SZ):
                    return raw.decode("utf-16-le", "replace").split("\0", 1)[0]
                if regtype.value == REG_MULTI_SZ:
                    return [s for s in raw.decode("utf-16-le", "replace").split("\0") if s]
                if regtype.value == REG_DWORD:
                    return int.from_bytes(raw[:4], "little")
                return None
            if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER or not needed.value:
                return None
            size = needed.value + 2
        return None

    def _string_property(handle, data, key) -> str:
        if _SetupDiGetDevicePropertyW is None:
            return ""
        buf = ctypes.create_string_buffer(1024)
        proptype = wintypes.ULONG(0)
        needed = wintypes.DWORD(0)
        if not _SetupDiGetDevicePropertyW(handle, ctypes.byref(data), ctypes.byref(key),
                                          ctypes.byref(proptype), buf, len(buf),
                                          ctypes.byref(needed), 0):
            return ""
        if proptype.value != DEVPROP_TYPE_STRING:
            return ""
        return buf.raw[:needed.value].decode("utf-16-le", "replace").split("\0", 1)[0]

    def _parent_id(devinst: int) -> str:
        parent = wintypes.DWORD(0)
        if _CM_Get_Parent(ctypes.byref(parent), devinst, 0) != CR_SUCCESS:
            return ""
        buf = ctypes.create_unicode_buffer(512)
        if _CM_Get_Device_IDW(parent.value, buf, len(buf), 0) != CR_SUCCESS:
            return ""
        return buf.value

    def _iterate(handle):
        index = 0
        while True:
            data = SP_DEVINFO_DATA()
            data.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
            if not _SetupDiEnumDeviceInfo(handle, index, ctypes.byref(data)):
                break
            index += 1
            yield data


def _wanted(instance_id: str) -> bool:
    return instance_id.upper().startswith(WANTED_PREFIXES)


def signature() -> frozenset[str]:
    """Cheap fingerprint of what is connected, to notice plug/unplug events."""
    if not IS_WINDOWS:
        return frozenset()
    handle = _open_present_devices()
    try:
        ids = set()
        for data in _iterate(handle):
            iid = _instance_id(handle, data)
            if iid and _wanted(iid):
                ids.add(iid.upper())
        return frozenset(ids)
    finally:
        _SetupDiDestroyDeviceInfoList(handle)


def scan() -> list[PnpNode]:
    """Every present USB, HID and Bluetooth device node, with its properties."""
    if not IS_WINDOWS:
        return []
    handle = _open_present_devices()
    nodes: list[PnpNode] = []
    try:
        for data in _iterate(handle):
            iid = _instance_id(handle, data)
            if not iid or not _wanted(iid):
                continue

            def text(prop) -> str:
                value = _registry_property(handle, data, prop)
                return value if isinstance(value, str) else ""

            hardware = _registry_property(handle, data, SPDRP_HARDWAREID)
            removal = _registry_property(handle, data, SPDRP_REMOVAL_POLICY)
            nodes.append(PnpNode(
                instance_id=iid.upper(),
                parent=_parent_id(data.DevInst).upper(),
                description=text(SPDRP_DEVICEDESC),
                friendly_name=text(SPDRP_FRIENDLYNAME),
                bus_description=_string_property(handle, data, _KEY_BUS_DESC),
                manufacturer=text(SPDRP_MFG),
                device_class=text(SPDRP_CLASS),
                service=text(SPDRP_SERVICE),
                location=text(SPDRP_LOCATION_INFORMATION),
                hardware_ids=hardware if isinstance(hardware, list) else [],
                removal_policy=removal if isinstance(removal, int) else None,
            ))
    finally:
        _SetupDiDestroyDeviceInfoList(handle)
    return nodes
