"""Learn a transferable handwriting style from em-coordinate glyph samples."""

from dataclasses import dataclass
from itertools import pairwise
from math import dist, isfinite
from statistics import median
from typing import Iterable

from .font import glyph
from .model import Point, Stroke, Strokes


_MIN_INK_EXTENT = 0.035
_MIN_MEASURABLE_SPAN = 0.15
_NEUTRAL_SCALE = 0.025
_NEUTRAL_SHIFT = 0.012
_NEUTRAL_SLANT = 0.025


@dataclass(frozen=True)
class _Bounds:
    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.bottom - self.top

    @property
    def center(self) -> Point:
        return self.left + self.width / 2, self.top + self.height / 2


def _bounds(strokes: Strokes) -> _Bounds | None:
    points = [point for stroke in strokes for point in stroke]
    if not points:
        return None
    xs, ys = zip(*points)
    return _Bounds(min(xs), min(ys), max(xs), max(ys))


def _limit(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


def _fit_em(strokes: Strokes, bounds: _Bounds) -> Strokes:
    if 0 <= bounds.left <= bounds.right <= 1 and 0 <= bounds.top <= bounds.bottom <= 1:
        return strokes
    divisor = max(1.0, bounds.width, bounds.height)
    left = _limit(bounds.left, 0.0, 1.0 - bounds.width / divisor)
    top = _limit(bounds.top, 0.0, 1.0 - bounds.height / divisor)
    return tuple(
        tuple((left + (x - bounds.left) / divisor, top + (y - bounds.top) / divisor)
              for x, y in stroke)
        for stroke in strokes
    )


@dataclass(frozen=True)
class HandwritingStyle:
    """Ink-centered scale, translation and horizontal shear in a y-down em."""

    width: float = 1.0
    height: float = 1.0
    shift_x: float = 0.0
    shift_y: float = 0.0
    slant: float = 0.0

    @property
    def is_neutral(self) -> bool:
        return (abs(self.width - 1) < _NEUTRAL_SCALE
                and abs(self.height - 1) < _NEUTRAL_SCALE
                and abs(self.shift_x) < _NEUTRAL_SHIFT
                and abs(self.shift_y) < _NEUTRAL_SHIFT
                and abs(self.slant) < _NEUTRAL_SLANT)

    def apply(self, strokes: Strokes) -> Strokes:
        """Style each point while preserving stroke boundaries and point order."""
        bounds = _bounds(strokes)
        if bounds is None:
            return strokes
        if self.is_neutral:
            return _fit_em(strokes, bounds)
        cx, cy = bounds.center
        styled = tuple(
            tuple((cx + (x - cx) * self.width + (y - cy) * self.slant + self.shift_x,
                   cy + (y - cy) * self.height + self.shift_y) for x, y in stroke)
            for stroke in strokes
        )
        styled_bounds = _bounds(styled)
        assert styled_bounds is not None
        return _fit_em(styled, styled_bounds)


def _extent(stroke: Stroke) -> float:
    xs, ys = zip(*stroke)
    return max(max(xs) - min(xs), max(ys) - min(ys))


def _clean(strokes: Strokes, min_extent: float = _MIN_INK_EXTENT) -> Strokes:
    ink = []
    for stroke in strokes:
        if len(stroke) < 2 or any(not (isfinite(x) and isfinite(y)) for x, y in stroke):
            continue
        if _extent(stroke) >= min_extent:
            ink.append(stroke)
    return tuple(ink)


def _ink_length(strokes: Strokes) -> float:
    return sum(dist(start, end) for stroke in strokes for start, end in pairwise(stroke))


def _straight_spans(stroke: Stroke) -> Iterable[tuple[Point, Point]]:
    """Split a trace at bends using geometric error in em units."""
    pending = [(0, len(stroke) - 1)]
    while pending:
        first, last = pending.pop()
        start, end = stroke[first], stroke[last]
        dx, dy = end[0] - start[0], end[1] - start[1]
        chord_squared = dx * dx + dy * dy
        worst, split = 0.012, None
        for index in range(first + 1, last):
            x, y = stroke[index]
            if chord_squared:
                t = _limit(((x - start[0]) * dx + (y - start[1]) * dy) / chord_squared, 0, 1)
                error = dist((x, y), (start[0] + t * dx, start[1] + t * dy))
            else:
                error = dist((x, y), start)
            if error > worst:
                worst, split = error, index
        if split is None:
            yield start, end
        else:
            pending.extend(((split, last), (first, split)))


@dataclass(frozen=True)
class _Stem:
    x: float
    top: float
    bottom: float
    slope: float


def _stems(strokes: Strokes, bounds: _Bounds, *, reference: bool) -> list[_Stem]:
    cx, _ = bounds.center
    min_length = max(0.15, bounds.height * 0.28)
    max_slope = 0.28 if reference else 0.85
    stems = []
    for stroke in strokes:
        for (x0, y0), (x1, y1) in _straight_spans(stroke):
            dy = y1 - y0
            if abs(dy) < min_length or abs(x1 - x0) > max_slope * abs(dy):
                continue
            top, bottom = sorted((y0, y1))
            stems.append(_Stem(
                (x0 + x1) / 2 - cx,
                (top - bounds.top) / bounds.height,
                (bottom - bounds.top) / bounds.height,
                (x1 - x0) / dy,
            ))
    return stems


def _match_stems(
    reference: list[_Stem], drawn: list[_Stem], width: float,
) -> tuple[tuple[float, float], ...]:
    # Use position and vertical coverage so count, order and sampling rate can differ.
    candidates = []
    for i, base in enumerate(reference):
        for j, sample in enumerate(drawn):
            vertical_error = abs(base.top - sample.top) + abs(base.bottom - sample.bottom)
            horizontal_error = abs(base.x * width - sample.x)
            if vertical_error <= 0.40 and horizontal_error <= 0.22:
                candidates.append((vertical_error + 2 * horizontal_error, i, j))
    used_base, used_sample, pairs = set(), set(), []
    for _, i, j in sorted(candidates):
        if i in used_base or j in used_sample:
            continue
        pairs.append((reference[i].slope, drawn[j].slope))
        used_base.add(i)
        used_sample.add(j)
    return tuple(pairs)


@dataclass(frozen=True)
class _Observation:
    reference: _Bounds
    sample: Strokes
    drawn: _Bounds
    stems: tuple[tuple[float, float], ...]

    def shear(self, width: float) -> float | None:
        """Slope change in drawn coordinates, accounting for both scale factors."""
        if self.stems:
            height = self.drawn.height / self.reference.height
            return median(drawn - base * width / height for base, drawn in self.stems)
        return None

    def measure(self, shear: float) -> tuple[float | None, float | None, float, float] | None:
        cx, cy = self.reference.center
        _, drawn_cy = self.drawn.center
        xs = [x - shear * (y - drawn_cy) for stroke in self.sample for x, y in stroke]
        left, right = min(xs), max(xs)
        shift_x, shift_y = (left + right) / 2 - cx, drawn_cy - cy
        if abs(shift_x) > 0.24 or not _plausible_span(right - left, self.reference.width, 1.50):
            return None
        return (_ratio(right - left, self.reference.width),
                _ratio(self.drawn.height, self.reference.height), shift_x, shift_y)


def _ratio(drawn: float, reference: float) -> float | None:
    return drawn / reference if reference >= _MIN_MEASURABLE_SPAN else None


def _plausible_span(drawn: float, reference: float, upper_ratio: float) -> bool:
    if reference < _MIN_MEASURABLE_SPAN:
        return drawn <= reference * upper_ratio + 0.08
    return 0.55 * reference <= drawn <= upper_ratio * reference


def _observe(reference: Strokes, sample: Strokes) -> _Observation | None:
    reference = _clean(reference)
    if not reference:
        return None
    # Keep short intentional marks on glyphs such as i and j while giving
    # glyphs made of longer strokes more protection against incidental drags.
    shortest = min(map(_extent, reference))
    sample = _clean(sample, _limit(shortest / 2, _MIN_INK_EXTENT, 0.075))
    base, drawn = _bounds(reference), _bounds(sample)
    if base is None or drawn is None:
        return None
    if not _plausible_span(drawn.height, base.height, 1.45):
        return None
    if drawn.width > 1.25 or drawn.height > 1.25 or abs(drawn.center[1] - base.center[1]) > 0.24:
        return None
    if not 0.45 <= _ink_length(sample) / _ink_length(reference) <= 2.1:
        return None
    width = _limit(_ratio(drawn.width, base.width) or 1.0, 0.55, 1.50)
    stems = _match_stems(
        _stems(reference, base, reference=True), _stems(sample, drawn, reference=False), width,
    )
    return _Observation(base, sample, drawn, stems)


def _median(values: Iterable[float | None], default: float) -> float:
    present = [value for value in values if value is not None]
    return median(present) if present else default


def _component(value: float, default: float, tolerance: float, low: float, high: float) -> float:
    return default if abs(value - default) < tolerance else _limit(value, low, high)


def learn_style(samples: Iterable[tuple[str, Strokes]]) -> HandwritingStyle:
    """Learn one style for a batch by comparing usable samples with standard glyphs."""
    observations, shears = [], []
    for char, strokes in samples:
        if len(char) != 1 or not char.isalnum():
            continue
        reference = glyph(char)
        if not reference or (obs := _observe(reference, strokes)) is None:
            continue
        width = _ratio(obs.drawn.width, obs.reference.width) or 1.0
        local_shear = obs.shear(width)
        if local_shear is not None:
            # Check proportions after removing this glyph's own lean, before it
            # can affect the batch estimate. Refine the slope with that width.
            measurement = obs.measure(_limit(local_shear, -0.55, 0.55))
            if measurement is None:
                continue
            shears.append(obs.shear(measurement[0] or 1.0))
        observations.append(obs)

    shear = _limit(_median(shears, 0.0), -0.55, 0.55)
    measurements = [measurement for obs in observations
                    if (measurement := obs.measure(shear)) is not None]
    if not measurements:
        return HandwritingStyle()
    widths, heights, shifts_x, shifts_y = zip(*measurements)
    height = _component(_median(heights, 1.0), 1.0, _NEUTRAL_SCALE, 0.65, 1.25)
    return HandwritingStyle(
        width=_component(_median(widths, 1.0), 1.0, _NEUTRAL_SCALE, 0.65, 1.30),
        height=height,
        shift_x=_component(median(shifts_x), 0.0, _NEUTRAL_SHIFT, -0.14, 0.14),
        shift_y=_component(median(shifts_y), 0.0, _NEUTRAL_SHIFT, -0.16, 0.16),
        slant=_component(shear * height, 0.0, _NEUTRAL_SLANT, -0.32, 0.32),
    )
