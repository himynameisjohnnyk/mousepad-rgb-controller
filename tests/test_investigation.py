"""The hardware investigation report: nothing is concluded that has not been established."""
import hardware_investigation as hi
from hardware_investigation import Evidence, Observations, build_report


def test_nothing_known_means_nothing_concluded():
    report = build_report(Observations(), Evidence())
    assert [f.status for f in report.findings] == [hi.UNKNOWN] * 7
    assert all("Not determined" in f.answer for f in report.findings)
    assert report.design == "" and report.conclusion.startswith("Not decided yet")
    assert hi.UNPLUG_TEST in report.still_needed
    text = report.text()
    assert "HARDWARE INVESTIGATION REPORT" in text and "WS2812" not in text
    assert text.count("Finding:") == 7 and "STILL NEEDED BEFORE ANYTHING IS WIRED" in text


def test_a_search_that_finds_nothing_is_only_an_indication():
    report = build_report(Observations(), Evidence(search="not-seen", looked_at=6))
    first = report.finding(1)
    assert first.status == hi.LIKELY and first.answer.startswith("Not confirmed")
    assert "6 connected device(s)" in first.answer and first.next_step == hi.UNPLUG_TEST
    assert report.finding(3).status == hi.LIKELY and report.design == ""


def test_power_only_pad_with_addressable_leds_leads_to_design_a():
    evidence = Evidence(search="not-seen", looked_at=5, replug="power-only", replug_when="2026-12-25 10:00")
    seen = Observations(button="yes", colours_at_once="many")
    partly = build_report(seen, evidence)
    assert partly.finding(1).status == hi.KNOWN and partly.finding(1).answer.startswith("Power only")
    assert partly.finding(2).answer.startswith("Yes, a stand-alone one")
    assert partly.finding(3).answer.startswith("No.")
    assert partly.finding(4).status == hi.LIKELY and "Probably addressable" in partly.finding(4).answer
    assert partly.design == "" and hi.OPEN_BOX in partly.still_needed   # seeing colours is not enough

    seen.connections = "3"
    opened = build_report(seen, evidence)
    assert opened.finding(4).status == hi.KNOWN
    assert "not established" in opened.finding(4).answer                 # the chip family is not assumed
    assert "Replaced: yes" in opened.finding(6).answer and "bypassed" in opened.finding(6).answer
    assert opened.finding(7).status == hi.UNKNOWN and opened.design == ""  # nothing measured yet
    assert any("multimeter" in step for step in opened.still_needed)
    assert any("USB power meter" in step for step in opened.still_needed)

    seen.volts, seen.milliamps = 5.02, 620
    done = build_report(seen, evidence)
    assert done.finding(7).answer.startswith("Yes, on these conditions")
    assert "620 mA" in done.finding(7).answer and "400 mA by dimming" in done.finding(7).answer
    assert "never drive the same line" in done.finding(7).answer
    assert done.design == "addressable" and done.still_needed == []
    assert "design on paper until the colour check" in done.conclusion


def test_power_only_pad_with_plain_rgb_leads_to_design_b_within_usb_power():
    evidence = Evidence(replug="power-only")
    seen = Observations(button="yes", colours_at_once="one", connections="4-plus", volts=4.9, milliamps=310)
    report = build_report(seen, evidence)
    assert report.design == "rgb" and "shared plus" in report.finding(4).answer
    seen.milliamps = 480                                               # no room left for the board
    too_much = build_report(seen, evidence)
    assert too_much.design == "unsupported" and too_much.finding(7).answer.startswith("No, not from one USB port")


def test_wrong_voltage_or_unsupported_wiring_stops_the_design():
    evidence = Evidence(replug="power-only")
    twelve = build_report(Observations(connections="3", volts=12.1, milliamps=300), evidence)
    assert twelve.design == "unsupported" and "Do not connect it" in twelve.finding(7).answer
    assert "12.1 V" in twelve.conclusion
    for wiring in ("4-minus", "4-clock", "onboard"):
        report = build_report(Observations(connections=wiring, volts=5.0, milliamps=200), evidence)
        assert report.design == "unsupported", wiring
        assert "not with the controller designed in this project" in report.finding(6).answer
    unsure = build_report(Observations(connections="other"), evidence)
    assert unsure.design == "" and unsure.finding(4).status == hi.UNKNOWN
    assert any("photo" in step for step in unsure.still_needed)


def test_design_waits_for_the_unplug_test_even_when_everything_else_is_known():
    seen = Observations(button="yes", connections="3", volts=5.0, milliamps=300)
    report = build_report(seen, Evidence(search="not-seen", looked_at=4))
    assert report.design == "" and hi.UNPLUG_TEST in report.still_needed
    assert report.finding(6).status == hi.LIKELY


def test_a_pad_that_answers_needs_no_extra_hardware():
    report = build_report(Observations(), Evidence(search="found", pad_device="RGB Mouse Mat"))
    assert report.design == "none-needed"
    assert report.finding(1).answer.startswith("Power and data")
    assert report.finding(3).answer.startswith("Yes.") and report.finding(7).answer.startswith("Not applicable")
    private = build_report(Observations(), Evidence(replug="found", replug_devices=["USB Device [0C45:7777]"]))
    assert private.design == "" and "does not guess commands" in private.finding(3).answer
    assert "USB Device [0C45:7777]" in private.finding(1).answer


def test_observations_survive_saving_and_reject_nonsense():
    seen = Observations(button="yes", colours_at_once="many", connections="3", volts=5.1, milliamps=420, led_count=18)
    assert Observations.from_dict(seen.to_dict()) == seen
    odd = Observations.from_dict({"button": "maybe", "connections": 7, "volts": "abc", "milliamps": -5})
    assert odd == Observations()
    assert Observations.from_dict(None) == Observations()


def test_designs_stay_inside_usb_power_and_match_the_firmware(firmware):
    assert hi.LED_BUDGET_MA == firmware.CURRENT_LIMIT_MA and hi.LED_BUDGET_MA + hi.BOARD_RESERVE_MA == 500
    a, b = hi.DESIGNS["addressable"], hi.DESIGNS["rgb"]
    assert firmware.DATA_PIN == "GP0" and any("GP0 (pin 1)" in src for src, _ in a.connections)
    assert firmware.PWM_PINS == ("GP2", "GP3", "GP4")
    for pin, number in (("GP2", 4), ("GP3", 5), ("GP4", 6)):
        assert any(f"{pin} (pin {number})" in src for src, _ in b.connections)
    assert all(part.quantity and part.purpose for d in (a, b) for part in d.parts)
    assert any("Disconnect the pad's original controller" in step for step in hi.SAFE_CONNECTION_STEPS)
