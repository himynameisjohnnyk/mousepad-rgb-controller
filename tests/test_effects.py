import effects as fx


def test_every_effect_renders_valid_colours():
    for key in fx.EFFECTS:
        for zones in (1, 2, 30):
            state = fx.LightingState(effect=key, zone_colors=[(1, 2, 3)] * zones)
            for t in (0.0, 0.37, 5.0, 123.4):
                frame = fx.render(state, t, zones)
                assert len(frame) == zones
                assert all(0 <= c <= 255 and isinstance(c, int) for rgb in frame for c in rgb)


def test_static_and_brightness():
    s = fx.LightingState(effect="static", color=(200, 100, 50), brightness=50)
    assert fx.render(s, 3.0, 4) == [(100, 50, 25)] * 4
    s.brightness = 0
    assert fx.render(s, 3.0, 2) == [(0, 0, 0)] * 2


def test_speed_maps_to_period():
    assert abs(fx.period_seconds(1) - 12.0) < 1e-9
    assert abs(fx.period_seconds(100) - 0.6) < 1e-9
    assert fx.period_seconds(30) > fx.period_seconds(70)


def test_breathing_peaks_mid_cycle():
    s = fx.LightingState(effect="breathing", color=(255, 255, 255), speed=1)
    low = fx.render(s, 0.0, 1)[0][0]
    high = fx.render(s, 6.0, 1)[0][0]
    assert low < 15 and high == 255


def test_wave_differs_across_zones_but_not_on_one_zone():
    s = fx.LightingState(effect="wave")
    frame = fx.render(s, 1.0, 12)
    assert len(set(frame)) > 6
    rainbow = fx.LightingState(effect="rainbow")
    assert fx.render(s, 1.0, 1) == fx.render(rainbow, 1.0, 1)


def test_gradient_endpoints_and_single_zone():
    s = fx.LightingState(effect="gradient", colors=[(255, 0, 0), (0, 0, 255)])
    frame = fx.render(s, 0.0, 5)
    assert frame[0] == (255, 0, 0) and frame[-1] == (0, 0, 255) and frame[2] == (128, 0, 128)
    assert fx.render(s, 0.0, 1) == [(255, 0, 0)]


def test_sequence_steps_through_colours():
    s = fx.LightingState(effect="sequence", colors=[(1, 0, 0), (0, 1, 0), (0, 0, 1)], speed=100)
    p = fx.period_seconds(100)
    seen = [fx.render(s, p * (i + 0.5), 1)[0] for i in range(4)]
    assert seen == [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 0, 0)]


def test_transition_wraps_smoothly():
    s = fx.LightingState(effect="transition", colors=[(255, 0, 0), (0, 255, 0)])
    p = fx.period_seconds(s.speed)
    assert fx.render(s, 0.0, 1)[0] == (255, 0, 0)
    assert fx.render(s, p * 0.5, 1)[0] == (0, 255, 0)
    near_end = fx.render(s, p * 0.99, 1)[0]
    assert near_end[0] > 240


def test_zones_effect_pads_missing_zones():
    s = fx.LightingState(effect="zones", color=(9, 9, 9), zone_colors=[(1, 1, 1), (2, 2, 2)])
    assert fx.render(s, 0, 4) == [(1, 1, 1), (2, 2, 2), (9, 9, 9), (9, 9, 9)]


def test_state_roundtrip_and_sanitising():
    s = fx.LightingState(effect="pulse", color=(1, 2, 3), brightness=40, speed=77,
                         colors=[(4, 5, 6)], zone_colors=[(7, 8, 9)])
    assert fx.LightingState.from_dict(s.to_dict()) == s
    bad = fx.LightingState.from_dict({"effect": "nope", "color": [999, -5, 3],
                                      "brightness": 500, "speed": 0})
    assert bad.effect == "static" and bad.color == (255, 0, 3)
    assert bad.brightness == 100 and bad.speed == 1


def test_current_limit():
    frame = [(255, 255, 255)] * 30                 # ~1.8 A if unrestricted
    assert fx.estimate_current_ma(frame) > 1800
    limited, factor = fx.limit_current(frame, 400)
    assert factor < 0.25
    assert fx.estimate_current_ma(limited) <= 401
    dim = [(10, 0, 0)] * 30
    assert fx.limit_current(dim, 400) == (dim, 1.0)


def test_fade_goes_dark_between_colours():
    s = fx.LightingState(effect="fade", colors=[(200, 0, 0), (0, 0, 200)], speed=100)
    p = fx.period_seconds(100)
    assert fx.render(s, 0.0, 2) == [(0, 0, 0)] * 2
    assert fx.render(s, p * 0.5, 1)[0] == (200, 0, 0)
    assert fx.render(s, p * 1.0, 1)[0] == (0, 0, 0)
    assert fx.render(s, p * 1.5, 1)[0] == (0, 0, 200)


def test_moving_gradient_travels_and_wraps():
    s = fx.LightingState(effect="flow", colors=[(255, 0, 0), (0, 255, 0), (0, 0, 255)], speed=100)
    p = fx.period_seconds(100)
    start = fx.render(s, 0.0, 6)
    assert start[0] == (255, 0, 0) and start[2] == (0, 255, 0) and start[4] == (0, 0, 255)
    later = fx.render(s, p / 3, 6)                             # a third of a cycle: one colour along
    assert later[0] == (0, 255, 0) and later[4] == (255, 0, 0)
    one_zone = fx.LightingState(effect="transition", colors=s.colors, speed=100)
    assert fx.render(s, 0.123, 1) == fx.render(one_zone, 0.123, 1)
