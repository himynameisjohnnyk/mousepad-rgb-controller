"""Add-on controller board (host driver + firmware) and WLED packet building."""
import os

import pytest

import time

import effects as fx
import external_controller as ec
import network_lighting as nl
from effects import LightingState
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
    board = firmware.Controller(bytearray(4096))
    assert board.hello() == ("OK MPRGB fw=2 type=none count=0 order=GRB limit=400 maxleds=300 maxfps=30 "
                             "fx=static,breathing,pulse,rainbow,wave,transition,sequence,gradient,"
                             "fade,flow,pattern")
    assert board.handle("F ff0000").startswith("ERR")
    # A look can be described to it, but nothing is driven until it knows what is wired up.
    for line in ("COLOR 255 0 0", "BRIGHT 100", "EFFECT rainbow"):
        assert board.handle(line, now_ns=0) == "OK"
    assert board.tick(now_ns=10**9) is False
    assert board.handle("PATTERN ff0000") == "ERR not configured"
    assert board.handle("SAVE") == "ERR not configured"
    assert "mode=unset" in board.status()
    assert firmware.recorder.neopixel == [] and firmware.recorder.pwm == {}


def test_host_and_firmware_agree_addressable(firmware):
    nvm = bytearray(4096)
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
    assert (reborn.led_type, reborn.count, reborn.effect, reborn.color) == ("ws2812", 4, "static", (5, 6, 7))
    assert reborn.tick() is True                       # the first pass of its loop shows it
    assert firmware.recorder.neopixel[-1] == bytes([6, 5, 7] * 4)


def test_firmware_enforces_usb_current_limit(firmware):
    board = firmware.Controller(bytearray(4096))
    assert board.handle("CFG ws2812 60 RGB").startswith("OK")
    board.handle("F " + "ff" * 180)            # 60 LEDs full white would be ~3.6 A
    out = firmware.recorder.neopixel[-1]
    drawn = sum(out) * firmware.MA_PER_CHANNEL / 255 + 60 * firmware.IDLE_MA_PER_LED
    assert drawn <= firmware.CURRENT_LIMIT_MA and max(out) < 40
    board.handle("F " + "050505" * 60)         # a dim frame passes through untouched
    assert firmware.recorder.neopixel[-1] == bytes([5]) * 180


def test_non_addressable_rgb(firmware):
    host = ec.ExternalController(Loopback(firmware.Controller(bytearray(4096))))
    host.handshake()
    info = host.configure("pwm", 99, "GRB")    # count is meaningless for one zone
    assert info.zones == 1
    host.show([(255, 128, 0)])
    pwm = firmware.recorder.pwm
    assert (pwm["GP2"].duty_cycle, pwm["GP3"].duty_cycle, pwm["GP4"].duty_cycle) == (65535, 32896, 0)
    host.off()
    assert pwm["GP2"].duty_cycle == 0


def test_firmware_rejects_bad_input(firmware):
    board = firmware.Controller(bytearray(4096))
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
        info = host.handshake()
        assert info.firmware == 2 and info.runs_effects and "breathing" in info.effects
        host.configure("ws2812", 3, "RGB")
        host.show([(1, 2, 3), (4, 5, 6), (7, 8, 9)])
        assert firmware.recorder.neopixel[-1] == bytes(range(1, 10))
        assert host.status().mode == "host"            # the app's frame is what the board shows

        # Handing the board a look: it draws it by itself, and says so when asked.
        look = LightingState(effect="rainbow", brightness=40, speed=80)
        assert host.apply_look(look) is True
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and host.status().frames < 5:
            time.sleep(0.02)
        status = host.status()
        assert (status.mode, status.effect, status.brightness, status.speed) == ("board", "rainbow", 40, 80)
        assert status.frames >= 5 and status.dim_percent == 100
        frames = set(firmware.recorder.neopixel[-4:])
        assert len(frames) > 1 and all(len(set(f[i:i + 3] for i in (0, 3, 6))) == 1 for f in frames)
        host.save_look()
        assert pty_board.nvm[0] == firmware.NVM_MAGIC_2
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


# ---------------------------------------------------------------------------
# Effects run on the board itself (firmware 2)
# ---------------------------------------------------------------------------

T0 = 5_000_000_000                       # an arbitrary moment on the board's clock, in ns
SETTLED = 40_000_000                     # longer than the board waits after the last command


def looked(firmware, state, zones, led_type="ws2812", order="RGB"):
    """A configured board that has just been told to show `state`."""
    board = firmware.Controller(bytearray(4096), now_ns=T0)
    assert board.handle(f"CFG {led_type} {zones} {order}", now_ns=T0).startswith("OK")
    commands, _ = ec.look_commands(state, board.zones)
    for line in commands:
        assert board.handle(line, now_ns=T0) == "OK", line
    return board


def shown(firmware, zones):
    raw = firmware.recorder.neopixel[-1]
    return [tuple(raw[3 * i:3 * i + 3]) for i in range(zones)]


@pytest.mark.parametrize("effect", ["static", "breathing", "pulse", "rainbow", "wave", "transition",
                                    "sequence", "gradient", "fade", "flow", "zones"])
def test_board_draws_each_effect_the_way_the_preview_does(firmware, effect, monkeypatch):
    """The board's own renderer and the app's preview agree, colour for colour."""
    # This is about the colours; the USB budget (which dims bright frames) has its own test.
    monkeypatch.setattr(firmware, "CURRENT_LIMIT_MA", 10**6)
    colors = [(255, 0, 80), (20, 200, 40), (0, 60, 255), (250, 250, 10)]
    animated = fx.EFFECTS[effect].animated
    for zones in (1, 7, 24):
        for speed, brightness in ((1, 100), (50, 35), (100, 80)):
            state = LightingState(effect=effect, color=(200, 90, 30), colors=colors, speed=speed,
                                  brightness=brightness,
                                  zone_colors=[(i * 9 % 256, 255 - i * 7, i) for i in range(zones)])
            board = looked(firmware, state, zones)
            for n, elapsed_ms in enumerate((40, 137, 1000, 2900, 61300, 3_600_123)):
                drew = board.tick(now_ns=T0 + elapsed_ms * 1_000_000)
                assert drew is (animated or n == 0)            # a steady look is drawn once
                want = fx.render(state, elapsed_ms / 1000.0, zones)
                got = shown(firmware, zones)
                worst = max(abs(a - b) for g, w in zip(got, want) for a, b in zip(g, w))
                assert worst <= 1, (effect, zones, speed, elapsed_ms, got[:3], want[:3])
            assert board.dim == 100


def test_board_waits_for_the_whole_change_before_drawing(firmware):
    board = looked(firmware, LightingState(effect="static", color=(10, 20, 30)), 2)
    assert board.tick(now_ns=T0 + 10_000_000) is False        # still inside the settling time
    assert board.tick(now_ns=T0 + SETTLED) is True
    assert shown(firmware, 2) == [(10, 20, 30)] * 2
    assert board.tick(now_ns=T0 + SETTLED + 10**9) is False   # a steady colour is not redrawn
    # Two commands arrive one after the other; only the finished look is ever drawn.
    before = len(firmware.recorder.neopixel)
    assert board.handle("COLOR 200 0 0", now_ns=T0 + 2 * 10**9) == "OK"
    assert board.tick(now_ns=T0 + 2 * 10**9 + 5_000_000) is False
    assert board.handle("BRIGHT 50", now_ns=T0 + 2 * 10**9 + 6_000_000) == "OK"
    assert board.tick(now_ns=T0 + 2 * 10**9 + 20_000_000) is False
    assert board.tick(now_ns=T0 + 2 * 10**9 + 6_000_000 + SETTLED) is True
    assert firmware.recorder.neopixel[before:] == [bytes([100, 0, 0] * 2)]


def test_board_animates_at_its_frame_rate_and_stops_for_app_frames(firmware):
    board = looked(firmware, LightingState(effect="rainbow", speed=100), 3)
    drawn = sum(board.tick(now_ns=T0 + SETTLED + ms * 1_000_000) for ms in range(0, 1000, 5))
    assert 28 <= drawn <= 31                                   # 30 frames a second, not 200
    assert len(set(firmware.recorder.neopixel)) > 20
    assert board.handle("F 010203040506070809") == "OK"       # the app takes over with a frame
    assert "mode=host" in board.status()
    assert board.tick(now_ns=T0 + 3 * 10**9) is False
    assert firmware.recorder.neopixel[-1] == bytes(range(1, 10))
    assert board.handle("EFFECT rainbow", now_ns=T0 + 4 * 10**9) == "OK"       # and hands back
    assert board.tick(now_ns=T0 + 4 * 10**9 + SETTLED) is True and "mode=board" in board.status()
    assert board.handle("OFF") == "OK" and firmware.recorder.neopixel[-1] == bytes(9)
    assert board.tick(now_ns=T0 + 5 * 10**9) is False and "mode=off" in board.status()


def test_board_keeps_its_own_effects_inside_the_usb_budget(firmware):
    state = LightingState(effect="wave", brightness=100)
    board = looked(firmware, state, 60)
    for ms in (40, 500, 1234):
        board.tick(now_ns=T0 + ms * 1_000_000)
        out = firmware.recorder.neopixel[-1]
        drawn = sum(out) * firmware.MA_PER_CHANNEL / 255 + 60 * firmware.IDLE_MA_PER_LED
        assert drawn <= firmware.CURRENT_LIMIT_MA
        assert board.dim < 30 and abs(board.ma - drawn) <= 2 * 60 * firmware.MA_PER_CHANNEL / 255 + 1
    board.handle("EFFECT static", now_ns=T0)
    board.handle("COLOR 255 255 255", now_ns=T0)
    board.tick(now_ns=T0 + SETTLED)
    assert set(firmware.recorder.neopixel[-1]) == {24}         # 340 mA shared by 180 channels
    status = ec.parse_status(board.status(now_ns=T0 + 7 * 10**9))
    assert (status.mode, status.dim_percent, status.uptime_s) == ("board", 9, 7)
    assert 390 <= status.current_ma <= 400


def test_board_remembers_a_saved_look_through_a_power_cut(firmware):
    nvm = bytearray(4096)
    state = LightingState(effect="fade", color=(1, 2, 3), brightness=70, speed=33,
                          colors=[(255, 0, 0), (0, 255, 0), (0, 0, 255)])
    board = firmware.Controller(nvm, now_ns=T0)
    board.handle("CFG ws2812 5 GRB", now_ns=T0)
    for line in ec.look_commands(state, 5)[0]:
        board.handle(line, now_ns=T0)
    unsaved = firmware.Controller(nvm, now_ns=T0)              # power lost before SAVE
    assert (unsaved.count, unsaved.effect, unsaved.color) == (5, "static", (0, 0, 0))
    assert board.handle("SAVE") == "OK"
    written = bytes(nvm)
    assert board.handle("SAVE") == "OK" and bytes(nvm) == written      # nothing rewritten needlessly
    reborn = firmware.Controller(nvm, now_ns=T0)
    assert (reborn.effect, reborn.bright, reborn.speed, reborn.color) == ("fade", 70, 33, (1, 2, 3))
    assert reborn.colors == state.colors and reborn.mode == "board"
    reborn.tick(now_ns=T0 + 400_000_000)
    want = fx.render(state, 0.4, 5)
    assert [(r, g, b) for g, r, b in shown(firmware, 5)] == want       # green-first wiring

    # A per-LED pattern is not kept; the board comes back with the main colour instead.
    board.handle("PATTERN " + "0a0b0c" * 5, now_ns=T0)
    assert board.effect == "pattern" and board.handle("SAVE") == "OK"
    assert firmware.Controller(nvm, now_ns=T0).effect == "static"
    # Memory written by firmware 1 (set-up and a steady colour) is still understood.
    old = bytearray(4096)
    old[0:9] = bytes([0xA5, 1, 4, 0, 0, 5, 6, 7, 0])
    upgraded = firmware.Controller(old, now_ns=T0)
    assert (upgraded.led_type, upgraded.count, upgraded.effect, upgraded.color) == ("ws2812", 4, "static", (5, 6, 7))
    assert firmware.Controller(bytearray(b"\xff" * 4096)).led_type == "none"   # blank flash


def test_board_runs_looks_on_non_addressable_rgb(firmware):
    board = looked(firmware, LightingState(effect="breathing", color=(255, 128, 0), speed=1), 1, "pwm")
    pwm = firmware.recorder.pwm
    board.tick(now_ns=T0 + 6_000_000_000)                      # mid-cycle: full brightness
    assert (pwm["GP2"].duty_cycle, pwm["GP3"].duty_cycle, pwm["GP4"].duty_cycle) == (65535, 32896, 0)
    board.tick(now_ns=T0 + 12_000_000_000)                     # end of the cycle: nearly dark
    assert 0 < pwm["GP2"].duty_cycle < 3000
    assert board.handle("PATTERN 102030", now_ns=T0) == "OK"   # its one zone can take a pattern too
    board.tick(now_ns=T0 + 13 * 10**9)
    assert pwm["GP4"].duty_cycle == 0x30 * 257
    assert "ma=0" in board.status() and "dim=100" in board.status()


def test_board_rejects_bad_look_commands(firmware):
    board = firmware.Controller(bytearray(4096))
    board.handle("CFG ws2812 2 GRB")
    assert board.handle("COLOR 1 2 256") == "ERR colour out of range"
    assert board.handle("COLOR 1 2").startswith("ERR")
    assert board.handle("BRIGHT 101") == "ERR brightness is 0 to 100"
    assert board.handle("SPEED 0") == "ERR speed is 1 to 100"
    assert board.handle("EFFECT disco") == "ERR unknown effect"
    assert board.handle("EFFECT pattern") == "ERR send PATTERN first"
    assert board.handle("COLORS ff00").startswith("ERR")
    assert board.handle("COLORS " + ",".join(["010203"] * 17)).startswith("ERR")
    assert board.handle("PATTERN 010203") == "ERR expected 6 bytes"
    assert board.effect == "static" and board.colors == [(0, 0, 0)]    # nothing half-applied


def test_only_what_changed_is_sent_to_the_board():
    state = LightingState(effect="breathing", color=(1, 2, 3), brightness=80, speed=40,
                          colors=[(255, 0, 0), (0, 0, 255)])
    first, sent = ec.look_commands(state, 4)
    assert first == ["COLOR 1 2 3", "COLORS ff0000,0000ff", "BRIGHT 80", "SPEED 40", "EFFECT breathing"]
    assert ec.look_commands(state, 4, sent)[0] == []
    state.brightness = 30
    again, sent = ec.look_commands(state, 4, sent)
    assert again == ["BRIGHT 30"]                              # dragging a slider: one command
    state.effect, state.zone_colors = "zones", [(9, 9, 9)]
    to_pattern, sent = ec.look_commands(state, 3, sent)
    assert to_pattern == ["PATTERN 090909010203010203"]        # unset zones take the main colour
    state.effect = "breathing"
    back, sent = ec.look_commands(state, 3, sent)
    assert back == ["EFFECT breathing"]                        # said again: PATTERN replaced it


def test_an_older_board_is_sent_frames_instead(firmware):
    """A board that does not list effects it can run is never sent the newer commands."""
    board = firmware.Controller(bytearray(4096))
    link = Loopback(board)
    host = ec.ExternalController(link)
    host.handshake()
    host.configure("ws2812", 2, "RGB")
    host.info.firmware, host.info.effects = 1, ()
    link.sent.clear()
    assert host.apply_look(LightingState(effect="rainbow")) is False and link.sent == []
    with pytest.raises(ec.ControllerError):
        ec.parse_status("OK")


def test_wiring_diagrams_draw_both_designs(qapp):
    from widgets import WiringDiagram
    pictures = []
    for key in ("addressable", "rgb"):
        diagram = WiringDiagram(key)
        diagram.resize(1000, 450)
        image = diagram.grab().toImage()
        colours = {image.pixelColor(x, y).name() for x in range(0, 1000, 7) for y in range(0, 450, 5)}
        assert len(colours) > 8                                # boxes, wires and labels, not a blank
        pictures.append(image)
    assert pictures[0] != pictures[1]
    assert WiringDiagram("rgb").heightForWidth(1000) == 450
