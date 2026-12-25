"""Detection logic, checked against device trees shaped like the ones Windows reports.

The node lists below are hand-written test data (not captured from a real PC);
they follow Windows' documented instance-ID formats.
"""
import pytest

import usb_detection as ud
from device_database import DeviceDatabase
from network_lighting import WledInfo
from windows_pnp import PnpNode

HID_GUID = "{4d1e55b2-f16f-11cf-88cb-001111000030}"


def hid_path(instance_id: str) -> bytes:
    return ("\\\\?\\" + instance_id.replace("\\", "#") + "#" + HID_GUID).encode()


@pytest.fixture
def db(tmp_path):
    return DeviceDatabase(local=tmp_path / "local.json")


def windows_tree():
    receiver = "USB\\VID_046D&PID_C52B\\5&2A0B1C3D&0&2"
    r_mi0 = "USB\\VID_046D&PID_C52B&MI_00\\6&11111111&0&0000"
    r_mi2 = "USB\\VID_046D&PID_C52B&MI_02\\6&11111111&0&0002"
    r_kbd = "HID\\VID_046D&PID_C52B&MI_00\\7&22222222&0&0000"
    r_vend = "HID\\VID_046D&PID_C52B&MI_02&COL01\\7&33333333&0&0000"
    pad = "USB\\VID_1234&PID_5678\\A1B2C3D4"
    pad_hid = "HID\\VID_1234&PID_5678\\8&44444444&0&0000"
    hub = "USB\\VID_05E3&PID_0610\\6&55555555&0&4"
    pico = "USB\\VID_239A&PID_80F4\\E66141040396962A"
    bt_dev = "BTHENUM\\DEV_001F20AABBCC\\8&66666666&0&BLUETOOTHDEVICE_001F20AABBCC"
    bt_svc = ("BTHENUM\\{00001124-0000-1000-8000-00805F9B34FB}_VID&0002046D_PID&B012"
              "\\8&66666666&0&001F20AABBCC_C00000000")
    bt_hid = "HID\\{00001124-0000-1000-8000-00805F9B34FB}_VID&0002046D_PID&B012\\9&77777777&0&0000"
    nodes = [
        PnpNode("USB\\ROOT_HUB30\\4&88888888&0&0", device_class="USB", service="USBHUB3",
                description="USB Root Hub (USB 3.0)"),
        PnpNode(receiver, parent="USB\\ROOT_HUB30\\4&88888888&0&0", description="USB Composite Device",
                bus_description="USB Receiver", device_class="USB", service="usbccgp",
                removal_policy=3),
        PnpNode(r_mi0, parent=receiver, description="USB Input Device", device_class="HIDClass"),
        PnpNode(r_mi2, parent=receiver, description="USB Input Device", device_class="HIDClass"),
        PnpNode(r_kbd, parent=r_mi0, description="HID Keyboard Device", device_class="Keyboard"),
        PnpNode(r_vend, parent=r_mi2, description="HID-compliant vendor-defined device",
                device_class="HIDClass"),
        PnpNode(pad, parent="USB\\ROOT_HUB30\\4&88888888&0&0", description="USB Input Device",
                bus_description="RGB Mouse Mat", device_class="HIDClass", removal_policy=3),
        PnpNode(pad_hid, parent=pad, description="HID-compliant device", device_class="HIDClass"),
        PnpNode(hub, parent="USB\\ROOT_HUB30\\4&88888888&0&0", description="Generic USB Hub",
                device_class="USB", service="USBHUB3"),
        PnpNode(pico, parent=hub, description="USB Composite Device",
                bus_description="Pico", device_class="USB"),
        PnpNode(bt_dev, friendly_name="MX Master", device_class="Bluetooth"),
        PnpNode(bt_svc, description="Bluetooth HID Device", device_class="HIDClass"),
        PnpNode(bt_hid, parent=bt_svc, description="HID-compliant mouse", device_class="Mouse"),
    ]
    hids = [
        ud.HidInterface(hid_path(r_kbd), 0x046D, 0xC52B, 0x01, 0x06, 0, "Logitech", "USB Receiver"),
        ud.HidInterface(hid_path(r_vend), 0x046D, 0xC52B, 0xFF00, 0x01, 2, "Logitech", "USB Receiver"),
        ud.HidInterface(hid_path(pad_hid), 0x1234, 0x5678, 0x59, 0x01, 0, "Acme", "RGB Mouse Mat",
                        "A1B2C3D4"),
        ud.HidInterface(hid_path(bt_hid), 0x046D, 0xB012, 0x01, 0x02, -1, "", "MX Master",
                        bus="bluetooth"),
    ]
    usb = [
        ud.UsbDescriptor(0x046D, 0xC52B, 0x0200, max_power_ma=98, interfaces=[
            ud.UsbInterface(0, 0, 3, 1, 1, [ud.UsbEndpoint(0x81, "interrupt", 8, 8)]),
            ud.UsbInterface(2, 0, 3, 0, 0, [ud.UsbEndpoint(0x83, "interrupt", 32, 2)])]),
        ud.UsbDescriptor(0x1234, 0x5678, 0x0200, max_power_ma=500, interfaces=[
            ud.UsbInterface(0, 0, 3, 0, 0, [ud.UsbEndpoint(0x81, "interrupt", 64, 1)])]),
        ud.UsbDescriptor(0x05E3, 0x0610, 0x0210, dev_class=9, interfaces=[
            ud.UsbInterface(0, 0, 9, 0, 1)]),
        ud.UsbDescriptor(0x239A, 0x80F4, 0x0200, dev_class=0xEF, max_power_ma=100, interfaces=[
            ud.UsbInterface(0, 0, 2, 2, 0), ud.UsbInterface(1, 0, 0x0A, 0, 0),
            ud.UsbInterface(2, 0, 8, 6, 0x50)]),
        ud.UsbDescriptor(0x8086, 0x9A13, 0x0300, dev_class=9),     # root hub seen by libusb
    ]
    ports = [ud.SerialPortInfo("COM5", 0x239A, 0x80F4, "E66141040396962A", "USB Serial Device (COM5)")]
    return nodes, usb, hids, ports


def test_windows_tree_grouping(db):
    nodes, usb, hids, ports = windows_tree()
    devices = ud.build_devices(nodes, usb, hids, ports, [], db)
    by_name = {d.name: d for d in devices}
    assert set(by_name) == {"USB Receiver", "RGB Mouse Mat", "Generic USB Hub", "Pico", "MX Master"}

    receiver = by_name["USB Receiver"]
    assert (receiver.vid, receiver.pid, receiver.serial) == (0x046D, 0xC52B, "")
    assert len(receiver.nodes) == 5 and len(receiver.hid) == 2
    assert receiver.manufacturer == "Logitech"
    assert "Keyboard" in receiver.kinds and receiver.protected
    assert receiver.support == "unknown-protocol" and "0xFF00" in receiver.support_reason

    pad = by_name["RGB Mouse Mat"]
    assert pad.serial == "A1B2C3D4" and pad.match_id == "usb:1234:5678:A1B2C3D4"
    assert pad.protocol == "hid-lamparray" and pad.support == "supported"
    assert not pad.protected and pad.usb.max_power_ma == 500

    hub = by_name["Generic USB Hub"]
    assert hub.kinds == ["USB hub"] and hub.support == "none"

    pico = by_name["Pico"]
    assert pico.ports[0].device == "COM5"
    assert pico.protocol == "mprgb-serial" and pico.support == "candidate"

    mouse = by_name["MX Master"]
    assert mouse.bus == "bluetooth" and mouse.serial == "001F20AABBCC"
    assert mouse.kinds == ["Mouse"] and mouse.support == "none"
    # Supported devices sort first.
    assert devices[0].name == "RGB Mouse Mat"


def test_network_controller_is_listed(db):
    wled = WledInfo("192.168.1.50", "Desk strip", "0.15.0", "aabbccddeeff", 30)
    devices = ud.build_devices([], [], [], [], [wled], db)
    assert devices[0].bus == "network" and devices[0].protocol == "wled"
    assert devices[0].match_id == "wled:aabbccddeeff"


def test_fallback_without_windows_tree(db):
    usb = [ud.UsbDescriptor(0x1234, 0x5678, 0x0200, bus=1, address=4, port_path=(2,),
                            interfaces=[ud.UsbInterface(0, 0, 3, 0, 0)])]
    hids = [ud.HidInterface(b"/dev/hidraw3", 0x1234, 0x5678, 0x59, 0x01, 0, "Acme", "Mat")]
    devices = ud.build_devices([], usb, hids, [], [], db)
    assert len(devices) == 1
    assert devices[0].name == "Mat" and devices[0].usb is usb[0]
    assert devices[0].support == "supported"


def test_bluetooth_address_patterns():
    assert ud.bluetooth_address("BTHENUM\\DEV_001F20AABBCC\\8&1&0&BLUETOOTHDEVICE_001F20AABBCC") == "001F20AABBCC"
    assert ud.bluetooth_address("BTHLE\\DEV_E4A1B2C3D4E5\\7&ABC&0&E4A1B2C3D4E5") == "E4A1B2C3D4E5"
    assert ud.bluetooth_address(
        "BTHLEDEVICE\\{00001812-0000-1000-8000-00805F9B34FB}_DEV_VID&02046D_PID&B01B_REV&0003_E4A1B2C3D4E5\\9&1&0&0020"
    ) == "E4A1B2C3D4E5"
    assert ud.bluetooth_address("USB\\VID_046D&PID_C52B\\5&2A0B1C3D&0&2") == ""


def snapshot(devices, started=0.0):
    return ud.Snapshot(started, devices, started=started)


def test_replug_power_only(db):
    nodes, usb, hids, ports = windows_tree()
    devices = ud.build_devices(nodes, usb, hids, ports, [], db)
    test = ud.ReplugTest()
    test.start(snapshot(devices))
    test.feed(snapshot(devices, 5))          # user unplugs the pad: nothing changes
    test.confirm_unplugged(now=10)
    assert test.state == test.CHECK_UNPLUG
    test.feed(snapshot(devices, 9))          # a scan from before the click proves nothing
    assert test.state == test.CHECK_UNPLUG
    test.feed(snapshot(devices, 11))         # a scan made after the click: still all there
    assert test.state == test.WAIT_REPLUG
    test.feed(snapshot(devices, 15))         # plugs it back in: still nothing
    result = test.finish()
    assert result.verdict == "power-only" and result.devices == []


def test_replug_finds_the_pad(db):
    nodes, usb, hids, ports = windows_tree()
    devices = ud.build_devices(nodes, usb, hids, ports, [], db)
    without_pad = [d for d in devices if d.name != "RGB Mouse Mat"]
    test = ud.ReplugTest()
    test.start(snapshot(devices))
    test.feed(snapshot(without_pad, 5))
    assert [d.name for d in test.removed.values()] == ["RGB Mouse Mat"]
    test.confirm_unplugged(now=10)
    test.feed(snapshot(without_pad, 11))
    assert test.state == test.WAIT_REPLUG and test.added == {} and test.returned == set()
    test.feed(snapshot(devices, 15))
    assert len(test.returned) == 1
    result = test.finish()
    assert result.verdict == "found" and result.best.name == "RGB Mouse Mat"
    assert len(result.devices) == 1


def test_replug_does_not_depend_on_click_timing(db):
    """Clicking "unplugged" before the scanner has noticed must not hide the pad."""
    nodes, usb, hids, ports = windows_tree()
    devices = ud.build_devices(nodes, usb, hids, ports, [], db)
    without_pad = [d for d in devices if d.name != "RGB Mouse Mat"]
    test = ud.ReplugTest()
    test.start(snapshot(devices))
    test.confirm_unplugged(now=10)           # clicked straight away; no scan has seen it yet
    test.feed(snapshot(without_pad, 11))     # the forced scan after the click notices
    assert test.state == test.WAIT_REPLUG
    test.feed(snapshot(devices, 15))
    assert test.finish().best.name == "RGB Mouse Mat"

    # Even if the pad is plugged back in too late to be seen again, it still counts as found.
    late = ud.ReplugTest()
    late.start(snapshot(devices))
    late.confirm_unplugged(now=10)
    late.feed(snapshot(without_pad, 11))
    assert late.finish().verdict == "found"


def test_replug_into_another_port_is_one_device(db):
    nodes, usb, hids, ports = windows_tree()
    devices = ud.build_devices(nodes, usb, hids, ports, [], db)
    pad = next(d for d in devices if d.name == "RGB Mouse Mat")
    without_pad = [d for d in devices if d is not pad]
    import dataclasses
    moved = dataclasses.replace(pad, key=pad.key + "-OTHER-PORT")
    test = ud.ReplugTest()
    test.start(snapshot(devices))
    test.confirm_unplugged(now=10)
    test.feed(snapshot(without_pad, 11))
    test.feed(snapshot(without_pad + [moved], 15))
    result = test.finish()
    assert [d.name for d in result.devices] == ["RGB Mouse Mat"] and len(test.added) == 1


def test_replug_ignores_bluetooth_and_prefers_non_hub(db):
    nodes, usb, hids, ports = windows_tree()
    devices = ud.build_devices(nodes, usb, hids, ports, [], db)
    # Unplugging a hub takes the board behind it along.
    remaining = [d for d in devices if d.name not in ("Generic USB Hub", "Pico", "MX Master")]
    test = ud.ReplugTest()
    test.start(snapshot(devices))
    test.feed(snapshot(remaining, 5))
    assert "MX Master" not in [d.name for d in test.removed.values()]
    test.confirm_unplugged(now=10)
    result = test.finish()
    assert [d.name for d in result.devices] == ["Pico"]


def test_hid_path_to_instance_id():
    h = ud.HidInterface(hid_path("HID\\VID_1234&PID_5678\\8&44444444&0&0000"), 0x1234, 0x5678, 1, 2)
    assert h.instance_id == "HID\\VID_1234&PID_5678\\8&44444444&0&0000"
    assert ud.HidInterface(b"/dev/hidraw0", 1, 2, 1, 2).instance_id == ""


def test_real_scan_runs_on_this_machine(db):
    """Whatever this machine has (possibly nothing), a real scan must not fail."""
    snap = ud.full_scan(db)
    assert isinstance(snap.devices, list)
    ud.quick_signature()


# ---------------------------------------------------------------------------
# The automatic search
# ---------------------------------------------------------------------------

def scanned(db, drop=(), extra=()):
    """The Windows tree as one scan, without the named devices and with any extra ones."""
    nodes, usb, hids, ports = windows_tree()
    devices = [d for d in ud.build_devices(nodes, usb, hids, ports, [], db) if d.name not in drop]
    return ud.Snapshot(1.0, devices + list(extra), started=1.0)


def hid_device(db, name, vid, pid, usages, serial="S1"):
    """A device as build_devices would describe it, from (usage page, usage) pairs."""
    key = f"USB\\VID_{vid:04X}&PID_{pid:04X}\\{serial}"
    device = ud.DetectedDevice(key=key, bus="usb", name=name, vid=vid, pid=pid, serial=serial,
                               hid=[ud.HidInterface(f"path-{name}-{i}".encode(), vid, pid, page, usage)
                                    for i, (page, usage) in enumerate(usages)])
    device.kinds = ud._kinds(device)
    ud._assess(device, db)
    return device


def test_search_picks_a_device_that_can_only_be_lighting(db):
    found = ud.auto_find(scanned(db))
    assert found.verdict == "found" and found.pick.name == "RGB Mouse Mat"
    assert [d.name for d in found.usable] == ["RGB Mouse Mat", "Pico"]   # the board is offered too
    assert [d.name for d in found.others] == ["USB Receiver", "MX Master"]
    assert "Generic USB Hub" not in [d.name for d in found.others]       # a hub is not a candidate
    assert found.looked_at == 4


def test_search_offers_but_never_picks_a_board_or_a_keyboard(db):
    """A controller board, and a keyboard that has lights, are choices and not automatic."""
    board_only = ud.auto_find(scanned(db, drop=["RGB Mouse Mat"]))
    assert board_only.verdict == "choose" and board_only.pick is None
    assert [d.name for d in board_only.usable] == ["Pico"]

    keyboard = hid_device(db, "Glow Keyboard", 0x1111, 0x2222, [(0x01, 0x06), (0x59, 0x01)])
    assert keyboard.support == "supported" and keyboard.protected
    lit_keyboard = ud.auto_find(scanned(db, drop=["RGB Mouse Mat", "Pico"], extra=[keyboard]))
    assert lit_keyboard.verdict == "choose" and lit_keyboard.pick is None
    assert lit_keyboard.usable == [keyboard]


def test_search_does_not_guess_between_two_lighting_devices(db):
    strip = hid_device(db, "Desk Light Bar", 0x3333, 0x4444, [(0x59, 0x01)])
    other = hid_device(db, "Shelf Light", 0x3333, 0x5555, [(0x59, 0x01)])
    two = ud.auto_find(scanned(db, drop=["RGB Mouse Mat"], extra=[strip, other]))
    assert two.verdict == "choose" and two.pick is None
    # ...unless exactly one of them calls itself a mouse pad.
    named = ud.auto_find(scanned(db, extra=[strip]))
    assert named.pick.name == "RGB Mouse Mat" and named.usable[0].name == "RGB Mouse Mat"


def test_search_leaves_alone_a_device_the_user_stopped_using(db):
    snapshot = scanned(db)
    pad = snapshot.find_match("usb:1234:5678:A1B2C3D4")
    assert pad is not None and pad.name == "RGB Mouse Mat"
    skipped = ud.auto_find(snapshot, skip=[pad.match_id])
    assert skipped.pick is None and skipped.verdict == "choose" and pad in skipped.usable


def test_search_says_not_seen_when_nothing_could_be_the_pad(db):
    """The usual case for a power-only pad: only unrelated devices answer."""
    found = ud.auto_find(scanned(db, drop=["RGB Mouse Mat", "Pico"]))
    assert found.verdict == "not-seen" and found.pick is None
    assert found.usable == [] and found.possible == []
    assert [d.name for d in found.others] == ["USB Receiver", "MX Master"]
    # The receiver has a vendor interface, but it is a keyboard: it is not offered as the pad.
    assert ud.auto_find(ud.Snapshot(1.0, [])).verdict == "not-seen"


def test_search_points_out_devices_that_may_be_the_pad_but_cannot_be_controlled(db):
    private = hid_device(db, "USB Device", 0x0C45, 0x7777, [(0xFF00, 0x01)])
    assert private.support == "unknown-protocol" and not private.protected
    named = hid_device(db, "Gaming Mouse Pad", 0x0C45, 0x8888, [(0x01, 0x06)])     # says keyboard
    silent = ud.DetectedDevice(key="USB\\VID_0000&PID_0002\\5&1&0&3", bus="usb", vid=0, pid=2,
                               name="Unknown USB Device (Device Descriptor Request Failed)")
    ud._assess(silent, db)
    built_in = hid_device(db, "Laptop RGB Lighting", 0x0B05, 0x1999, [(0xFF31, 0x76)])
    built_in.built_in = True
    found = ud.auto_find(scanned(db, drop=["RGB Mouse Mat", "Pico"],
                                 extra=[private, silent, named, built_in]))
    assert found.verdict == "possible" and found.pick is None and found.usable == []
    assert [d.name for d in found.possible] == [named.name, private.name, silent.name]
    assert built_in not in found.possible + found.others       # part of the computer itself
    for device in found.possible:
        assert device.support not in ("supported", "candidate")
