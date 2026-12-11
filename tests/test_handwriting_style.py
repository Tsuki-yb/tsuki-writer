from itertools import pairwise
from math import sin

import pytest

from wordplotter.font import glyph
from wordplotter.handwriting import HandwritingStyle, learn_style


LATIN = "AaHof"
CHINESE = "永月日木中文国书心大小年山水人"
PROBE = (((0.35, 0.35), (0.65, 0.35), (0.65, 0.65), (0.35, 0.65)),)


def _glyph(char):
    strokes = glyph(char)
    assert strokes
    return strokes


def _points(strokes):
    return tuple(point for stroke in strokes for point in stroke)


def _flatten(strokes):
    return tuple(value for point in _points(strokes) for value in point)


def _affine(strokes, width, height, shift_x, shift_y, slant):
    xs, ys = zip(*_points(strokes))
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    return tuple(tuple((cx + width * (x - cx) + slant * (y - cy) + shift_x,
                        cy + height * (y - cy) + shift_y) for x, y in stroke)
                 for stroke in strokes)


def _resample(strokes, jitter):
    result = []
    for stroke in strokes:
        points = []
        for index, ((x0, y0), (x1, y1)) in enumerate(pairwise(stroke)):
            steps = 3 + index % 5
            for step in range(steps):
                t = step / steps
                points.append((x0 + (x1 - x0) * t + jitter * sin(index + 2 * step),
                               y0 + (y1 - y0) * t + jitter * sin(2 * index + step)))
        result.append(tuple(points) + stroke[-1:])
    return tuple(result)


def _samples(chars, parameters, *, jitter=0):
    return [(char, _resample(_affine(_glyph(char), *parameters), jitter)) for char in chars]


def _measured_style(style):
    (x0, y0), (x1, _), (x2, y2), _ = style.apply(PROBE)[0]
    return ((x1 - x0) / 0.30, (y2 - y0) / 0.30,
            (x0 + x2) / 2 - 0.5, (y0 + y2) / 2 - 0.5, (x2 - x1) / 0.30)


@pytest.mark.parametrize("chars, held_out", [(LATIN, "w"), (CHINESE, "田")], ids=["Latin", "Chinese"])
@pytest.mark.parametrize("parameters", [
    (0.86, 1.12, 0.034, -0.040, 0.21),
    (1.18, 0.82, -0.055, 0.055, -0.25),
])
def test_recovers_style_and_transfers_to_an_unseen_glyph(chars, held_out, parameters):
    samples = _samples(chars, parameters, jitter=0.002)
    # The drawing order and direction of a sample's strokes are free to vary.
    char, strokes = samples[2]
    samples[2] = char, tuple(stroke[::-1] for stroke in reversed(strokes))
    style = learn_style(iter(samples))

    assert not style.is_neutral
    assert _measured_style(style) == pytest.approx(parameters, abs=0.015)
    assert style == learn_style(reversed(samples))
    base = _glyph(held_out)
    expected = _affine(base, *parameters)
    assert _flatten(style.apply(base)) == pytest.approx(_flatten(expected), abs=0.010)


def test_prefers_long_straight_spans_to_hooks_and_short_dashes():
    parameters = (0.92, 1.08, 0.0, 0.0, 0.23)
    *stems, crossbar = _affine(_glyph("H"), *parameters)
    hooked = tuple(stem + ((stem[-1][0] + 0.10, stem[-1][1] - 0.025),) for stem in stems)
    dashes = tuple(((x, 0.45), (x - 0.03, 0.535)) for x in (0.28, 0.34, 0.40, 0.46, 0.52))
    style = learn_style([("H", _resample(hooked + (crossbar,) + dashes, 0.001))])

    assert _measured_style(style)[-1] == pytest.approx(parameters[-1], abs=0.012)


@pytest.mark.parametrize("chars", [LATIN, CHINESE], ids=["Latin", "Chinese"])
def test_near_reference_samples_leave_original_geometry_untouched(chars):
    samples = _samples(chars, (1.008, 0.995, 0.003, -0.004, 0.008), jitter=0.001)
    snapshot = tuple(samples)
    style = learn_style(iter(samples))

    assert isinstance(style, HandwritingStyle)
    assert style.is_neutral
    assert tuple(samples) == snapshot
    for _, strokes in samples:
        assert style.apply(strokes) is strokes
    for char in chars:
        base = _glyph(char)
        assert style.apply(base) is base


def test_ignores_taps_and_proportion_outliers_and_resists_plausible_minority():
    parameters = (0.86, 1.12, 0.034, -0.040, 0.21)
    valid = _samples(LATIN, parameters)
    taps = (
        ((0.98, 0.01),),
        ((0.01, 0.97), (0.018, 0.98), (0.008, 0.969)) * 15,
        ((0.95, 0.01), (0.97, 0.07)),
    )
    noisy = [(char, strokes + taps) for char, strokes in valid]
    distorted = (
        _samples("H", (0.20, 1.03, 0.06, 0.06, -0.27))
        + _samples("o", (1.80, 1.00, 0.10, 0.10, -0.28))
        + _samples("A", (1.00, 0.30, 0.00, 0.10, -0.10))
    )
    assert learn_style(noisy + distorted * 8) == learn_style(valid)

    plausible = _samples("Hf", (1.16, 0.87, -0.085, 0.07, -0.18))
    style = learn_style(noisy + distorted * 8 + plausible)
    assert _measured_style(style) == pytest.approx(parameters, abs=0.012)


def test_short_intentional_dot_still_contributes_to_height():
    parameters = (1.0, 0.82, 0.034, -0.040, 0.21)
    [(char, strokes)] = _samples("i", parameters)
    accidental_drag = ((0.96, 0.91), (0.97, 0.95))
    style = learn_style([(char, strokes + (accidental_drag,))])

    assert _measured_style(style) == pytest.approx(parameters)
    base = _glyph(char)
    assert _flatten(style.apply(base)) == pytest.approx(_flatten(_affine(base, *parameters)))


def test_no_usable_ink_or_reliable_vertical_span():
    style = learn_style([
        ("", PROBE), (" ", PROBE), ("Hi", PROBE),
        ("H", ()), ("H", ((),)), ("H", (((0.4, 0.4), (0.4, 0.4)),)),
        ("H", (((0.2, 0.2), (float("nan"), 0.8)),)),
    ])
    assert style.is_neutral
    assert style.apply(()) == ()
    assert style.apply(((),)) == ((),)

    horizontal = learn_style(_samples("一", (0.83, 1.0, 0.04, 0.0, 0.0)))
    width, height, _, _, slant = _measured_style(horizontal)
    assert width == pytest.approx(0.83)
    assert height == pytest.approx(1.0)
    assert slant == pytest.approx(0.0)


def test_fitting_translates_then_uniformly_scales_when_ink_exceeds_the_em():
    style = learn_style(_samples(LATIN, (1.22, 1.18, 0.10, 0.10, 0.24)))
    parameters = _measured_style(style)
    near_edge = (((0.70, 0.25), (0.99, 0.40), (0.91, 0.55)),)
    raw = _affine(near_edge, *parameters)
    overflow = max(x for x, _ in _points(raw)) - 1
    assert overflow > 0.05
    assert _flatten(style.apply(near_edge)) == pytest.approx(
        _flatten(tuple(tuple((x - overflow, y) for x, y in stroke) for stroke in raw))
    )

    glyph_with_dot = (
        ((0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9), (0.1, 0.1)),
        ((0.1, 0.1), (0.75, 0.72)),
        ((0.51, 0.41),),
        (),
    )
    raw = _affine(glyph_with_dot, *parameters)
    xs, ys = zip(*_points(raw))
    span = max(xs) - min(xs)
    assert span > 1 and max(ys) - min(ys) < 1
    fitted = style.apply(glyph_with_dot)
    assert tuple(map(len, fitted)) == tuple(map(len, raw))
    assert all(0 <= x <= 1 and 0 <= y <= 1 for x, y in _points(fitted))
    assert fitted[0][0] == fitted[0][-1] == fitted[1][0]
    for (x, y), (raw_x, raw_y) in zip(_points(fitted), _points(raw)):
        assert (x - fitted[0][0][0], y - fitted[0][0][1]) == pytest.approx(
            ((raw_x - raw[0][0][0]) / span, (raw_y - raw[0][0][1]) / span)
        )
