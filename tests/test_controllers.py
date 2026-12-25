"""Add-on controller board (host driver + firmware) and WLED packet building."""
import os

import pytest

import external_controller as ec
import network_lighting as nl
from usb_communication import SerialTransport, TransportError


class Loopback:
    """Hands each line straight to the firmware's command handler."""

    def __init__(self, controller):
        self.controller = controller
        self.sent: list[str] = []

    def drain(self, *a, **k):
        pass

    def request(self, line, timeout=1.0, accept=None):
        self.sent.append(line)
        return self.controller.handle(line)


def test_unconfigured_board_keeps_outputs_off(firmware):
    board = firmware.Controller(bytearray(64))
    assert board.hello() == "OK MPRGB fw=1 type=none count=0 order=GRB limit=400 maxleds=300 maxfps=30"
    assert board.handle("F ff0000").startswith("ERR")
    assert firmware.recorder.neopixel == [] and firmware.recorder.pwm == {}


def test_host_and_firmware_agree_addressable(firmware):
    nvm = bytearray(64)
    host = ec.ExternalController(Loopback(firmware.Controller(nvm)))
    assert host.handshake().configured is False
    with pytest.raises(ec.ControllerError):
        host.show([(1, 2, 3)])
    info = host.configure("ws2812", 4, "GRB")
    assert (info.led_type, info.count, info.zones, info.limit_ma) == ("ws2812", 4, 4, 400)
    host.show([(255, 0, 0), (0, 255, 0), (0, 0, 255), (10, 20, 30)])
    # WS2812 wants green first.
    assert firmware.recorder.neopixel[-1] == bytes([0, 255, 0, 255, 0, 0, 0, 0, 255, 20, 10, 30])
    with pytest.raises(ValueError):
        host.show([(1, 2, 3)])                 # wrong number of LEDs never leaves the host
    host.set_boot_color((5, 6, 7))
    # Settings survive a power cycle: a new controller reads them back and shows the boot colour.
    firmware.recorder.neopixel.clear()
    reborn = firmware.Controller(nvm)
    assert (reborn.led_type, reborn.count, reborn.boot) == ("ws2812", 4, (5, 6, 7))
    assert firmware.recorder.neopixel[-1] == bytes([6, 5, 7] * 4)


def test_firmware_enforces_usb_current_limit(firmware):
    board = firmware.Controller(bytearray(64))
    assert board.handle("CFG ws2812 60 RGB").startswith("OK")
    board.handle("F " + "ff" * 180)            # 60 LEDs full white would be ~3.6 A
    out = firmware.recorder.neopixel[-1]
    drawn = sum(out) * firmware.MA_PER_CHANNEL / 255 + 60 * firmware.IDLE_MA_PER_LED
    assert drawn <= firmware.CURRENT_LIMIT_MA and max(out) < 40
    board.handle("F " + "050505" * 60)         # a dim frame passes through untouched
    assert firmware.recorder.neopixel[-1] == bytes([5]) * 180


def test_non_addressable_rgb(firmware):
    host = ec.ExternalController(Loopback(firmware.Controller(bytearray(64))))
    host.handshake()
    info = host.configure("pwm", 99, "GRB")    # count is meaningless for one zone
    assert info.zones == 1
    host.show([(255, 128, 0)])
    pwm = firmware.recorder.pwm
    assert (pwm["GP2"].duty_cycle, pwm["GP3"].duty_cycle, pwm["GP4"].duty_cycle) == (65535, 32896, 0)
    host.off()
    assert pwm["GP2"].duty_cycle == 0


def test_firmware_rejects_bad_input(firmware):
    board = firmware.Controller(bytearray(64))
    assert board.handle("CFG ws2812 9999 GRB") == "ERR count out of range"
    assert board.handle("CFG laser 3 GRB") == "ERR unknown type or order"
    assert board.handle("HELLO") == "ERR unknown command"
    board.handle("CFG ws2812 2 GRB")
    assert board.handle("F zz").startswith("ERR")
    assert board.handle("F ff").startswith("ERR")
    assert board.handle("BOOT 1 2 999") == "ERR colour out of range"
    assert board.handle("") is None


def test_parse_hello_rejects_strangers():
    with pytest.raises(ec.ControllerError):
        ec.parse_hello("Adafruit CircuitPython 9.2.1 on 2025-01-01; Raspberry Pi Pico with rp2040")
    with pytest.raises(ec.ControllerError):
        ec.parse_hello("OK MPRGB fw=1 type=plasma count=3 order=GRB")
    with pytest.raises(ec.ControllerError):
        ec.parse_hello("OK MPRGB fw=x")


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="needs a pseudo-terminal")
def test_real_serial_transport_end_to_end(firmware, pty_board):
    """The real serial code talks to the firmware through an OS serial device (a pty)."""
    transport = SerialTransport(pty_board.port)
    transport.open()
    try:
        host = ec.ExternalController(transport)
        assert host.handshake().firmware == 1
        host.configure("ws2812", 3, "RGB")
        host.show([(1, 2, 3), (4, 5, 6), (7, 8, 9)])
        assert firmware.recorder.neopixel[-1] == bytes(range(1, 10))
    finally:
        transport.close()


def test_serial_request_times_out_when_nothing_answers():
    master, slave = os.openpty()
    transport = SerialTransport(os.ttyname(slave))
    transport.open()
    try:
        with pytest.raises(TransportError):
            ec.ExternalController(transport).handshake(timeout=0.4)
    finally:
        transport.close()
        os.close(master)
        os.close(slave)


# -- WLED -----------------------------------------------------------------------

def test_mdns_query_bytes():
    q = nl.mdns_query()
    assert q[:12] == bytes([0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0])
    assert q[12:] == b"\x05_wled\x04_tcp\x05local\x00" + bytes([0, 12, 0x80, 0x01])


def test_realtime_packets_follow_wled_docs():
    frame = [(1, 2, 3), (4, 5, 6)]
    assert nl.realtime_packets(frame) == [bytes([2, 2, 1, 2, 3, 4, 5, 6])]       # DRGB
    big = [(i % 256, 0, 0) for i in range(600)]
    packets = nl.realtime_packets(big)
    assert len(packets) == 2
    assert packets[0][:4] == bytes([4, 2, 0, 0]) and len(packets[0]) == 4 + 489 * 3   # DNRGB
    assert packets[1][:4] == bytes([4, 2, 489 >> 8, 489 & 0xFF])
    assert len(packets[1]) == 4 + (600 - 489) * 3


def test_solid_state_json():
    assert nl.solid_state((9, 8, 7)) == {
        "on": True, "bri": 255, "seg": [{"id": 0, "on": True, "fx": 0, "col": [[9, 8, 7]]}]}


@pytest.mark.parametrize("host,ok", [("192.168.1.20", True), ("wled-desk.local", True),
                                     ("", False), ("a b", False), ("x/y", False),
                                     ("user@host", False), ("..", False)])
def test_host_validation(host, ok):
    assert nl.valid_host(host) is ok


def test_probe_only_accepts_wled(monkeypatch):
    replies = {"/json/info": {"brand": "WLED", "ver": "0.15.0", "name": "Pad", "mac": "aabbcc",
                              "udpport": 21324, "leds": {"count": 30}}}
    monkeypatch.setattr(nl, "_http_json", lambda host, path, payload=None, timeout=2.0: replies[path])
    info = nl.probe("192.168.1.20")
    assert (info.name, info.led_count, info.key) == ("Pad", 30, "wled:aabbcc")
    replies["/json/info"] = {"brand": "SomethingElse"}
    assert nl.probe("192.168.1.20") is None
    replies["/json/info"] = ["not", "a", "dict"]
    assert nl.probe("192.168.1.20") is None


def test_discovery_runs_without_a_network():
    assert isinstance(nl.discover_hosts(timeout=0.3), list)
