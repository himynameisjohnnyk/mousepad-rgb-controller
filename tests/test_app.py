"""Profiles, the device database, verification, and the whole app driving the real
firmware through a real OS serial device."""
import os
import random
import time

import pytest

import diagnostics
import effects
import usb_detection as ud
from device_database import FEATURES, DeviceDatabase
from effects import LightingState
from profiles import ProfileError, ProfileStore


def test_profiles_save_load_rename_delete_and_survive_restart(tmp_path):
    path = tmp_path / "profiles.json"
    store = ProfileStore(path)
    red = LightingState(effect="breathing", color=(255, 0, 0), brightness=60, speed=20)
    store.save("Red breathe", red)
    with pytest.raises(ProfileError):
        store.save("red BREATHE", red)                    # same name, different capitals
    store.save("red BREATHE", LightingState(color=(1, 2, 3)), overwrite=True)
    with pytest.raises(ProfileError):
        store.save("   ", red)
    store.save("Night", LightingState(brightness=10))
    store.rename("Night", "Late night")
    with pytest.raises(ProfileError):
        store.rename("Late night", "Red breathe")
    store.remember(red, "Late night", "usb:1234:5678:", applied=True)

    again = ProfileStore(path)                            # a new program start
    assert sorted(n.lower() for n in again.names()) == ["late night", "red breathe"]
    assert again.get("Red Breathe").state.color == (1, 2, 3)
    assert again.last.state == red and again.last.profile == "Late night" and again.last.applied
    again.delete("Late night")
    assert not again.exists("Late night")
    assert ProfileStore(path).last.profile is None        # the deleted profile is not remembered


def test_profiles_ignore_a_damaged_file(tmp_path):
    path = tmp_path / "profiles.json"
    path.write_text("{ this is not json")
    store = ProfileStore(path)
    assert store.names() == [] and store.last is None
    store.save("A", LightingState())
    assert ProfileStore(path).names() == ["A"]


def test_database_keeps_software_and_physical_results_apart(tmp_path):
    db = DeviceDatabase(local=tmp_path / "devices_local.json")
    assert db._devices == []          # no product is listed as supported before it is verified
    key = "usb:2E8A:000A:E66"
    db.describe_device(key, "Pico", "mprgb-serial")
    db.set_software(key, "color", True, "accepted")
    assert db.feature(key, "color")["software"] == "pass"
    # The device accepting a command proves nothing about the LEDs.
    assert db.physically_verified(key) is False
    assert dict((r[0], r[2]) for r in db.summary(key))["Colour changes"] == "unverified"
    db.set_physical(key, "color", True, "seen")
    assert db.physically_verified(key) is True
    # Another software pass keeps what the person saw; the result survives a restart.
    db.set_software(key, "color", True, "accepted again")
    assert DeviceDatabase(local=tmp_path / "devices_local.json").physically_verified(key)
    # A later failure withdraws the old confirmation instead of leaving it standing.
    db.set_software(key, "color", False, "write failed")
    row = db.feature(key, "color")
    assert (row["software"], row["physical"]) == ("fail", "unverified")
    with pytest.raises(ValueError):
        db.set_physical(key, "detection", True)           # not something eyes can confirm
    labels = [r[0] for r in db.summary(key)]
    assert labels == [label for _k, label, _p in FEATURES]
    assert db.vendor_name(0x2E8A) == "Raspberry Pi" and db.is_controller_board_vendor(0x239A)
    assert db.protocol("hid-lamparray") is not None and db.protocol("nonsense") is None


def test_colour_challenge_only_passes_on_correct_answers():
    c = diagnostics.ColorChallenge(rng=random.Random(4))
    assert len({name for name, _ in c.sequence}) == 3
    while not c.finished:
        c.answer(c.current()[0])
    assert c.passed

    wrong = diagnostics.ColorChallenge(rng=random.Random(4))
    wrong.answer(wrong.current()[0])
    wrong.answer(diagnostics.NO_CHANGE)
    wrong.answer(wrong.current()[0])
    assert wrong.finished and not wrong.passed
    assert "saw The lights did not change" in wrong.summary()


# -- the whole application against the real firmware ------------------------------------

def board_device(port: str, db) -> ud.DetectedDevice:
    device = ud.DetectedDevice(
        key="USB\\VID_2E8A&PID_000A\\E660TEST", bus="usb", name="Pico", manufacturer="Raspberry Pi",
        vid=0x2E8A, pid=0x000A, serial="E660TEST",
        ports=[ud.SerialPortInfo(device=port, vid=0x2E8A, pid=0x000A, serial="E660TEST")])
    device.kinds = ud._kinds(device)
    ud._assess(device, db)
    return device


@pytest.fixture
def core(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("MOUSEPADRGB_DATA", str(tmp_path))
    from app_core import AppCore
    core = AppCore()
    core.engine.start()            # the engine runs; the scanner is fed by the test instead
    yield core
    core.shutdown()


def test_app_drives_the_board_end_to_end(core, pty_board, pump, tmp_path):
    fw = pty_board.firmware
    device = board_device(pty_board.port, core.db)
    assert (device.support, device.protocol) == ("candidate", "mprgb-serial")
    notices = []
    core.notification.connect(lambda title, text: notices.append(title))

    core._on_snapshot(ud.Snapshot(time.time(), [device]))
    assert core.status.state == "idle"                    # nothing is used until it is chosen
    core.choose_device(device)
    assert pump(lambda: core.status.state == "needs-setup")
    assert fw.recorder.neopixel == []                     # an unconfigured board drives nothing

    core.engine.configure_controller("ws2812", 8, "GRB")
    assert pump(lambda: core.status.state == "connected" and core.status.frames_sent > 0)
    assert core.zones == 8
    assert fw.recorder.neopixel[-1] == bytes([170, 0, 255] * 8)      # default colour, green first

    core.update_state(color=(255, 0, 0), brightness=50)
    expected = effects.render(core.state, 0, 8)
    wire = b"".join(bytes([g, r, b]) for r, g, b in expected)
    assert pump(lambda: fw.recorder.neopixel[-1] == wire)
    assert 100 < expected[0][0] < 200 and expected[0][1:] == (0, 0)

    # A full-white request for 8 LEDs stays inside the USB budget (dimmed by host and firmware).
    core.update_state(effect="static", color=(255, 255, 255), brightness=100)
    assert pump(lambda: len(set(fw.recorder.neopixel[-1])) == 1 and fw.recorder.neopixel[-1][0] > 0)
    out = fw.recorder.neopixel[-1]
    assert sum(out) * fw.MA_PER_CHANNEL / 255 + 8 * fw.IDLE_MA_PER_LED <= fw.CURRENT_LIMIT_MA

    # The program saw its commands accepted, but nothing counts as seen on the LEDs yet.
    key = device.match_id
    rows = {r[0]: r for r in core.verification_rows()}
    assert rows["Lighting command transmission"][1] == "pass"
    assert rows["Colour changes"][1:3] == ("pass", "unverified")
    assert core.db.physically_verified(key) is False
    core.record_physical("color", True, "sent Red, saw Red")
    assert core.db.physically_verified(key) is True

    # The verification override shows its own colour and then hands back the user's look.
    core.set_override(LightingState(effect="static", color=(0, 0, 255), brightness=20))
    assert pump(lambda: fw.recorder.neopixel[-1][:3] == bytes([0, 0, 51]))
    core.set_override(None)
    assert pump(lambda: fw.recorder.neopixel[-1][0] == out[0])

    # Unplugged: the app lets go and says so.  Plugged back in: it reconnects and restores.
    core.update_state(color=(0, 255, 0))
    assert pump(lambda: fw.recorder.neopixel[-1][:3] == bytes([255, 0, 0]))
    core._on_snapshot(ud.Snapshot(time.time(), []))
    assert pump(lambda: core.status.state == "error")
    assert notices == ["Mouse pad disconnected"]
    fw.recorder.neopixel.clear()
    core._on_snapshot(ud.Snapshot(time.time() + 1, [device]))
    assert pump(lambda: core.status.state == "connected" and bool(fw.recorder.neopixel))
    assert fw.recorder.neopixel[-1][:3] == bytes([255, 0, 0])
    assert notices[-1] == "Mouse pad reconnected"
    assert core.db.feature(key, "reconnect")["software"] == "pass"
    assert core.db.feature(key, "reconnect").get("physical", "unverified") == "unverified"

    # The look is remembered for the next start.
    core._remember()
    assert ProfileStore(tmp_path / "profiles.json").last.state.color == (0, 255, 0)


def test_a_board_without_the_firmware_is_never_driven(core, pump):
    """A serial device that does not identify itself is refused; no frames are sent to it."""
    master, slave = os.openpty()
    try:
        device = board_device(os.ttyname(slave), core.db)
        core._on_snapshot(ud.Snapshot(time.time(), [device]))
        core.choose_device(device)
        assert pump(lambda: core.status.state == "error", timeout=8)
        assert core.status.frames_sent == 0
        os.set_blocking(master, False)
        received = os.read(master, 4096)
        assert b"F " not in received and received.strip().split(b"\n")[0].strip() == b"MPL?"
    finally:
        os.close(master)
        os.close(slave)


def test_unsupported_devices_cannot_be_chosen(core):
    mouse = ud.DetectedDevice(key="USB\\VID_046D&PID_C52B\\1", bus="usb", name="Mouse",
                              vid=0x046D, pid=0xC52B, kinds=["Mouse"])
    ud._assess(mouse, core.db)
    assert mouse.support == "none"
    ok, reason = core.can_choose(mouse)
    assert not ok and "no interface for lighting" in reason
    with pytest.raises(ValueError):
        core.choose_device(mouse)
    assert core.mousepad is None


def test_window_screens_follow_the_connection(core, pty_board, pump, tmp_path):
    from interface import MainWindow, PREVIEW_NOTE
    window = MainWindow(core)
    window.show()
    studio = window.pages["studio"]
    window.show_page("studio")
    pump(lambda: False, 0.15)
    assert studio.preview._note == PREVIEW_NOTE            # says plainly that nothing is sent
    assert not studio.effect_buttons["zones"].isEnabled()  # no zones claimed without hardware
    assert "Preview only" in studio.banner.text()

    device = board_device(pty_board.port, core.db)
    core._on_snapshot(ud.Snapshot(time.time(), [device]))
    core.choose_device(device)
    assert pump(lambda: core.status.state == "needs-setup")
    core.engine.configure_controller("ws2812", 6, "GRB")
    assert pump(lambda: core.status.state == "connected" and core.status.frames_sent > 0)
    pump(lambda: False, 0.15)
    assert studio.preview._note == "" and "Live" in studio.banner.text()
    assert studio.effect_buttons["zones"].isEnabled()      # six real zones were reported

    # Editing through the widgets reaches the LEDs.
    studio.hex.setText("#102030")
    studio._hex_entered()
    fw = pty_board.firmware
    assert pump(lambda: fw.recorder.neopixel[-1] == bytes([0x20, 0x10, 0x30] * 6))
    studio.effect_buttons["zones"].click()
    studio._zone_clicked(2)
    studio._apply_color((255, 0, 0))
    assert pump(lambda: fw.recorder.neopixel[-1][6:9] == bytes([0, 255, 0]))
    assert fw.recorder.neopixel[-1][:3] == bytes([0x20, 0x10, 0x30])

    for key, _text in window.NAV:
        window.show_page(key)
        pump(lambda: False, 0.05)
    diag = window.pages["diagnostics"]
    assert diag.color_check.isEnabled() and diag.table.topLevelItemCount() == len(FEATURES)
    out = os.environ.get("MPRGB_TEST_SHOTS")
    if out:
        for key in ("dashboard", "studio", "diagnostics", "devices"):
            window.show_page(key)
            pump(lambda: False, 0.2)
            window.grab().save(os.path.join(out, f"connected-{key}.png"))
    window.quit()
    assert not core.engine.isRunning() and not window.isVisible()


def test_find_my_mouse_pad_reports_power_only_honestly(core, pump):
    """Nothing changes on the computer when the pad is unplugged -> the app says power-only."""
    from interface import MainWindow, ReplugDialog, summarize
    window = MainWindow(core)
    mouse = ud.DetectedDevice(key="USB\\VID_046D&PID_C52B\\1", bus="usb", name="Mouse",
                              vid=0x046D, pid=0xC52B, kinds=["Mouse"])
    now = time.time()
    core._on_snapshot(ud.Snapshot(now, [mouse], started=now))
    dialog = ReplugDialog(core, window)
    dialog._next()                                         # Start
    assert dialog._stage == "unplug"
    dialog._next()                                         # "I have unplugged it"
    assert dialog._stage == "checking" and not dialog.primary.isEnabled()
    core._on_snapshot(ud.Snapshot(now - 5, [mouse], started=now - 5))    # an old scan: not enough
    assert dialog._stage == "checking"
    core._on_snapshot(ud.Snapshot(now + 60, [mouse], started=now + 60))  # a scan after the click
    assert dialog._stage == "replug" and dialog.primary.isEnabled()
    dialog._next()                                         # "I have plugged it back in"
    dialog._settle.stop()
    dialog._finish()
    assert "only takes power" in dialog.head.text()
    assert core.settings.get("replug_result")["verdict"] == "power-only"
    assert summarize(core)[1] == "Your mouse pad only takes power from USB"
    assert core.mousepad is None and core.status.state == "idle"       # and nothing is "connected"
    dialog.accept()
    window.quit()
