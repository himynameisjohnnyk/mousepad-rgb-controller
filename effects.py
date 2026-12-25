"""Lighting effects.

Pure functions: given a lighting state, a time in seconds and the number of
lighting zones, produce one RGB colour per zone.  No hardware access here, so
the same code drives the on-screen preview and the frames sent to a device.
"""
from __future__ import annotations

import colorsys
import math
from dataclasses import dataclass, field, asdict

RGB = tuple[int, int, int]


@dataclass(frozen=True)
class EffectInfo:
    key: str
    name: str
    description: str
    animated: bool
    uses_color: bool        # uses the single selected colour
    uses_colors: bool       # uses the custom colour list
    needs_zones: bool       # only looks different from another effect with 2+ zones
    single_zone_note: str = ""


EFFECTS: dict[str, EffectInfo] = {e.key: e for e in (
    EffectInfo("static", "Static", "One steady colour.", False, True, False, False),
    EffectInfo("breathing", "Breathing", "Fades the colour in and out.", True, True, False, False),
    EffectInfo("pulse", "Pulse", "A sharp flash that fades away.", True, True, False, False),
    EffectInfo("rainbow", "Rainbow cycle", "The whole pad moves through every colour.",
               True, False, False, False),
    EffectInfo("wave", "Rainbow wave", "A rainbow that travels along the pad.",
               True, False, False, True,
               "With a single lighting zone this looks the same as Rainbow cycle."),
    EffectInfo("transition", "Colour transition", "Blends smoothly through your colour list.",
               True, False, True, False),
    EffectInfo("fade", "Colour fade", "Each colour in your list fades in, then out to dark.",
               True, False, True, False),
    EffectInfo("sequence", "Colour sequence", "Steps through your colour list, one at a time.",
               True, False, True, False),
    EffectInfo("flow", "Moving gradient", "Your colour list as a gradient that travels along the pad.",
               True, False, True, True,
               "With a single lighting zone this looks the same as Colour transition."),
    EffectInfo("gradient", "Gradient", "Your colour list spread along the pad.",
               False, False, True, True,
               "With a single lighting zone only the first colour can be shown."),
    EffectInfo("zones", "Custom zones", "A colour you choose for each lighting zone.",
               False, False, False, True,
               "This device has one lighting zone, so there is nothing to set separately."),
)}

DEFAULT_COLORS: list[RGB] = [(255, 0, 80), (120, 0, 255), (0, 160, 255)]


@dataclass
class LightingState:
    effect: str = "static"
    color: RGB = (0, 170, 255)
    colors: list[RGB] = field(default_factory=lambda: list(DEFAULT_COLORS))
    brightness: int = 100          # 0..100
    speed: int = 50                # 1..100
    zone_colors: list[RGB] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["color"] = list(self.color)
        d["colors"] = [list(c) for c in self.colors]
        d["zone_colors"] = [list(c) for c in self.zone_colors]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "LightingState":
        def rgb(v) -> RGB:
            r, g, b = (max(0, min(255, int(x))) for x in list(v)[:3])
            return (r, g, b)

        s = cls()
        if d.get("effect") in EFFECTS:
            s.effect = d["effect"]
        try:
            if "color" in d:
                s.color = rgb(d["color"])
            if d.get("colors"):
                s.colors = [rgb(c) for c in d["colors"]][:16]
            s.zone_colors = [rgb(c) for c in d.get("zone_colors", [])]
            s.brightness = max(0, min(100, int(d.get("brightness", s.brightness))))
            s.speed = max(1, min(100, int(d.get("speed", s.speed))))
        except (TypeError, ValueError):
            pass
        return s

    def copy(self) -> "LightingState":
        return LightingState.from_dict(self.to_dict())


def period_seconds(speed: int) -> float:
    """Speed 1 (slowest) .. 100 (fastest) -> length of one cycle, 12 s .. 0.6 s."""
    speed = max(1, min(100, speed))
    return 12.0 * (0.05 ** ((speed - 1) / 99))


def scale(color: RGB, factor: float) -> RGB:
    factor = max(0.0, min(1.0, factor))
    return (round(color[0] * factor), round(color[1] * factor), round(color[2] * factor))


def mix(a: RGB, b: RGB, t: float) -> RGB:
    t = max(0.0, min(1.0, t))
    return (round(a[0] + (b[0] - a[0]) * t),
            round(a[1] + (b[1] - a[1]) * t),
            round(a[2] + (b[2] - a[2]) * t))


def hue(h: float) -> RGB:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, 1.0, 1.0)
    return (round(r * 255), round(g * 255), round(b * 255))


def sample_gradient(colors: list[RGB], position: float, wrap: bool = False) -> RGB:
    """Colour at `position` (0..1) along the list.  `wrap` blends the end back to the start."""
    if not colors:
        return (0, 0, 0)
    if len(colors) == 1:
        return colors[0]
    stops = colors + [colors[0]] if wrap else colors
    position = position % 1.0 if wrap else max(0.0, min(1.0, position))
    x = position * (len(stops) - 1)
    i = min(int(x), len(stops) - 2)
    return mix(stops[i], stops[i + 1], x - i)


def render_raw(state: LightingState, t: float, zones: int) -> list[RGB]:
    """Colours before brightness is applied."""
    zones = max(1, zones)
    effect = state.effect if state.effect in EFFECTS else "static"
    colors = state.colors or [state.color]
    period = period_seconds(state.speed)
    phase = (t / period) % 1.0

    if effect == "static":
        return [state.color] * zones
    if effect == "breathing":
        level = 0.03 + 0.97 * (0.5 - 0.5 * math.cos(2 * math.pi * phase))
        return [scale(state.color, level)] * zones
    if effect == "pulse":
        level = math.exp(-5.0 * phase)
        return [scale(state.color, level)] * zones
    if effect == "rainbow":
        return [hue(phase)] * zones
    if effect == "wave":
        return [hue(phase + i / zones) for i in range(zones)]
    if effect == "transition":
        return [sample_gradient(colors, phase, wrap=True)] * zones
    if effect == "sequence":
        # One full period per colour so that "speed" means time per step.
        step = int(t / period) % len(colors)
        return [colors[step]] * zones
    if effect == "fade":
        step = int(t / period) % len(colors)
        return [scale(colors[step], 0.5 - 0.5 * math.cos(2 * math.pi * phase))] * zones
    if effect == "flow":
        return [sample_gradient(colors, phase + i / zones, wrap=True) for i in range(zones)]
    if effect == "gradient":
        if zones == 1:
            return [colors[0]]
        return [sample_gradient(colors, i / (zones - 1)) for i in range(zones)]
    if effect == "zones":
        out = list(state.zone_colors[:zones])
        out += [state.color] * (zones - len(out))
        return out
    return [state.color] * zones


def render(state: LightingState, t: float, zones: int) -> list[RGB]:
    """Final colours for each zone at time t, with brightness applied."""
    factor = max(0, min(100, state.brightness)) / 100.0
    return [scale(c, factor) for c in render_raw(state, t, zones)]


def is_animated(state: LightingState) -> bool:
    info = EFFECTS.get(state.effect)
    return bool(info and info.animated)


def estimate_current_ma(frame: list[RGB], ma_per_channel: float = 20.0,
                        idle_ma_per_led: float = 1.0) -> float:
    """Rough current draw of addressable LEDs (WS2812-class: ~20 mA per colour at full)."""
    total = sum(r + g + b for r, g, b in frame) / 255.0 * ma_per_channel
    return total + idle_ma_per_led * len(frame)


def limit_current(frame: list[RGB], limit_ma: float, ma_per_channel: float = 20.0,
                  idle_ma_per_led: float = 1.0) -> tuple[list[RGB], float]:
    """Dim a frame so its estimated draw stays within limit_ma.  Returns (frame, factor)."""
    idle = idle_ma_per_led * len(frame)
    active = estimate_current_ma(frame, ma_per_channel, 0.0)
    budget = limit_ma - idle
    if active <= 0 or active <= budget:
        return frame, 1.0
    factor = max(0.0, budget / active)
    return [scale(c, factor) for c in frame], factor
