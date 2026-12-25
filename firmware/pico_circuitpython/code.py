# Mouse Pad RGB Controller - add-on controller board firmware
# For a Raspberry Pi Pico (RP2040) running CircuitPython 9 or newer.
# Copy this file onto the CIRCUITPY drive as "code.py".
#
# The board listens on its USB serial port for the commands sent by the
# Windows app and drives the mouse pad's LEDs.
#
#   Addressable LEDs (WS2812 / SK6812 / NeoPixel, 3 wires): data on GP0.
#   Non-addressable RGB (4 wires): red, green, blue MOSFET gates on GP2, GP3, GP4.
#
# Until the app has told the board which kind of LEDs are connected, every
# output stays off.

import time

import binascii
import board
import digitalio
import microcontroller
import neopixel_write
import pwmio
import supervisor
import usb_cdc

FW_VERSION = 1
DATA_PIN = board.GP0
PWM_PINS = (board.GP2, board.GP3, board.GP4)

MAX_LEDS = 300
MAX_FPS = 30
# Stay inside what one USB 2.0 port may supply (500 mA) with margin for the board.
CURRENT_LIMIT_MA = 400
MA_PER_CHANNEL = 20     # one colour of one WS2812-class LED at full brightness
IDLE_MA_PER_LED = 1

TYPES = ("none", "ws2812", "pwm")
ORDERS = ("GRB", "RGB", "BRG", "RBG", "GBR", "BGR")
NVM_MAGIC = 0xA5


class Controller:
    def __init__(self, nvm):
        self.nvm = nvm
        self.led_type = "none"
        self.count = 0
        self.order = "GRB"
        self.boot = (0, 0, 0)
        self._pin = None
        self._pwm = None
        self._out = None
        self._load()
        self._setup_outputs()
        if self.led_type != "none":
            self.fill(self.boot)

    # -- settings kept in the board's non-volatile memory ----------------------
    def _load(self):
        nvm = self.nvm
        if nvm is None or len(nvm) < 9 or nvm[0] != NVM_MAGIC:
            return
        led_type, count, order = nvm[1], nvm[2] | (nvm[3] << 8), nvm[4]
        if led_type >= len(TYPES) or order >= len(ORDERS) or count > MAX_LEDS:
            return
        self.led_type = TYPES[led_type]
        self.count = count
        self.order = ORDERS[order]
        self.boot = (nvm[5], nvm[6], nvm[7])

    def _save(self):
        if self.nvm is None:
            return
        data = bytes((NVM_MAGIC, TYPES.index(self.led_type), self.count & 0xFF,
                      self.count >> 8, ORDERS.index(self.order),
                      self.boot[0], self.boot[1], self.boot[2], 0))
        if bytes(self.nvm[0:9]) != data:      # avoid wearing the flash for nothing
            self.nvm[0:9] = data

    # -- outputs ---------------------------------------------------------------
    def _release(self):
        if self._pin is not None:
            self._pin.deinit()
            self._pin = None
        if self._pwm is not None:
            for p in self._pwm:
                p.deinit()
            self._pwm = None
        self._out = None

    def _setup_outputs(self):
        self._release()
        if self.led_type == "ws2812":
            self._pin = digitalio.DigitalInOut(DATA_PIN)
            self._pin.direction = digitalio.Direction.OUTPUT
            self._out = bytearray(3 * self.count)
        elif self.led_type == "pwm":
            self._pwm = [pwmio.PWMOut(p, frequency=1000, duty_cycle=0) for p in PWM_PINS]

    def show(self, rgb):
        """rgb: bytes, one R,G,B triple per LED (a single triple for pwm)."""
        if self.led_type == "ws2812":
            if len(rgb) != 3 * self.count:
                raise ValueError("expected %d bytes" % (3 * self.count))
            # Dim the whole frame if it would draw more than the USB budget.
            budget = CURRENT_LIMIT_MA - IDLE_MA_PER_LED * self.count
            draw = sum(rgb) * MA_PER_CHANNEL / 255
            factor = 1.0
            if draw > budget:
                factor = budget / draw if budget > 0 else 0.0
            r_at = self.order.index("R")
            g_at = self.order.index("G")
            b_at = self.order.index("B")
            out = self._out
            if factor >= 1.0:
                for i in range(0, len(rgb), 3):
                    out[i + r_at] = rgb[i]
                    out[i + g_at] = rgb[i + 1]
                    out[i + b_at] = rgb[i + 2]
            else:
                for i in range(0, len(rgb), 3):
                    out[i + r_at] = int(rgb[i] * factor)
                    out[i + g_at] = int(rgb[i + 1] * factor)
                    out[i + b_at] = int(rgb[i + 2] * factor)
            neopixel_write.neopixel_write(self._pin, out)
        elif self.led_type == "pwm":
            if len(rgb) != 3:
                raise ValueError("expected 3 bytes")
            for channel in range(3):
                self._pwm[channel].duty_cycle = rgb[channel] * 257
        else:
            raise ValueError("not configured")

    def fill(self, color):
        n = self.count if self.led_type == "ws2812" else 1
        self.show(bytes(color) * n)

    # -- protocol --------------------------------------------------------------
    def hello(self):
        return "OK MPRGB fw=%d type=%s count=%d order=%s limit=%d maxleds=%d maxfps=%d" % (
            FW_VERSION, self.led_type, self.count, self.order,
            CURRENT_LIMIT_MA, MAX_LEDS, MAX_FPS)

    def handle(self, line):
        parts = line.split()
        if not parts:
            return None
        command = parts[0].upper()
        try:
            if command == "MPL?":
                return self.hello()
            if command == "F":
                self.show(binascii.unhexlify(parts[1]))
                return "OK"
            if command == "OFF":
                if self.led_type != "none":
                    self.fill((0, 0, 0))
                return "OK"
            if command == "CFG":
                led_type, count, order = parts[1].lower(), int(parts[2]), parts[3].upper()
                if led_type not in TYPES or order not in ORDERS:
                    return "ERR unknown type or order"
                if led_type == "ws2812" and not 1 <= count <= MAX_LEDS:
                    return "ERR count out of range"
                if led_type == "pwm":
                    count = 1
                elif led_type == "none":
                    count = 0
                self.led_type, self.count, self.order = led_type, count, order
                self._setup_outputs()
                self._save()
                if self.led_type != "none":
                    self.fill((0, 0, 0))
                return self.hello()
            if command == "BOOT":
                color = (int(parts[1]), int(parts[2]), int(parts[3]))
                if min(color) < 0 or max(color) > 255:
                    return "ERR colour out of range"
                self.boot = color
                self._save()
                return "OK"
        except (ValueError, IndexError) as exc:
            return "ERR " + str(exc)
        return "ERR unknown command"


def main():
    supervisor.runtime.autoreload = False     # Windows touching the drive must not restart us
    serial = usb_cdc.console
    controller = Controller(microcontroller.nvm)
    pending = b""
    while True:
        waiting = serial.in_waiting if serial is not None else 0
        if not waiting:
            time.sleep(0.002)
            continue
        pending += serial.read(waiting)
        while b"\n" in pending:
            raw, pending = pending.split(b"\n", 1)
            try:
                reply = controller.handle(str(raw.strip(), "ascii"))
            except Exception as exc:          # never let a bad line stop the lights
                reply = "ERR " + repr(exc)
            if reply:
                serial.write((reply + "\r\n").encode("ascii"))
        if len(pending) > 8192:               # a line this long is not ours
            pending = b""


if __name__ == "__main__":
    main()
