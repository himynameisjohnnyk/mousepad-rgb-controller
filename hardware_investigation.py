"""The hardware investigation: what is known about the mouse pad's electrical design.

Seven questions decide whether, and how, the pad's lights can be controlled from
the computer.  The program can answer some of them itself, by watching what the
computer sees.  The rest can only be answered by looking at the pad and
measuring it, so those answers are typed in by the person doing that.

Nothing here is assumed.  Every finding says where it comes from, and what has
not been established is reported as not determined, together with the step that
would settle it.  The controller design that follows from the findings is only
named once the facts it depends on are in.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field

from settings import APP_NAME, VERSION

# -- what the person can see and measure -------------------------------------------------

BUTTON = {
    "": "Not checked yet",
    "yes": "Yes, a button changes the colours or modes",
    "no": "No button: it lights up on its own",
}
COLOURS_AT_ONCE = {
    "": "Not checked yet",
    "many": "Yes: several colours along the edge at the same moment",
    "one": "No: the whole edge is always one colour at a time",
}
CONNECTIONS = {
    "": "Not looked at yet",
    "3": "3 connections, marked like 5V / DIN (or DI, D) / GND",
    "4-plus": "4 connections, marked like + (or 5V, VCC) / R / G / B",
    "4-minus": "4 connections, marked like − (or GND) / R / G / B",
    "4-clock": "4 connections, marked like 5V / CLK (or CI) / DAT (or DI) / GND",
    "onboard": "No strip: the LEDs sit on the control board and shine into a clear fibre",
    "other": "Something else, or I cannot tell",
}

USB2_LIMIT_MA = 500           # what one USB 2.0 port may supply
BOARD_RESERVE_MA = 100        # kept back for the controller board itself
LED_BUDGET_MA = USB2_LIMIT_MA - BOARD_RESERVE_MA
VOLTS_OK = (4.5, 5.5)         # "about 5 V"

KNOWN, LIKELY, UNKNOWN = "known", "likely", "unknown"
BY_PROGRAM = "Measured by this program"
BY_YOU = "Seen or measured by you"
BY_BOTH = "Measured by this program and seen by you"
FOLLOWS = "Follows from the findings above"
NOT_DETERMINED = "Not determined"


@dataclass
class Observations:
    """What was seen and measured on the pad itself.  Empty / zero means not done yet."""
    button: str = ""
    colours_at_once: str = ""
    connections: str = ""
    volts: float = 0.0
    milliamps: int = 0
    led_count: int = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data) -> "Observations":
        obs = cls()
        if not isinstance(data, dict):
            return obs
        for name, choices in (("button", BUTTON), ("colours_at_once", COLOURS_AT_ONCE),
                              ("connections", CONNECTIONS)):
            if data.get(name) in choices:
                setattr(obs, name, data[name])
        try:
            obs.volts = max(0.0, min(60.0, float(data.get("volts", 0) or 0)))
            obs.milliamps = max(0, min(5000, int(data.get("milliamps", 0) or 0)))
            obs.led_count = max(0, min(1000, int(data.get("led_count", 0) or 0)))
        except (TypeError, ValueError):
            pass
        return obs


@dataclass
class Evidence:
    """What the program itself established.  Filled in by the application."""
    search: str = ""                       # found | choose | possible | not-seen | "" (not run yet)
    looked_at: int = 0
    possible: list[str] = field(default_factory=list)       # devices that may be the pad
    replug: str = ""                       # power-only | found | "" (test not run)
    replug_when: str = ""
    replug_devices: list[str] = field(default_factory=list)
    replug_controllable: bool = False      # the device found by the test offers a lighting interface
    pad_device: str = ""                   # the pad itself answering over a standard lighting interface
    board: str = ""                        # an add-on controller board that is connected and set up


@dataclass
class Finding:
    number: int
    question: str
    answer: str
    basis: str
    status: str                            # known | likely | unknown
    next_step: str = ""


@dataclass
class Report:
    findings: list[Finding]
    design: str                            # "" | none-needed | addressable | rgb | unsupported
    conclusion: str
    still_needed: list[str]

    def finding(self, number: int) -> Finding:
        return self.findings[number - 1]

    def text(self) -> str:
        lines = ["MOUSE PAD HARDWARE INVESTIGATION REPORT",
                 f"{APP_NAME} {VERSION} · {time.strftime('%Y-%m-%d %H:%M')}", ""]
        for f in self.findings:
            lines.append(f"{f.number}. {f.question}")
            lines.append(f"   Finding: {f.answer}")
            lines.append(f"   Basis:   {f.basis}")
            if f.next_step:
                lines.append(f"   To settle it: {f.next_step}")
            lines.append("")
        lines += ["CONCLUSION", f"   {self.conclusion}", ""]
        if self.still_needed:
            lines.append("STILL NEEDED BEFORE ANYTHING IS WIRED")
            lines += [f"   • {item}" for item in self.still_needed]
            lines.append("")
        lines.append("Nothing in this report is assumed: a finding marked “Not determined” has not "
                     "been established, and no wiring should be based on it.")
        return "\n".join(lines)


UNPLUG_TEST = "Run “Find my mouse pad” → “Double-check by unplugging” (about a minute)."
OPEN_BOX = ("With the pad unplugged, open its small control box and look at how its circuit board "
            "connects to the lights. A clear photo of it is enough to settle this.")


def _cable(e: Evidence) -> str:
    """data | power | likely-power | unknown"""
    if e.pad_device or e.replug == "found":
        return "data"
    if e.replug == "power-only":
        return "power"
    if e.search == "not-seen":
        return "likely-power"
    return "unknown"


def _led_kind(o: Observations) -> str:
    """addressable | rgb | rgb-minus | clocked | onboard | unidentified | likely-addressable |
    likely-rgb | unknown"""
    by_connection = {"3": "addressable", "4-plus": "rgb", "4-minus": "rgb-minus",
                     "4-clock": "clocked", "onboard": "onboard", "other": "unidentified"}
    if o.connections in by_connection:
        return by_connection[o.connections]
    if o.colours_at_once == "many":
        return "likely-addressable"
    if o.colours_at_once == "one":
        return "likely-rgb"
    return "unknown"


def build_report(o: Observations, e: Evidence) -> Report:
    cable = _cable(e)
    kind = _led_kind(o)
    findings: list[Finding] = []
    needed: list[str] = []

    def add(question: str, answer: str, basis: str, status: str, next_step: str = "") -> None:
        findings.append(Finding(len(findings) + 1, question, answer, basis, status, next_step))
        if next_step and next_step not in needed:
            needed.append(next_step)

    # 1 ---------------------------------------------------------------------------------------
    q = "Does the USB cable carry power only, or power and data?"
    if e.pad_device:
        add(q, f"Power and data. The pad is answering the computer as “{e.pad_device}”.",
            BY_PROGRAM, KNOWN)
    elif e.replug == "found":
        names = "; ".join(e.replug_devices) or "a device"
        add(q, f"Power and data. In the unplug test{_on(e.replug_when)} the computer lost and "
               f"regained: {names}.", BY_PROGRAM, KNOWN)
    elif e.replug == "power-only":
        add(q, f"Power only. In the unplug test{_on(e.replug_when)} nothing in the computer's "
               "device list changed when the pad was unplugged and plugged back in.",
            BY_PROGRAM, KNOWN)
    elif e.search == "not-seen":
        add(q, f"Not confirmed. The automatic search looked at {e.looked_at} connected device(s) "
               "and none could be the mouse pad, which points to power only.",
            BY_PROGRAM, LIKELY, UNPLUG_TEST)
    elif e.search in ("possible", "choose", "found"):
        seen = "; ".join(e.possible) or "a device with controllable lighting"
        add(q, f"Not confirmed. The computer sees something that may be the pad ({seen}), but it "
               "has not been shown to be the pad.", BY_PROGRAM, UNKNOWN, UNPLUG_TEST)
    else:
        add(q, "Not determined. The search has not run yet.", NOT_DETERMINED, UNKNOWN, UNPLUG_TEST)

    # 2 ---------------------------------------------------------------------------------------
    q = "Does the mouse pad contain its own LED controller?"
    ask_button = "Look at the pad and its cable: is there a button that changes the colours or modes?"
    if cable == "data":
        add(q, "Yes: something inside answers the computer when the pad is plugged in.",
            BY_PROGRAM, KNOWN)
    elif cable == "unknown":
        add(q, "Not determined until finding 1 is settled.", NOT_DETERMINED, UNKNOWN)
    elif o.button == "yes":
        add(q, "Yes, a stand-alone one. A button changes the lighting, so a small chip in the pad "
               "(or in the box on its cable) produces the patterns. It has no link to the computer"
               + ("." if cable == "power" else ", if finding 1 is confirmed as power only."),
            BY_BOTH if cable == "power" else BY_YOU, KNOWN if cable == "power" else LIKELY)
    elif o.button == "no":
        add(q, "Probably a fixed one. Lights that run with no button are driven either by a simple "
               "fixed chip or by LEDs that change colour by themselves; which of the two shows "
               "when the control box is opened.", BY_YOU, LIKELY, OPEN_BOX)
    else:
        add(q, "Not determined: it has not been checked whether the pad has a button.",
            NOT_DETERMINED, UNKNOWN, ask_button)

    # 3 ---------------------------------------------------------------------------------------
    q = "Is that controller programmable from the computer?"
    if e.pad_device:
        add(q, "Yes. It offers the standard lighting interface (HID LampArray), which this app uses.",
            BY_PROGRAM, KNOWN)
    elif e.replug == "found" and e.replug_controllable:
        add(q, "Yes: the device found by the unplug test offers a lighting interface this app can "
               "use. Choose it in “Find my mouse pad”.", BY_PROGRAM, KNOWN)
    elif e.replug == "found":
        add(q, "Not with what is known. It talks to the computer, but not through a published "
               "lighting interface. Its maker's private commands are unknown, and this project "
               "does not guess commands.", BY_PROGRAM, KNOWN,
            "Use “Copy diagnostic report” on the Devices page so this exact product can be looked into.")
    elif cable == "power":
        add(q, "No. Nothing can be sent to it, because its cable carries no data. Its patterns are "
               "fixed in the chip and only the button selects them.", FOLLOWS, KNOWN)
    elif cable == "likely-power":
        add(q, "Probably not: if finding 1 is confirmed as power only, nothing can be sent to it.",
            FOLLOWS, LIKELY)
    else:
        add(q, "Not determined until finding 1 is settled.", NOT_DETERMINED, UNKNOWN)

    # 4 ---------------------------------------------------------------------------------------
    q = "Are the LEDs addressable RGB or standard RGB?"
    watch = ("Step through every lighting mode: does the pad ever show several colours along its "
             "edge at the same moment?")
    led_answers = {
        "addressable": ("Addressable: three connections (power, data, ground), so each LED has its "
                        "own chip. Which chip family is not established: WS2812-compatible is the "
                        "most common and is what the controller tries first, and the colour check "
                        "shows whether the LEDs really follow it."),
        "rgb": ("Standard (non-addressable) RGB with a shared plus: one colour for the whole edge "
                "at a time, with separate red, green and blue lines."),
        "rgb-minus": ("Standard (non-addressable) RGB with a shared minus: one colour for the whole "
                      "edge at a time."),
        "clocked": ("Addressable with a separate clock line (the APA102 / SK9822 family), going by "
                    "the four markings."),
        "onboard": ("Standard RGB LEDs mounted on the control board itself, lighting a clear fibre "
                    "around the edge. There is no separate light strip."),
    }
    if kind in led_answers:
        add(q, led_answers[kind], BY_YOU, KNOWN)
    elif kind == "unidentified":
        add(q, "Not determined: the connections were looked at but could not be identified.",
            NOT_DETERMINED, UNKNOWN,
            "Take a clear, close photo of the opened control box, showing the markings where the "
            "wires meet the board.")
    elif kind == "likely-addressable":
        add(q, "Probably addressable: the pad shows several colours along its edge at once, which "
               "needs individually controlled LEDs. Not confirmed until the connections are seen.",
            BY_YOU, LIKELY, OPEN_BOX)
    elif kind == "likely-rgb":
        add(q, "Probably standard RGB: the whole edge is always one colour. Not confirmed until "
               "the connections are seen.", BY_YOU, LIKELY, OPEN_BOX)
    else:
        add(q, "Not determined: nothing about the lights has been observed yet.",
            NOT_DETERMINED, UNKNOWN, watch)

    # 5 ---------------------------------------------------------------------------------------
    q = "Does the lighting use a proprietary control circuit?"
    lights = {
        "addressable": "The lights themselves use a standard three-wire connection that other "
                       "controllers can drive.",
        "rgb": "The lights themselves use the standard four-wire RGB connection that other "
               "controllers can drive.",
        "rgb-minus": "The lights use a four-wire RGB connection with a shared minus, which needs a "
                     "different driver circuit from the one designed here.",
        "clocked": "The lights use a standard clocked connection, which the controller program "
                   "here does not drive yet.",
        "onboard": "The LEDs are part of the control board, so they can only be reached by "
                   "soldering to the LED pads themselves.",
    }
    lights_known = tuple(lights)
    lights = lights.get(kind, "Whether the lights use a standard connection is not determined "
                              "(finding 4).")
    if e.pad_device:
        add(q, "No: the pad uses the published HID LampArray standard.", BY_PROGRAM, KNOWN)
    elif cable in ("power", "likely-power"):
        settled = cable == "power" and kind in lights_known
        add(q, "The pad's own controller is closed: an undocumented fixed chip that cannot be "
               "reprogrammed" + (". " if cable == "power" else " (if finding 1 is confirmed). ")
               + lights, FOLLOWS, KNOWN if settled else LIKELY)
    elif e.replug == "found":
        add(q, "Its controller speaks to the computer in a way that is not published. " + lights,
            BY_PROGRAM, LIKELY)
    else:
        add(q, "Not determined until findings 1 and 4 are settled.", NOT_DETERMINED, UNKNOWN)

    # 6 ---------------------------------------------------------------------------------------
    q = "Can the existing controller be communicated with, or replaced?"
    replaceable = {"addressable": True, "rgb": True}.get(kind)
    if e.pad_device:
        add(q, "It can be communicated with directly. Nothing needs replacing.", BY_PROGRAM, KNOWN)
    elif e.replug == "found" and e.replug_controllable:
        add(q, "It can be communicated with through its lighting interface. Nothing needs replacing.",
            BY_PROGRAM, KNOWN)
    elif cable in ("power", "likely-power") or e.replug == "found":
        talk = ("Communicated with: no, there is no data path to it."
                if cable == "power" else
                "Communicated with: probably not (finding 1 is not confirmed yet)."
                if cable == "likely-power" else
                "Communicated with: not through any published interface.")
        if replaceable:
            add(q, talk + " Replaced: yes. An add-on controller board takes over the connections to "
                   "the lights, and the original controller is disconnected from them. It is "
                   "bypassed, not talked to.", FOLLOWS, KNOWN if cable == "power" else LIKELY)
        elif kind in ("rgb-minus", "clocked", "onboard"):
            add(q, talk + " Replaced: not with the controller designed in this project, which "
                   "drives three-wire addressable LEDs and shared-plus RGB only.", FOLLOWS, KNOWN)
        else:
            add(q, talk + " Replaced: not determined until the kind of LEDs is known (finding 4).",
                NOT_DETERMINED, UNKNOWN)
    else:
        add(q, "Not determined until finding 1 is settled.", NOT_DETERMINED, UNKNOWN)

    # 7 ---------------------------------------------------------------------------------------
    q = "Can the existing LED circuit safely take commands from an external controller?"
    measure_v = ("With the pad lit on its brightest white, measure the voltage between the lights' "
                 "plus and ground with a multimeter.")
    measure_i = ("Measure the pad's current on its brightest white with a USB power meter "
                 "(plugged between the pad and the computer).")
    rule = ("Only with the original controller disconnected from the light lines: two controllers "
            "must never drive the same line.")
    volts_ok = VOLTS_OK[0] <= o.volts <= VOLTS_OK[1]
    if e.pad_device:
        add(q, "Not applicable: the pad's own controller is used, and nothing is wired to its LEDs.",
            BY_PROGRAM, KNOWN)
    elif kind in ("rgb-minus", "clocked", "onboard"):
        add(q, "Not with the controller designed in this project (see finding 6).", FOLLOWS, KNOWN)
    elif o.volts and not volts_ok:
        add(q, f"No. The lights were measured at {o.volts:g} V, and the controller designed here is "
               "for 5 V lights powered from USB only. Do not connect it.", BY_YOU, KNOWN)
    elif kind not in ("addressable", "rgb"):
        add(q, "Not determined: the kind of LEDs is not established (finding 4), and the voltage "
               "and current have to be measured.", NOT_DETERMINED, UNKNOWN)
        for step in ((measure_v,) if not o.volts else ()) + ((measure_i,) if not o.milliamps else ()):
            if step not in needed:
                needed.append(step)
    elif not o.volts or not o.milliamps:
        missing = [name for name, value in (("voltage", o.volts), ("current", o.milliamps)) if not value]
        add(q, "Not determined: the " + " and ".join(missing) + " of the lights "
               + ("has" if len(missing) == 1 else "have") + " not been measured. " + rule,
            NOT_DETERMINED, UNKNOWN, measure_v if not o.volts else measure_i)
        if not o.volts and not o.milliamps and measure_i not in needed:
            needed.append(measure_i)
    elif kind == "rgb" and o.milliamps > USB2_LIMIT_MA - 50:
        add(q, f"No, not from one USB port. The pad was measured at {o.milliamps} mA. With standard "
               "RGB the current is set by the LEDs' own resistors, and the controller board needs "
               f"some too, which together is more than a USB 2.0 port may supply ({USB2_LIMIT_MA} mA).",
            BY_YOU, KNOWN)
    else:
        if kind == "addressable":
            extra = (f" The pad was measured at {o.milliamps} mA; the controller board holds "
                     f"addressable LEDs to about {LED_BUDGET_MA} mA by dimming, so it stays inside "
                     f"what a USB 2.0 port may supply ({USB2_LIMIT_MA} mA).")
        else:
            extra = (f" The pad was measured at {o.milliamps} mA on full white, which leaves room "
                     f"for the controller board within a USB 2.0 port's {USB2_LIMIT_MA} mA.")
        add(q, f"Yes, on these conditions. The lights were measured at {o.volts:g} V, which is the "
               "5 V the controller supplies." + extra + " " + rule, BY_YOU, KNOWN)

    # Conclusion ------------------------------------------------------------------------------
    f7 = findings[6]
    if e.pad_device or (e.replug == "found" and e.replug_controllable):
        design, conclusion = "none-needed", (
            "No extra hardware is needed: the pad can be controlled through its own lighting interface.")
    elif e.replug == "found":
        design, conclusion = "", (
            "The pad talks to the computer but offers no published lighting interface. It is not "
            "controllable with what is known; no hardware design follows from this yet.")
    elif kind in ("rgb-minus", "clocked", "onboard"):
        design, conclusion = "unsupported", (
            "The controller designed in this project does not fit this pad as it is (finding 6). "
            "Nothing should be wired on the basis of this report.")
    elif o.volts and not volts_ok:
        design, conclusion = "unsupported", (
            f"The lights are not 5 V ({o.volts:g} V measured), so the USB-powered controller "
            "designed in this project must not be connected.")
    elif cable == "power" and kind in ("addressable", "rgb") and f7.status == KNOWN and f7.answer.startswith("Yes"):
        design = kind
        conclusion = (
            "The pad's own controller cannot be reached, and its lights can be driven by an add-on "
            "controller board. Design to build: "
            + ("A, for three-wire addressable LEDs." if kind == "addressable"
               else "B, for four-wire RGB with a shared plus.")
            + " This is a design on paper until the colour check shows the real LEDs following it.")
    elif kind == "rgb" and f7.status == KNOWN and f7.answer.startswith("No"):
        design, conclusion = "unsupported", (
            "The pad draws too much for a USB-powered controller of this design (finding 7).")
    else:
        design = ""
        conclusion = ("Not decided yet. The findings above are not complete enough to choose a "
                      "controller design, and nothing should be bought or wired until they are.")
    if e.board:
        conclusion += f" An add-on controller board is connected: {e.board}"
    return Report(findings, design, conclusion, needed)


def _on(when: str) -> str:
    return f" on {when}" if when else ""


# -- the controller designs --------------------------------------------------------------

@dataclass(frozen=True)
class Part:
    quantity: str
    name: str
    purpose: str
    required: bool = True


@dataclass(frozen=True)
class Design:
    key: str
    title: str
    parts: tuple[Part, ...]
    connections: tuple[tuple[str, str], ...]        # (from, to)
    specifications: tuple[str, ...]


COMMON_SPECS = (
    f"Supply: 5 V from the computer's USB port, passed on at the Pico's VBUS pin. One USB 2.0 "
    f"port may supply {USB2_LIMIT_MA} mA in total.",
    f"Current budget: {LED_BUDGET_MA} mA for the lights, {BOARD_RESERVE_MA} mA kept back for the board.",
    "Pico outputs: 3.3 V logic. No Pico pin is connected to more than 5 V, and no light is "
    "powered from a Pico data pin.",
)

DESIGNS: dict[str, Design] = {d.key: d for d in (
    Design(
        "addressable", "Design A · three-wire addressable LEDs (5 V)",
        (Part("1", "Raspberry Pi Pico (RP2040), with a USB data cable", "the programmable controller"),
         Part("1", "330 Ω resistor", "in the data line, protects the first LED's input"),
         Part("1", "74AHCT125 level shifter", "lifts the Pico's 3.3 V data signal to 5 V", False),
         Part("1", "470–1000 µF capacitor, 6.3 V or more", "steadies the 5 V at the lights", False)),
        (("Pico VBUS (pin 40)", "lights 5V"),
         ("Pico GND (pin 38)", "lights GND"),
         ("Pico GP0 (pin 1)", "74AHCT125 input (1A)"),
         ("74AHCT125 output (1Y)", "330 Ω resistor, then lights DIN"),
         ("74AHCT125 VCC", "Pico VBUS (5 V)"),
         ("74AHCT125 GND and enable (1OE)", "Pico GND"),
         ("Capacitor + / −", "lights 5V / GND, close to the lights (mind the polarity)")),
        COMMON_SPECS + (
            "Data: one wire at 800 kHz (WS2812-type timing). The LEDs expect a “high” of at least "
            "0.7 × 5 V = 3.5 V, which is why the level shifter is recommended.",
            "Each LED: up to about 60 mA on full white (about 20 mA per colour) and about 1 mA "
            "when dark. The board dims a frame that would exceed the budget.",
            "Up to 300 LEDs can be addressed; brightness falls as the number grows, because the "
            "budget is shared.")),
    Design(
        "rgb", "Design B · four-wire RGB with a shared plus (5 V)",
        (Part("1", "Raspberry Pi Pico (RP2040), with a USB data cable", "the programmable controller"),
         Part("3", "logic-level N-channel MOSFET (for example IRLB8721 or AO3400)",
              "switches one colour each"),
         Part("3", "220 Ω resistor", "between each Pico pin and its MOSFET gate"),
         Part("3", "10 kΩ resistor", "gate to ground, keeps the lights off while the board starts")),
        (("Lights + (5V)", "Pico VBUS (pin 40)"),
         ("Lights R", "MOSFET 1 drain"),
         ("Lights G", "MOSFET 2 drain"),
         ("Lights B", "MOSFET 3 drain"),
         ("All three MOSFET sources", "Pico GND (pin 38)"),
         ("Pico GP2 (pin 4)", "220 Ω, then MOSFET 1 gate (red)"),
         ("Pico GP3 (pin 5)", "220 Ω, then MOSFET 2 gate (green)"),
         ("Pico GP4 (pin 6)", "220 Ω, then MOSFET 3 gate (blue)"),
         ("Each gate", "10 kΩ to GND")),
        COMMON_SPECS + (
            "Dimming: each colour is switched 1000 times a second (PWM) with 65 536 brightness steps.",
            "MOSFETs must switch fully on with 3.3 V at the gate (“logic-level”). Each carries at "
            "most the current of one colour of the pad.",
            "The LED current is set by the resistors already in series with the LEDs. They stay "
            "where they are; the controller does not limit this current.",
            f"Usable only if the pad measures no more than {USB2_LIMIT_MA - 50} mA on full white.")),
)}

SAFE_CONNECTION_STEPS = (
    "Finish the investigation first. Wire nothing while a finding the design depends on is still "
    "“Not determined”.",
    "Unplug the mouse pad from the computer before opening it or touching any wire.",
    "Disconnect the pad's original controller from the light lines (cut or unsolder them at its "
    "board). Two controllers must never drive the same line.",
    "Build the controller with the Pico unplugged, following the connection list exactly. Check "
    "plus and ground twice: swapping them destroys LEDs.",
    "Before connecting the lights, plug in the Pico alone and let this app set it up. Its outputs "
    "stay off until it has been told what is wired to it.",
    "Unplug again, connect the lights, plug in, and run the colour check in Diagnostics. Start "
    "at low brightness.",
    "If anything gets warm, smells, flickers badly or the computer reports a USB power problem, "
    "unplug at once.",
)
