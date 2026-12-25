"""Test support.

Everything here exists ONLY for the automated tests.  The application itself
never loads these stand-ins: it talks to real hardware or reports that there is
none.  The stand-ins let the protocol code be checked byte-for-byte on a machine
with no USB devices attached.
"""
from __future__ import annotations

import importlib.util
import os
import select
import sys
import threading
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

import hid_descriptor as hd  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def reference_descriptor_bytes() -> bytes:
    text = (FIXTURES / "lamparray_reference_descriptor.hex").read_text()
    hexdata = "".join(line for line in text.splitlines() if not line.startswith("#"))
    return bytes.fromhex(hexdata)


class ReferenceLampArray:
    """Behaves like Microsoft's reference LampArray firmware (ArduinoHidForWindows).

    Report layout (packed, little-endian), IDs 1..6 as in the reference descriptor.
    """

    def __init__(self, lamp_count: int = 20, kind: int = 4, min_interval_us: int = 33000):
        self.lamp_count = lamp_count
        self.kind = kind
        self.min_interval_us = min_interval_us
        self.autonomous = True
        self.last_lamp_requested = 0
        self.pending = [(0, 0, 0, 0)] * lamp_count     # written, not yet shown
        self.shown = [(0, 0, 0, 0)] * lamp_count       # what the LEDs display
        self.log: list[bytes] = []
        self.feature_len = 51                          # largest report (id 4) + ID byte

    # -- HidIO ---------------------------------------------------------------
    def get_feature_report(self, report_id: int, length: int) -> bytes:
        assert length >= self.feature_len, "host must offer the largest feature report size"
        if report_id == 1:
            out = bytes([1]) + self.lamp_count.to_bytes(2, "little")
            for v in (300000, 100000, 2000, self.kind, self.min_interval_us):
                out += v.to_bytes(4, "little")
        elif report_id == 3:
            i = self.last_lamp_requested
            out = bytes([3]) + i.to_bytes(2, "little")
            for v in (i * 10000, 5000, 0, 4000, 0x02):  # x, y, z, latency, purposes
                out += v.to_bytes(4, "little")
            out += bytes([0xFF, 0xFF, 0xFF, 0x01, 0x01, 0x00])
            self.last_lamp_requested = (i + 1) % self.lamp_count
        else:
            raise OSError(f"no readable feature report {report_id}")
        return out.ljust(length, b"\x00")

    def send_feature_report(self, data: bytes) -> None:
        data = bytes(data)
        self.log.append(data)
        rid = data[0]
        if rid == 2:
            lamp = int.from_bytes(data[1:3], "little")
            self.last_lamp_requested = lamp if lamp < self.lamp_count else 0
        elif rid == 4:
            count, flags = data[1], data[2]
            ids = [int.from_bytes(data[3 + 2 * i:5 + 2 * i], "little") for i in range(8)]
            colors = [tuple(data[19 + 4 * i:23 + 4 * i]) for i in range(8)]
            for i in range(min(count, 8)):
                if ids[i] < self.lamp_count:
                    self.pending[ids[i]] = colors[i]
            if flags & 1:
                self._commit()
        elif rid == 5:
            flags = data[1]
            start = int.from_bytes(data[2:4], "little")
            end = int.from_bytes(data[4:6], "little")
            color = tuple(data[6:10])
            if start <= end < self.lamp_count:
                for i in range(start, end + 1):
                    self.pending[i] = color
                if flags & 1:
                    self._commit()
        elif rid == 6:
            self.autonomous = bool(data[1])
        else:
            raise OSError(f"no writable feature report {rid}")

    def write(self, data: bytes) -> None:
        raise OSError("the reference device has no output reports")

    def _commit(self) -> None:
        if not self.autonomous:   # host updates are ignored in autonomous mode
            self.shown = list(self.pending)


@pytest.fixture
def reference_descriptor() -> hd.ReportDescriptor:
    return hd.parse(reference_descriptor_bytes())


@pytest.fixture
def reference_device() -> ReferenceLampArray:
    return ReferenceLampArray()


# ---------------------------------------------------------------------------
# The add-on controller's firmware, run under ordinary Python
# ---------------------------------------------------------------------------

FIRMWARE = ROOT / "firmware" / "pico_circuitpython" / "code.py"


class Recorder:
    def __init__(self):
        self.neopixel: list[bytes] = []
        self.pwm: dict[str, "FakePwm"] = {}


class FakePwm:
    def __init__(self, pin, frequency=0, duty_cycle=0):
        self.pin, self.frequency, self.duty_cycle, self.released = pin, frequency, duty_cycle, False

    def deinit(self):
        self.released = True


@pytest.fixture
def firmware(monkeypatch):
    """Load the board firmware under ordinary Python with stand-ins for the board's modules."""
    rec = Recorder()

    def module(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        monkeypatch.setitem(sys.modules, name, m)
        return m

    module("board", GP0="GP0", GP2="GP2", GP3="GP3", GP4="GP4")

    class DigitalInOut:
        def __init__(self, pin):
            self.pin, self.direction = pin, None

        def deinit(self):
            pass

    module("digitalio", DigitalInOut=DigitalInOut,
           Direction=types.SimpleNamespace(OUTPUT="out"))
    module("microcontroller", nvm=bytearray(4096))
    module("neopixel_write",
           neopixel_write=lambda pin, buf: rec.neopixel.append(bytes(buf)))

    def pwm_out(pin, frequency=0, duty_cycle=0):
        rec.pwm[pin] = FakePwm(pin, frequency, duty_cycle)
        return rec.pwm[pin]

    module("pwmio", PWMOut=pwm_out)
    module("supervisor", runtime=types.SimpleNamespace(autoreload=True))
    module("usb_cdc", console=None)
    spec = importlib.util.spec_from_file_location("pico_firmware", FIRMWARE)
    fw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fw)
    fw.recorder = rec
    return fw


class PtyBoard:
    """The real firmware behind a real OS serial device (a pseudo-terminal)."""

    def __init__(self, fw):
        import tty
        self.firmware = fw
        self.nvm = bytearray(4096)
        self.board = fw.Controller(self.nvm)
        self.master, self.slave = os.openpty()
        tty.setraw(self.master)
        tty.setraw(self.slave)
        self.port = os.ttyname(self.slave)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        os.write(self.master, b"\r\nAuto-reload is off.\r\ncode.py output:\r\n")   # boot chatter
        pending = b""
        while not self._stop.is_set():       # the same loop as the firmware's main()
            try:
                ready, _, _ = select.select([self.master], [], [], 0.002)
                chunk = os.read(self.master, 4096) if ready else b""
            except (OSError, ValueError):
                return
            pending += chunk
            while b"\n" in pending:
                raw, pending = pending.split(b"\n", 1)
                reply = self.board.handle(raw.strip().decode("ascii"))
                if reply:
                    os.write(self.master, (reply + "\r\n").encode())
            self.board.tick()

    def close(self) -> None:
        self._stop.set()
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass


@pytest.fixture
def pty_board(firmware):
    if not hasattr(os, "openpty"):
        pytest.skip("needs a pseudo-terminal")
    board = PtyBoard(firmware)
    yield board
    board.close()


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def pump(qapp):
    """Run the Qt event loop until a condition holds."""
    def run(condition, timeout: float = 6.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            qapp.processEvents()
            if condition():
                return True
            time.sleep(0.01)
        return bool(condition())
    return run
