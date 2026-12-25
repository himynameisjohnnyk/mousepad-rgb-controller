import pytest

import hid_controller as hc
import hid_descriptor as hd
from conftest import ReferenceLampArray


def test_reference_descriptor_layout(reference_descriptor):
    d = reference_descriptor
    assert d.uses_report_ids
    assert d.application_collections == [hc.LAMP_ARRAY]
    # Sizes published in the header of Microsoft's descriptor.
    sizes = {rid: d.reports[("feature", rid)].byte_length for rid in range(1, 7)}
    assert sizes == {1: 22, 2: 2, 3: 28, 4: 50, 5: 9, 6: 1}
    assert d.max_report_bytes("feature") == 51
    assert d.max_report_bytes("output") == 0


def test_reports_found_by_usage(reference_descriptor):
    d = reference_descriptor
    assert d.report_for_collection(hc.ATTRIBUTES_REPORT).report_id == 1
    assert d.report_for_collection(hc.ATTRIBUTES_REQUEST).report_id == 2
    assert d.report_for_collection(hc.ATTRIBUTES_RESPONSE).report_id == 3
    assert d.report_for_collection(hc.MULTI_UPDATE).report_id == 4
    assert d.report_for_collection(hc.RANGE_UPDATE).report_id == 5
    assert d.report_for_collection(hc.CONTROL_REPORT).report_id == 6
    multi = d.report_for_collection(hc.MULTI_UPDATE)
    assert len(multi.elements(hc.LAMP_ID)) == 8          # one usage repeated 8 times
    assert len(multi.elements(hc.RED_CHANNEL)) == 8
    assert [e.bit_offset // 8 for e in multi.elements(hc.RED_CHANNEL)][:3] == [18, 22, 26]


def test_check_descriptor_rejects_non_lighting():
    keyboard = bytes.fromhex("05010906a101050719e029e71500250175019508810295017508810195067508150025650507190029658100c0")
    ok, reasons = hc.check_descriptor(hd.parse(keyboard))
    assert not ok and "LampArray" in reasons[0]


def test_read_info(reference_descriptor, reference_device):
    dev = hc.LampArrayDevice(reference_device, reference_descriptor)
    info = dev.read_info()
    assert info.lamp_count == 20
    assert info.kind == 4 and "mouse pad" in info.kind_name
    assert info.min_update_interval_us == 33000
    assert [lamp.lamp_id for lamp in info.lamps] == list(range(20))
    assert info.lamps[3].x_um == 30000
    assert info.lamps[0].red_levels == 255 and info.lamps[0].intensity_levels == 1
    assert info.programmable_count == 20
    # The only thing written while reading was the lamp-selection request.
    assert reference_device.log == [bytes([2, 0, 0])]


def test_set_all_uses_range_update(reference_descriptor, reference_device):
    dev = hc.LampArrayDevice(reference_device, reference_descriptor)
    dev.read_info()
    reference_device.log.clear()
    dev.set_autonomous(False)
    dev.set_all((255, 128, 0))
    assert reference_device.log == [
        bytes([6, 0]),
        bytes([5, 1, 0, 0, 19, 0, 255, 128, 0, 1]),   # flags, start, end, R, G, B, intensity
    ]
    assert reference_device.shown == [(255, 128, 0, 1)] * 20


def test_updates_ignored_while_autonomous(reference_descriptor, reference_device):
    dev = hc.LampArrayDevice(reference_device, reference_descriptor)
    dev.read_info()
    dev.set_all((10, 20, 30))          # device still in autonomous mode
    assert reference_device.shown == [(0, 0, 0, 0)] * 20


def test_per_lamp_update_batches(reference_descriptor, reference_device):
    dev = hc.LampArrayDevice(reference_device, reference_descriptor)
    dev.read_info()
    dev.set_autonomous(False)
    reference_device.log.clear()
    colors = [(i, 2 * i, 255 - i) for i in range(20)]
    dev.set_lamps(colors)
    reports = reference_device.log
    assert len(reports) == 3                       # 8 + 8 + 4 lamps
    assert all(len(r) == 51 and r[0] == 4 for r in reports)
    assert [r[1] for r in reports] == [8, 8, 4]    # LampCount
    assert [r[2] for r in reports] == [0, 0, 1]    # only the last one completes the update
    assert reference_device.shown == [(r, g, b, 1) for r, g, b in colors]


def test_lamp_count_mismatch_rejected(reference_descriptor, reference_device):
    dev = hc.LampArrayDevice(reference_device, reference_descriptor)
    dev.read_info()
    with pytest.raises(ValueError):
        dev.set_lamps([(1, 2, 3)] * 5)


def test_implausible_lamp_count_rejected(reference_descriptor):
    dev = hc.LampArrayDevice(ReferenceLampArray(lamp_count=0), reference_descriptor)
    with pytest.raises(hc.LampArrayError):
        dev.read_info()


def test_wrong_report_id_in_reply_rejected(reference_descriptor, reference_device):
    reference_device.get_feature_report = lambda rid, length: bytes([9]).ljust(length, b"\0")
    dev = hc.LampArrayDevice(reference_device, reference_descriptor)
    with pytest.raises(hc.LampArrayError):
        dev.read_info()


def test_level_scaling():
    assert hc._scale(255, 255, 255) == 255
    assert hc._scale(128, 255, 255) == 128
    assert hc._scale(255, 1, 255) == 1
    assert hc._scale(255, 15, 15) == 15
    assert hc._scale(128, 15, 15) == 8
    assert hc._scale(200, 0, 255) == 0
    assert hc._scale(255, 1023, 255) == 255     # never exceeds the field's logical maximum


def test_bit_packing_roundtrip():
    payload = bytearray(4)
    hd.write_bits(payload, 3, 10, 0x2AB)
    assert hd.read_bits(bytes(payload), 3, 10) == 0x2AB
    hd.write_bits(payload, 13, 5, 0x1F)
    assert hd.read_bits(bytes(payload), 3, 10) == 0x2AB
    assert hd.read_bits(bytes(payload), 13, 5) == 0x1F


def test_parser_handles_usage_ranges_and_signed_values():
    # Mouse: buttons 1-3 via usage range, X/Y with signed logical range.
    mouse = bytes.fromhex(
        "05010902a1010901a100050919012903150025019503750181029501750581010501"
        "093009311581257f750895028106c0c0")
    d = hd.parse(mouse)
    rep = d.reports[("input", 0)]
    assert not d.uses_report_ids and rep.byte_length == 3
    assert rep.fields[0].usages == (0x00090001, 0x00090002, 0x00090003)
    assert rep.fields[2].logical_min == -127 and rep.fields[2].logical_max == 127
    buf = hd.ReportBuffer(rep, bytes([0, 0b101, 0xFB, 0x05]))
    assert buf.get(0x00090001) == 1 and buf.get(0x00090002) == 0
    assert buf.get(0x00010030) == -5 and buf.get(0x00010031) == 5


@pytest.mark.parametrize("bad", ["a101", "c0", "0501ff", "b4b4c0"])
def test_malformed_descriptors_raise(bad):
    with pytest.raises(hd.DescriptorError):
        hd.parse(bytes.fromhex(bad))
