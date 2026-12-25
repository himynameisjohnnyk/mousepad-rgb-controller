"""Driver for the add-on controller board (Raspberry Pi Pico + firmware in ./firmware).

Used when a mouse pad only takes power from USB and has nothing inside that a
computer can talk to.  The board is wired to the pad's LEDs and speaks a small
text protocol over its USB serial port:

    MPL?                      -> OK MPRGB fw=1 type=ws2812 count=30 order=GRB limit=400 maxleds=300 maxfps=30
    CFG <type> <count> <order>-> OK ...        (type: ws2812 | pwm | none)
    F <hex RGB bytes>         -> OK            (one RGB triple per LED; one triple for pwm)
    BOOT <r> <g> <b>          -> OK            (colour shown at power-up, before the app runs)
    OFF                       -> OK

Every command is answered, so the app knows the board received it.  That is
still not proof that the LEDs lit up; see diagnostics.py.
"""
from __future__ import annotations

import os
import shutil
import string
import sys
from dataclasses import dataclass
from pathlib import Path

from settings import resource_path
from usb_communication import SerialTransport, TransportError

PROTOCOL = "mprgb-serial"
HELLO = "MPL?"
SIGNATURE = "OK MPRGB"

LED_TYPES = {
    "ws2812": "Addressable LEDs (WS2812 / SK6812 / NeoPixel: 3 wires)",
    "pwm": "Non-addressable RGB (4 wires: +, R, G, B)",
    "none": "Not configured (outputs off)",
}
COLOR_ORDERS = ("GRB", "RGB", "BRG", "RBG", "GBR", "BGR")

RGB = tuple[int, int, int]


class ControllerError(TransportError):
    pass


@dataclass
class ControllerInfo:
    firmware: int = 0
    led_type: str = "none"
    count: int = 0
    order: str = "GRB"
    limit_ma: int = 0
    max_leds: int = 0
    max_fps: int = 30

    @property
    def zones(self) -> int:
        if self.led_type == "ws2812":
            return self.count
        return 1 if self.led_type == "pwm" else 0

    @property
    def configured(self) -> bool:
        return self.zones > 0


def parse_hello(reply: str) -> ControllerInfo:
    """Parse the board's identification line.  Raises ControllerError if it is not ours."""
    if not reply.startswith(SIGNATURE):
        raise ControllerError("The device did not identify itself as a controller board.")
    fields: dict[str, str] = {}
    for token in reply[len(SIGNATURE):].split():
        key, sep, value = token.partition("=")
        if sep:
            fields[key] = value
    try:
        info = ControllerInfo(
            firmware=int(fields.get("fw", "0")),
            led_type=fields.get("type", "none"),
            count=int(fields.get("count", "0")),
            order=fields.get("order", "GRB"),
            limit_ma=int(fields.get("limit", "0")),
            max_leds=int(fields.get("maxleds", "0")),
            max_fps=max(1, int(fields.get("maxfps", "30"))),
        )
    except ValueError as exc:
        raise ControllerError(f"Unreadable reply from the controller board: {reply!r}") from exc
    if info.led_type not in LED_TYPES or info.order not in COLOR_ORDERS or info.count < 0:
        raise ControllerError(f"Unexpected values from the controller board: {reply!r}")
    return info


def encode_frame(frame: list[RGB]) -> str:
    return "F " + bytes(c for rgb in frame for c in rgb).hex()


class ExternalController:
    def __init__(self, transport: SerialTransport):
        self.transport = transport
        self.info = ControllerInfo()

    def _ok(self, command: str, timeout: float = 1.0) -> str:
        reply = self.transport.request(command, timeout)
        if not reply.startswith("OK"):
            raise ControllerError(f"The controller board rejected “{command.split()[0]}”: {reply}")
        return reply

    def handshake(self, timeout: float = 2.5) -> ControllerInfo:
        """Ask the board to identify itself.  Sends nothing else."""
        self.transport.drain()
        reply = self.transport.request(
            HELLO, timeout, accept=lambda line: line.startswith(("OK MPRGB", "ERR")))
        self.info = parse_hello(reply)
        return self.info

    def configure(self, led_type: str, count: int, order: str = "GRB") -> ControllerInfo:
        if led_type not in LED_TYPES:
            raise ValueError("unknown LED type")
        if order not in COLOR_ORDERS:
            raise ValueError("unknown colour order")
        limit = self.info.max_leds or 300
        if led_type == "ws2812" and not 1 <= count <= limit:
            raise ValueError(f"LED count must be between 1 and {limit}")
        if led_type != "ws2812":
            count = 1 if led_type == "pwm" else 0
        self._ok(f"CFG {led_type} {count} {order}", 2.0)
        return self.handshake()

    def show(self, frame: list[RGB]) -> None:
        zones = self.info.zones
        if zones == 0:
            raise ControllerError("The controller board has not been told what LEDs it drives yet.")
        if len(frame) != zones:
            raise ValueError(f"expected {zones} colours, got {len(frame)}")
        self._ok(encode_frame(frame))

    def set_boot_color(self, color: RGB) -> None:
        self._ok(f"BOOT {color[0]} {color[1]} {color[2]}", 2.0)

    def off(self) -> None:
        self._ok("OFF")


# ---------------------------------------------------------------------------
# Putting the firmware on a board
# ---------------------------------------------------------------------------

FIRMWARE_FILE = "firmware/pico_circuitpython/code.py"


def firmware_source() -> Path:
    return resource_path(FIRMWARE_FILE)


def find_circuitpython_drives() -> list[Path]:
    """Drives that are a CircuitPython board (they carry a boot_out.txt saying so)."""
    if sys.platform == "win32":
        roots = [Path(f"{letter}:\\") for letter in string.ascii_uppercase[3:]]
    else:
        roots = [p for base in ("/media", "/run/media", "/Volumes") if os.path.isdir(base)
                 for p in Path(base).glob("**/CIRCUITPY")]
    found = []
    for root in roots:
        try:
            marker = root / "boot_out.txt"
            if marker.is_file() and "CircuitPython" in marker.read_text(errors="replace")[:400]:
                found.append(root)
        except OSError:
            continue
    return found


def firmware_installed(drive: Path) -> bool:
    try:
        return (drive / "code.py").read_bytes() == firmware_source().read_bytes()
    except OSError:
        return False


def install_firmware(drive: Path) -> Path:
    """Copy the controller program onto a CircuitPython board.  Keeps a backup of any
    different code.py that was already there."""
    source = firmware_source()
    if not source.is_file():
        raise ControllerError("The controller program is missing from this installation.")
    target = drive / "code.py"
    try:
        if target.is_file() and target.read_bytes() != source.read_bytes():
            shutil.copyfile(target, drive / "code_before_mousepad_rgb.py")
        shutil.copyfile(source, target)
    except OSError as exc:
        raise ControllerError(f"Could not write to {drive}: {exc}") from exc
    return target
