# Mouse Pad RGB Controller - add-on controller board firmware
# For a Raspberry Pi Pico (RP2040) running CircuitPython 9 or newer.
# Copy this file onto the CIRCUITPY drive as "code.py".
#
# The board listens on its USB serial port for the commands sent by the
# Windows app and drives the mouse pad's LEDs.  It runs the lighting effects
# itself: the app says which look it wants (colour, brightness, effect, speed,
# custom colours) and the board keeps animating it, also while the app is
# closed.  A saved look comes back by itself whenever the board gets power.
#
#   Addressable LEDs (WS2812 / SK6812 / NeoPixel, 3 wires): data on GP0.
#   Non-addressable RGB (4 wires): red, green, blue MOSFET gates on GP2, GP3, GP4.
#
# Until the app has told the board which kind of LEDs are connected, every
# output stays off.
#
# Commands (one per line, each one is answered with "OK ..." or "ERR ..."):
#
#   MPL?                       who are you / what do you drive
#   CFG <type> <count> <order> what is wired to the board (ws2812 | pwm | none)
#   COLOR <r> <g> <b>          the main colour, 0-255 each
#   BRIGHT <0-100>             brightness in percent
#   SPEED <1-100>              effect speed
#   EFFECT <name>              static breathing pulse rainbow wave transition
#                              sequence gradient fade flow
#   COLORS <rrggbb,rrggbb,..>  the custom colour list (1-16 colours)
#   PATTERN <hex RGB bytes>    a custom colour for every LED, shown steadily
#   SAVE                       remember the current look for the next power-up
#   STAT?                      what the board is doing right now
#   F <hex RGB bytes>          show exactly this frame (the app is animating)
#   OFF                        all LEDs off
#   BOOT <r> <g> <b>           (firmware 1) steady colour for the next power-up

import math
import time

import binascii
import board
import digitalio
import microcontroller
import neopixel_write
import pwmio
import supervisor
import usb_cdc

FW_VERSION = 2
DATA_PIN = board.GP0
PWM_PINS = (board.GP2, board.GP3, board.GP4)

MAX_LEDS = 300
MAX_FPS = 30
FRAME_NS = 1000000000 // MAX_FPS
# The app changes a look with several commands in a row (colour, brightness, effect...).
# Drawing waits this long after the last one, so a half-changed look is never shown.
SETTLE_NS = 30000000
# Stay inside what one USB 2.0 port may supply (500 mA) with margin for the board.
CURRENT_LIMIT_MA = 400
MA_PER_CHANNEL = 20     # one colour of one WS2812-class LED at full brightness
IDLE_MA_PER_LED = 1

TYPES = ("none", "ws2812", "pwm")
ORDERS = ("GRB", "RGB", "BRG", "RBG", "GBR", "BGR")
EFFECTS = ("static", "breathing", "pulse", "rainbow", "wave", "transition", "sequence",
           "gradient", "fade", "flow", "pattern")
ANIMATED = ("breathing", "pulse", "rainbow", "wave", "transition", "sequence", "fade", "flow")
MAX_COLORS = 16
NVM_MAGIC_1 = 0xA5      # firmware 1: LED set-up and a steady power-up colour
NVM_MAGIC_2 = 0xA6      # firmware 2: LED set-up and a whole look
NVM_SIZE_2 = 12 + 3 * MAX_COLORS


# -- colour arithmetic.  The Windows app's preview uses the same formulas. ------

def period_us(speed):
    """Speed 1 (slowest) .. 100 (fastest) -> length of one cycle, 12 s .. 0.6 s, in microseconds."""
    speed = max(1, min(100, speed))
    return max(1, int(12000000.0 * math.pow(0.05, (speed - 1) / 99.0)))


def scale(color, factor):
    if factor <= 0.0:
        return (0, 0, 0)
    if factor >= 1.0:
        return color
    return (int(color[0] * factor + 0.5), int(color[1] * factor + 0.5), int(color[2] * factor + 0.5))


def mix(a, b, t):
    if t <= 0.0:
        return a
    if t >= 1.0:
        return b
    return (int(a[0] + (b[0] - a[0]) * t + 0.5),
            int(a[1] + (b[1] - a[1]) * t + 0.5),
            int(a[2] + (b[2] - a[2]) * t + 0.5))


def hue(h):
    """A fully saturated colour; h runs 0..1 around the colour wheel."""
    h = h - int(h)
    if h < 0.0:
        h += 1.0
    x = h * 6.0
    i = int(x)
    f = x - i
    q = 1.0 - f
    i %= 6
    if i == 0:
        r, g, b = 1.0, f, 0.0
    elif i == 1:
        r, g, b = q, 1.0, 0.0
    elif i == 2:
        r, g, b = 0.0, 1.0, f
    elif i == 3:
        r, g, b = 0.0, q, 1.0
    elif i == 4:
        r, g, b = f, 0.0, 1.0
    else:
        r, g, b = 1.0, 0.0, q
    return (int(r * 255 + 0.5), int(g * 255 + 0.5), int(b * 255 + 0.5))


def sample(colors, position, wrap):
    """Colour at position (0..1) along the list; wrap blends the end back to the start."""
    n = len(colors)
    if n == 0:
        return (0, 0, 0)
    if n == 1:
        return colors[0]
    if wrap:
        position = position - int(position)
        if position < 0.0:
            position += 1.0
        x = position * n
        i = min(int(x), n - 1)
        return mix(colors[i], colors[(i + 1) % n], x - i)
    position = max(0.0, min(1.0, position))
    x = position * (n - 1)
    i = min(int(x), n - 2)
    return mix(colors[i], colors[i + 1], x - i)


def parse_hex_colors(text):
    out = []
    for part in text.split(","):
        raw = binascii.unhexlify(part.strip())
        if len(raw) != 3:
            raise ValueError("colours are six hex digits each")
        out.append((raw[0], raw[1], raw[2]))
    if not 1 <= len(out) <= MAX_COLORS:
        raise ValueError("between 1 and %d colours" % MAX_COLORS)
    return out


class Controller:
    def __init__(self, nvm, now_ns=None):
        self.nvm = nvm
        self.led_type = "none"
        self.count = 0
        self.order = "GRB"
        # The look the board is asked to show.
        self.effect = "static"
        self.bright = 100
        self.speed = 50
        self.color = (0, 0, 0)
        self.colors = [(0, 0, 0)]
        self.pattern = b""
        # What it is doing.
        self.mode = "unset"              # unset | board | host | off
        self.frames = 0
        self.ma = 0                      # estimated LED current of the last frame
        self.dim = 100                   # percent the last frame was scaled to for the USB budget
        self.fps = 0
        self._fps_count = 0
        self._fps_since = 0
        self._dirty = True
        self._last_ns = 0
        self._hold_ns = 0                # no drawing before this time
        self._started_ns = time.monotonic_ns() if now_ns is None else now_ns
        self._epoch_ns = self._started_ns
        self._pin = None
        self._pwm = None
        self._out = None
        self._load()
        self._setup_outputs()
        if self.led_type != "none":
            self.mode = "board"

    @property
    def zones(self):
        if self.led_type == "ws2812":
            return self.count
        return 1 if self.led_type == "pwm" else 0

    # -- settings kept in the board's non-volatile memory ----------------------
    def _load(self):
        nvm = self.nvm
        if nvm is None or len(nvm) < 9 or nvm[0] not in (NVM_MAGIC_1, NVM_MAGIC_2):
            return
        led_type, count, order = nvm[1], nvm[2] | (nvm[3] << 8), nvm[4]
        if led_type >= len(TYPES) or order >= len(ORDERS) or count > MAX_LEDS:
            return
        self.led_type = TYPES[led_type]
        self.count = count
        self.order = ORDERS[order]
        if nvm[0] == NVM_MAGIC_1:                 # written by firmware 1: a steady colour
            self.color = (nvm[5], nvm[6], nvm[7])
            self.colors = [self.color]
            return
        if len(nvm) < NVM_SIZE_2 or nvm[5] >= len(EFFECTS) or EFFECTS[nvm[5]] == "pattern":
            return
        n = nvm[11]
        if nvm[6] > 100 or not 1 <= nvm[7] <= 100 or not 1 <= n <= MAX_COLORS:
            return
        self.effect = EFFECTS[nvm[5]]
        self.bright = nvm[6]
        self.speed = nvm[7]
        self.color = (nvm[8], nvm[9], nvm[10])
        self.colors = [(nvm[12 + 3 * i], nvm[13 + 3 * i], nvm[14 + 3 * i]) for i in range(n)]

    def _save(self):
        if self.nvm is None or len(self.nvm) < NVM_SIZE_2:
            return False
        # A per-LED pattern is too large to keep: the board powers up with the main colour instead.
        effect = "static" if self.effect == "pattern" else self.effect
        data = bytearray(NVM_SIZE_2)
        data[0] = NVM_MAGIC_2
        data[1] = TYPES.index(self.led_type)
        data[2] = self.count & 0xFF
        data[3] = self.count >> 8
        data[4] = ORDERS.index(self.order)
        data[5] = EFFECTS.index(effect)
        data[6] = self.bright
        data[7] = self.speed
        data[8], data[9], data[10] = self.color
        data[11] = len(self.colors)
        for i, c in enumerate(self.colors):
            data[12 + 3 * i], data[13 + 3 * i], data[14 + 3 * i] = c
        if bytes(self.nvm[0:NVM_SIZE_2]) != bytes(data):      # avoid wearing the flash for nothing
            self.nvm[0:NVM_SIZE_2] = bytes(data)
        return True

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

    def _budget(self, total):
        """Scale factor that keeps addressable LEDs inside the USB current budget."""
        budget = CURRENT_LIMIT_MA - IDLE_MA_PER_LED * self.count
        draw = total * MA_PER_CHANNEL / 255
        factor = 1.0
        if draw > budget:
            factor = budget / draw if budget > 0 else 0.0
        self.dim = int(factor * 100 + 0.5)
        self.ma = int(draw * factor + IDLE_MA_PER_LED * self.count + 0.5)
        return factor

    def show(self, rgb):
        """rgb: bytes, one R,G,B triple per LED (a single triple for pwm)."""
        if self.led_type == "ws2812":
            if len(rgb) != 3 * self.count:
                raise ValueError("expected %d bytes" % (3 * self.count))
            # Dim the whole frame if it would draw more than the USB budget.
            factor = self._budget(sum(rgb))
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
            self.dim, self.ma = 100, 0
        else:
            raise ValueError("not configured")

    def fill(self, color):
        """The same colour on every LED (quicker than building a whole frame)."""
        if self.led_type != "ws2812":
            self.show(bytes(color))
            return
        factor = self._budget((color[0] + color[1] + color[2]) * self.count)
        if factor < 1.0:
            color = (int(color[0] * factor), int(color[1] * factor), int(color[2] * factor))
        one = bytearray(3)
        one[self.order.index("R")] = color[0]
        one[self.order.index("G")] = color[1]
        one[self.order.index("B")] = color[2]
        self._out[:] = bytes(one) * self.count
        neopixel_write.neopixel_write(self._pin, self._out)

    # -- the effects, run on the board -----------------------------------------
    def _render(self, elapsed_us):
        effect = self.effect
        n = self.zones
        level = self.bright / 100.0
        colors = self.colors
        period = period_us(self.speed)
        phase = (elapsed_us % period) / period      # whole numbers, so it never drifts
        step = elapsed_us // period

        if effect in ("wave", "gradient", "flow", "pattern") and n > 1:
            buf = bytearray(3 * n)
            for i in range(n):
                if effect == "wave":
                    c = hue(phase + i / n)
                elif effect == "flow":
                    c = sample(colors, phase + i / n, True)
                elif effect == "gradient":
                    c = sample(colors, i / (n - 1), False)
                else:
                    c = (self.pattern[3 * i], self.pattern[3 * i + 1], self.pattern[3 * i + 2])
                c = scale(c, level)
                buf[3 * i] = c[0]
                buf[3 * i + 1] = c[1]
                buf[3 * i + 2] = c[2]
            self.show(buf)
            return

        if effect == "breathing":
            c = scale(self.color, 0.03 + 0.97 * (0.5 - 0.5 * math.cos(2 * math.pi * phase)))
        elif effect == "pulse":
            c = scale(self.color, math.exp(-5.0 * phase))
        elif effect in ("rainbow", "wave"):
            c = hue(phase)
        elif effect in ("transition", "flow"):
            c = sample(colors, phase, True)
        elif effect == "sequence":
            c = colors[step % len(colors)]
        elif effect == "fade":
            c = scale(colors[step % len(colors)], 0.5 - 0.5 * math.cos(2 * math.pi * phase))
        elif effect == "gradient":
            c = colors[0]
        elif effect == "pattern":
            c = (self.pattern[0], self.pattern[1], self.pattern[2])
        else:
            c = self.color
        self.fill(scale(c, level))

    def tick(self, now_ns=None):
        """Draw the next frame of the board's own look when one is due.  True if it drew."""
        if self.mode != "board" or self.led_type == "none":
            return False
        if now_ns is None:
            now_ns = time.monotonic_ns()
        if now_ns < self._hold_ns:
            return False
        if not self._dirty:
            if self.effect not in ANIMATED or now_ns - self._last_ns < FRAME_NS:
                return False
        self._render((now_ns - self._epoch_ns) // 1000)
        self._dirty = False
        self._last_ns = now_ns
        self.frames += 1
        self._fps_count += 1
        if now_ns - self._fps_since >= 1000000000:
            self.fps = self._fps_count if self.effect in ANIMATED else 0
            self._fps_count = 0
            self._fps_since = now_ns
        return True

    def _look_changed(self, restart=False, now_ns=None):
        if now_ns is None:
            now_ns = time.monotonic_ns()
        self.mode = "board" if self.led_type != "none" else "unset"
        self._dirty = True
        self._hold_ns = now_ns + SETTLE_NS
        if restart:
            self._epoch_ns = now_ns

    # -- protocol --------------------------------------------------------------
    def hello(self):
        return "OK MPRGB fw=%d type=%s count=%d order=%s limit=%d maxleds=%d maxfps=%d fx=%s" % (
            FW_VERSION, self.led_type, self.count, self.order,
            CURRENT_LIMIT_MA, MAX_LEDS, MAX_FPS, ",".join(EFFECTS))

    def status(self, now_ns=None):
        if now_ns is None:
            now_ns = time.monotonic_ns()
        return "OK STAT mode=%s fx=%s bright=%d speed=%d fps=%d ma=%d dim=%d up=%d frames=%d" % (
            self.mode, self.effect, self.bright, self.speed, self.fps, self.ma, self.dim,
            (now_ns - self._started_ns) // 1000000000, self.frames)

    def handle(self, line, now_ns=None):
        parts = line.split()
        if not parts:
            return None
        command = parts[0].upper()
        try:
            if command == "MPL?":
                return self.hello()
            if command == "STAT?":
                return self.status(now_ns)
            if command == "F":
                self.show(binascii.unhexlify(parts[1]))
                self.mode = "host"                    # the app animates; the board stops its own
                self.frames += 1
                return "OK"
            if command == "OFF":
                self.mode = "off" if self.led_type != "none" else "unset"
                if self.led_type != "none":
                    self.fill((0, 0, 0))
                return "OK"
            if command == "COLOR":
                color = (int(parts[1]), int(parts[2]), int(parts[3]))
                if min(color) < 0 or max(color) > 255:
                    return "ERR colour out of range"
                self.color = color
                self._look_changed(False, now_ns)
                return "OK"
            if command == "BRIGHT":
                value = int(parts[1])
                if not 0 <= value <= 100:
                    return "ERR brightness is 0 to 100"
                self.bright = value
                self._look_changed(False, now_ns)
                return "OK"
            if command == "SPEED":
                value = int(parts[1])
                if not 1 <= value <= 100:
                    return "ERR speed is 1 to 100"
                self.speed = value
                self._look_changed(False, now_ns)
                return "OK"
            if command == "EFFECT":
                name = parts[1].lower()
                if name not in EFFECTS:
                    return "ERR unknown effect"
                if name == "pattern" and len(self.pattern) != 3 * self.zones:
                    return "ERR send PATTERN first"
                restart = name != self.effect
                self.effect = name
                self._look_changed(restart, now_ns)
                return "OK"
            if command == "COLORS":
                self.colors = parse_hex_colors(parts[1])
                self._look_changed(False, now_ns)
                return "OK"
            if command == "PATTERN":
                if self.led_type == "none":
                    return "ERR not configured"
                data = binascii.unhexlify(parts[1])
                if len(data) != 3 * self.zones:
                    return "ERR expected %d bytes" % (3 * self.zones)
                self.pattern = bytes(data)
                self.effect = "pattern"
                self._look_changed(False, now_ns)
                return "OK"
            if command == "SAVE":
                if self.led_type == "none":
                    return "ERR not configured"
                return "OK" if self._save() else "ERR no memory to save in"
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
                if self.effect == "pattern":          # it was made for the old LED count
                    self.effect, self.pattern = "static", b""
                self._save()
                if self.led_type != "none":
                    self.fill((0, 0, 0))              # dark until the look is drawn again
                self._look_changed(True, now_ns)
                return self.hello()
            if command == "BOOT":
                color = (int(parts[1]), int(parts[2]), int(parts[3]))
                if min(color) < 0 or max(color) > 255:
                    return "ERR colour out of range"
                kept = (self.effect, self.bright, self.color, self.colors)
                self.effect, self.bright, self.color, self.colors = "static", 100, color, [color]
                saved = self._save()
                self.effect, self.bright, self.color, self.colors = kept
                return "OK" if saved else "ERR no memory to save in"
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
        if waiting:
            pending += serial.read(waiting)
            while b"\n" in pending:
                raw, pending = pending.split(b"\n", 1)
                try:
                    reply = controller.handle(str(raw.strip(), "ascii"))
                except Exception as exc:      # never let a bad line stop the lights
                    reply = "ERR " + repr(exc)
                if reply:
                    serial.write((reply + "\r\n").encode("ascii"))
            if len(pending) > 8192:           # a line this long is not ours
                pending = b""
        try:
            drew = controller.tick()
        except Exception:                     # a bad frame must not stop the board either
            drew = False
        if not waiting and not drew:
            time.sleep(0.002)


if __name__ == "__main__":
    main()
