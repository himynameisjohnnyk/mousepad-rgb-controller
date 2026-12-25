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

    # A full-white request for 8 LEDs stays inside the USB budget: the board dims it itself
    # (480 mA asked, 392 mA allowed after the LEDs' idle current -> 81.7 % of 255 = 208).
    core.update_state(effect="static", color=(255, 255, 255), brightness=100)
    white = bytes([208] * 24)
    assert pump(lambda: fw.recorder.neopixel[-1] == white)
    out = fw.recorder.neopixel[-1]
    assert sum(out) * fw.MA_PER_CHANNEL / 255 + 8 * fw.IDLE_MA_PER_LED <= fw.CURRENT_LIMIT_MA
    assert core.status.on_device                                      # the board runs the look
    assert pump(lambda: 0.80 < core.status.dim_factor < 0.83)         # and reports the dimming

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
    assert pump(lambda: fw.recorder.neopixel[-1] == white)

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


# ---------------------------------------------------------------------------
# The automatic search
# ---------------------------------------------------------------------------

def lighting_only_device(db, name="RGB Mouse Mat"):
    """Declares the standard lighting interface and nothing else.  No such hardware is attached
    here, so opening it fails for real: these tests are about what gets chosen, not about LEDs."""
    device = ud.DetectedDevice(
        key="USB\\VID_1234&PID_5678\\A1B2", bus="usb", name=name, vid=0x1234, pid=0x5678, serial="A1B2",
        hid=[ud.HidInterface(b"no-such-device", 0x1234, 0x5678, 0x59, 0x01)])
    device.kinds = ud._kinds(device)
    ud._assess(device, db)
    return device


def plain_mouse():
    return ud.DetectedDevice(key="USB\\VID_046D&PID_C52B\\1", bus="usb", name="Office Mouse",
                             vid=0x046D, pid=0xC52B, kinds=["Mouse"],
                             support_reason="no interface for lighting")


def fresh(devices, **extra):
    now = time.time() + 60          # a scan that began after any question just asked
    return ud.Snapshot(now, list(devices), started=now, **extra)


def test_the_app_starts_using_a_lighting_only_device_by_itself(core, pump):
    notices = []
    core.notification.connect(lambda title, text: notices.append(title))
    pad = lighting_only_device(core.db)
    core._on_snapshot(fresh([plain_mouse(), pad]))
    assert core.found.verdict == "found"
    assert core.mousepad["match_id"] == pad.match_id and core.auto_chosen == pad.match_id
    assert notices == ["Mouse pad found"]
    # It really tries to open the device; there is none here, and the app says so.
    assert pump(lambda: core.status.state == "error")
    assert core.status.frames_sent == 0 and not core.status.connected

    # Told to stop using it: the search does not pick it up again behind the user's back.
    core.forget_device()
    core._on_snapshot(fresh([plain_mouse(), pad]))
    assert core.mousepad is None and core.found.verdict == "choose" and notices == ["Mouse pad found"]
    core.choose_device(pad)                                  # choosing it by hand still works
    assert core.mousepad["match_id"] == pad.match_id and core.settings.get("auto_skip") == []


def test_the_app_never_starts_using_a_device_on_a_guess(core):
    board = board_device("/dev/null", core.db)
    keyboard = ud.DetectedDevice(
        key="USB\\VID_1111&PID_2222\\K1", bus="usb", name="Glow Keyboard", vid=0x1111, pid=0x2222,
        hid=[ud.HidInterface(b"kbd", 0x1111, 0x2222, 0x01, 0x06),
             ud.HidInterface(b"kbd-lights", 0x1111, 0x2222, 0x59, 0x01)])
    keyboard.kinds = ud._kinds(keyboard)
    ud._assess(keyboard, core.db)
    core._on_snapshot(fresh([plain_mouse(), board, keyboard]))
    assert core.found.verdict == "choose" and len(core.found.usable) == 2
    assert core.mousepad is None and core.status.state == "idle"

    core.settings.set("auto_find", False)                    # and it can be switched off entirely
    core._on_snapshot(fresh([lighting_only_device(core.db)]))
    assert core.found.verdict == "found" and core.mousepad is None


def test_search_screen_says_plainly_when_the_pad_cannot_be_found(core, pump):
    from interface import FindDialog, MainWindow, summarize
    window = MainWindow(core)
    assert summarize(core)[1] == "Searching for your mouse pad…"
    dialog = FindDialog(core, window)
    assert dialog._stage == "searching" and "Looking for your mouse pad" in dialog.head.text()
    old = time.time() - 30
    core._on_snapshot(ud.Snapshot(old, [plain_mouse()], started=old))     # began before the question
    pump(lambda: False, 0.2)
    assert dialog._stage == "searching"
    core._on_snapshot(fresh([plain_mouse()]))
    assert pump(lambda: dialog._stage == "result")
    assert dialog.head.text() == "I could not find your mouse pad"
    assert "Office Mouse (mouse, USB)" in dialog.body.text()
    assert "only brings power" in dialog.body.text()
    assert dialog.extra1.text() == "Double-check by unplugging" and not dialog.extra1.isHidden()
    assert dialog.extra2.text() == "Also search Wi-Fi" and dialog.use_buttons == []
    assert summarize(core)[1] == "Searched: no mouse pad found"
    assert core.mousepad is None and core.status.state == "idle"          # nothing is "connected"

    # Searching the network too waits for the network scan, not just any device scan.
    dialog.extra2.click()
    assert dialog._stage == "searching" and "Wi-Fi" in dialog.body.text()
    core._on_snapshot(fresh([plain_mouse()]))
    pump(lambda: False, 0.2)
    assert dialog._stage == "searching"
    core.networkScanning.emit(False)
    core._on_snapshot(fresh([plain_mouse()], network_scanned=True))
    assert pump(lambda: dialog._stage == "result")
    assert "Wi-Fi network" in dialog.body.text() and dialog.extra2.text() == "Open Hardware Setup"

    # Once the unplug test has confirmed it, the answer is firm.
    core.settings.set("replug_result", {"verdict": "power-only", "when": "2026-12-25 10:00", "devices": []})
    dialog._show_result()
    assert dialog.head.text() == "Your mouse pad only takes power from USB"
    assert dialog.extra1.text() == "Open Hardware Setup"
    dialog.reject()
    window.quit()


def test_search_screen_points_out_a_possible_pad_without_claiming_control(core, pump):
    from interface import FindDialog, MainWindow, summarize
    window = MainWindow(core)
    private = ud.DetectedDevice(
        key="USB\\VID_0C45&PID_7777\\P1", bus="usb", name="USB Device", vid=0x0C45, pid=0x7777,
        hid=[ud.HidInterface(b"vendor", 0x0C45, 0x7777, 0xFF00, 0x01)])
    private.kinds = ud._kinds(private)
    ud._assess(private, core.db)
    dialog = FindDialog(core, window)
    core._on_snapshot(fresh([plain_mouse(), private]))
    assert pump(lambda: dialog._stage == "result")
    assert "may be your mouse pad" in dialog.head.text() and "cannot be controlled" in dialog.head.text()
    assert "does not guess commands" in dialog.body.text()
    assert dialog.use_buttons == [] and core.mousepad is None
    assert summarize(core)[1] == "Something that may be your mouse pad was found"
    dialog.extra2.click()                                    # Copy diagnostic report
    from PySide6.QtGui import QGuiApplication
    assert "USB Device" in QGuiApplication.clipboard().text()
    dialog.reject()
    window.quit()


def test_search_screen_asks_before_using_a_board_and_then_uses_it(core, pty_board, pump):
    from interface import FindDialog, MainWindow, summarize
    window = MainWindow(core)
    board = board_device(pty_board.port, core.db)
    dialog = FindDialog(core, window)
    core._on_snapshot(fresh([plain_mouse(), board]))
    assert pump(lambda: dialog._stage == "result")
    assert dialog.head.text() == "Found lighting that can be controlled"
    assert "Nothing is sent to a device until you choose it" in dialog.body.text()
    assert len(dialog.use_buttons) == 1 and core.mousepad is None
    assert summarize(core)[1] == "Lighting was found: choose which one to use"
    assert pty_board.firmware.recorder.neopixel == []        # untouched so far

    dialog.use_buttons[0].click()
    assert core.mousepad["name"] == "Pico"
    assert pump(lambda: core.status.state == "needs-setup")
    assert pump(lambda: dialog.head.text() == "Found your controller board: Pico")
    assert dialog.extra1.text() == "Open Hardware Setup"
    core.engine.configure_controller("ws2812", 4, "GRB")
    assert pump(lambda: core.status.state == "connected" and core.status.frames_sent > 0)
    assert pump(lambda: dialog.head.text() == "Found it: Pico")
    assert "check" in dialog.body.text() and "really changes" in dialog.body.text()
    dialog.extra2.click()                                    # Stop using it
    assert core.mousepad is None
    assert pump(lambda: dialog.head.text() == "Found lighting that can be controlled")
    dialog.reject()
    window.quit()


def test_first_start_shows_the_search_answer_once(core, pump):
    from interface import MainWindow
    window = MainWindow(core)
    window.show_search_on_start = True
    window.show()
    core._on_snapshot(fresh([plain_mouse()]))
    dialog = window._find_dialog
    assert dialog is not None and core.settings.get("first_search_shown") is True
    core._on_snapshot(fresh([plain_mouse()]))
    assert pump(lambda: dialog._stage == "result")
    assert dialog.head.text() == "I could not find your mouse pad"
    dialog.accept()
    assert pump(lambda: window._find_dialog is None)
    window.find_mousepad()                                   # the button opens it again on request
    assert window._find_dialog is not None
    window.quit()
    assert window._find_dialog is None

    again = MainWindow(core)                                 # the next start does not pop it up
    again.show_search_on_start = True
    again.show()
    core._shut_down = False
    core._on_snapshot(fresh([plain_mouse()]))
    assert again._find_dialog is None
    again._finished = True
    again.hide()


# ---------------------------------------------------------------------------
# The hardware investigation report
# ---------------------------------------------------------------------------

def test_investigation_report_follows_what_the_program_and_the_user_establish(core, pump, tmp_path):
    import hardware_investigation as hi
    from interface import MainWindow
    window = MainWindow(core)
    page = window.pages["hardware"]
    window.show_page("hardware")
    page.refresh()
    # Before any scan: nothing at all is claimed.
    assert [f.status for f in core.hardware_report().findings] == [hi.UNKNOWN] * 7
    assert "Not decided yet" in page.conclusion.text()
    assert "not decided yet" in page.design_note.text() and "Do not buy parts" in page.design_note.text()

    core._on_snapshot(fresh([plain_mouse()]))                          # the search finds no pad
    page.refresh()
    evidence = core.investigation_evidence()
    assert (evidence.search, evidence.looked_at, evidence.replug) == ("not-seen", 1, "")
    assert page.finding_rows[0][1].text().startswith("Not confirmed.")
    assert "To settle it" in page.finding_rows[0][2].text()
    assert page.finding_rows[0][2].objectName() == "Warn"

    # The unplug test confirms power only; the user then fills in what they see and measure.
    core.settings.set("replug_result", {"verdict": "power-only", "when": "2026-12-25 09:00", "devices": []})
    page.obs_button.setCurrentIndex(page.obs_button.findData("yes"))
    page.obs_colours.setCurrentIndex(page.obs_colours.findData("many"))
    assert core.observations.button == "yes" and core.observations.colours_at_once == "many"
    assert page.finding_rows[0][1].text().startswith("Power only.")
    assert page.finding_rows[0][2].objectName() == "Good"
    assert "Probably addressable" in page.finding_rows[3][1].text()
    assert "Not decided yet" in page.conclusion.text()                 # seeing colours is not enough
    page.obs_connections.setCurrentIndex(page.obs_connections.findData("4-plus"))
    page.obs_volts.setValue(5.03)
    page.obs_ma.setValue(280)
    report = core.hardware_report()
    assert report.design == "rgb" and "Design B" in page.design_note.text()
    assert page.design_buttons["rgb"].isChecked() and page.diagram._design == "rgb"
    assert "MOSFET" in page.parts_label.text() and "GP2 (pin 4)" in page.connections_label.text()
    assert "Yes, on these conditions" in page.finding_rows[6][1].text()
    assert not page.still_needed.isVisible()
    page._show_design("addressable")                                   # the other one can still be read
    page.refresh()
    assert page.design_buttons["addressable"].isChecked()              # and a refresh does not flip it back
    assert "74AHCT125" in page.parts_label.text()

    # What was typed in survives a restart, and both reports carry the findings.
    assert core.settings.get("pad_observations")["volts"] == 5.03
    page.obs_volts.setValue(12.0)
    assert core.hardware_report().design == "unsupported"
    assert "neither design below fits" in page.design_note.text()
    text = core.report_text()
    assert "MOUSE PAD HARDWARE INVESTIGATION REPORT" in text and "12 V" in text
    assert window.grab().save(str(tmp_path / "hardware.png"))
    window.quit()


def test_a_keyboard_with_lights_is_not_mistaken_for_the_pad_answering(core):
    keyboard = lighting_only_device(core.db, "Gaming Keyboard")
    keyboard.kinds = ["Keyboard", "Lighting (LampArray)"]
    core._on_snapshot(fresh([keyboard]))
    core.settings.set("mousepad", {"match_id": keyboard.match_id, "name": keyboard.name,
                                   "protocol": "hid-lamparray", "key": keyboard.key})
    core.status.state, core.status.protocol, core.status.label = "connected", "hid-lamparray", keyboard.name
    assert core.investigation_evidence().pad_device == ""
    assert core.hardware_report().design == ""


def test_starting_a_second_copy_shows_the_first_and_a_new_version_replaces_it(qapp, pump, monkeypatch):
    """Same version: the open copy comes forward.  Another version: the open copy closes."""
    import subprocess
    import sys
    from pathlib import Path
    from PySide6.QtCore import QObject
    import main

    class Window(QObject):
        shown = closed = 0

        def show_from_tray(self):
            self.shown += 1

        def quit(self):
            self.closed += 1

    name = f"MousePadRGB-test-{os.getpid()}"
    monkeypatch.setattr(main, "INSTANCE_NAME", name)
    window = Window()
    server = main.listen_for_other_instances(window)
    script = ("import sys, main; main.INSTANCE_NAME = sys.argv[1]; main.VERSION = sys.argv[2]; "
              "from PySide6.QtCore import QCoreApplication; app = QCoreApplication([]); "
              "print(main.another_instance_running())")

    def start(version):
        return subprocess.Popen([sys.executable, "-c", script, name, version], text=True,
                                cwd=Path(main.__file__).parent, stdout=subprocess.PIPE)

    same = start(main.VERSION)
    assert pump(lambda: same.poll() is not None, 20)
    assert same.stdout.read().strip() == "True"            # the second copy steps aside
    assert (window.shown, window.closed) == (1, 0)

    newer = start("99.0.0")
    assert pump(lambda: newer.poll() is not None, 30)
    assert newer.stdout.read().strip() == "False"          # the new version carries on starting
    assert pump(lambda: window.closed == 1) and window.shown == 1
    assert not server.isListening()
