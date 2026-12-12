"""Compose new pen paths from a writer's recorded strokes and components."""

from dataclasses import dataclass
from itertools import accumulate, pairwise
from math import atan2, cos, dist, hypot, pi, sin
from statistics import median
from unicodedata import east_asian_width

from .font import glyph
from .model import Point, Stroke, Strokes


def _bounds(strokes: Strokes) -> tuple[float, float, float, float]:
    xs, ys = zip(*(point for stroke in strokes for point in stroke))
    return min(xs), min(ys), max(xs), max(ys)


def _length(stroke: Stroke) -> float:
    return sum(dist(a, b) for a, b in pairwise(stroke))


def _sample(stroke: Stroke, count: int) -> Stroke:
    steps = tuple(accumulate((dist(a, b) for a, b in pairwise(stroke)), initial=0.0))
    if steps[-1] < 1e-8:
        return (stroke[0],) * count
    points = [stroke[0]]
    segment = 1
    for index in range(1, count - 1):
        distance = steps[-1] * index / (count - 1)
        while steps[segment] <= distance and segment < len(steps) - 1:
            segment += 1
        span = steps[segment] - steps[segment - 1]
        blend = (distance - steps[segment - 1]) / span if span else 0
        a, b = stroke[segment - 1], stroke[segment]
        points.append((a[0] + (b[0] - a[0]) * blend, a[1] + (b[1] - a[1]) * blend))
    return (*points, stroke[-1])


def _simplify(stroke: Stroke, tolerance: float) -> Stroke:
    """Keep actual ink points, dropping points close to a straight segment."""
    if len(stroke) <= 2:
        return stroke
    keep = {0, len(stroke) - 1}
    pending = [(0, len(stroke) - 1)]
    while pending:
        left, right = pending.pop()
        ax, ay = stroke[left]
        bx, by = stroke[right]
        dx, dy = bx - ax, by - ay
        squared = dx * dx + dy * dy
        greatest, cut = tolerance * tolerance, left
        for index in range(left + 1, right):
            x, y = stroke[index]
            t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / squared)) if squared else 0
            error = (x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2
            if error > greatest:
                greatest, cut = error, index
        if cut != left:
            keep.add(cut)
            pending.extend(((left, cut), (cut, right)))
    return tuple(stroke[i] for i in sorted(keep))


def _normal(strokes: Strokes, box) -> Strokes:
    left, top, right, bottom = box
    width, height = max(.05, right - left), max(.05, bottom - top)
    return tuple(tuple(((x - left) / width, (y - top) / height) for x, y in stroke) for stroke in strokes)


def _error(first: Stroke, second: Stroke) -> float:
    return sum((ax - bx) ** 2 + (ay - by) ** 2 for (ax, ay), (bx, by) in zip(first, second)) / len(first)


def _signature(stroke: Stroke) -> Stroke:
    length = max(.0001, _length(stroke))
    start_x, start_y = stroke[0]
    return tuple(((x - start_x) / length, (y - start_y) / length) for x, y in _sample(stroke, 6))


def _angle(stroke: Stroke) -> float:
    a, b = stroke[0], stroke[-1]
    return atan2(b[1] - a[1], b[0] - a[0])


def _bucket(stroke: Stroke) -> int:
    return round(_angle(stroke) * 4 / pi) % 8


def _fit_box(strokes: Strokes, box) -> Strokes:
    left, top, right, bottom = box
    return tuple(tuple((left + x * (right - left), top + y * (bottom - top)) for x, y in stroke) for stroke in strokes)


def _within_em(strokes: Strokes) -> Strokes:
    left, top, right, bottom = _bounds(strokes)
    scale = min(1, 1 / max(right - left, bottom - top, 1))
    dx = max(-left * scale, min(0, 1 - right * scale))
    dy = max(-top * scale, min(0, 1 - bottom * scale))
    return tuple(tuple((max(0, min(1, x * scale + dx)), max(0, min(1, y * scale + dy))) for x, y in stroke)
                 for stroke in strokes)


@dataclass(frozen=True)
class _Example:
    reference: Stroke
    trace: Stroke
    signature: Stroke

    def place(self, slot: Stroke, *, joined=False) -> Stroke:
        # All intermediate points come from the recorded trace. The slot fixes its size and position.
        ax, ay = slot[0]
        trace_x, trace_y = self.trace[0]
        chord = dist(slot[0], slot[-1])
        closed = chord < .18 * _length(slot)
        if closed:
            rotation = 0.0
            scale = _length(slot) / max(.001, _length(self.trace))
        else:
            delta = (_angle(self.trace) - _angle(self.reference) + pi) % (2 * pi) - pi
            rotation = _angle(slot) - _angle(self.trace) + (0 if joined else max(-.4, min(.4, delta)))
            scale = chord / max(.001, dist(self.trace[0], self.trace[-1]))
        c, s = cos(rotation) * scale, sin(rotation) * scale
        return tuple((ax + (x - trace_x) * c - (y - trace_y) * s, ay + (x - trace_x) * s + (y - trace_y) * c)
                     for x, y in self.trace)


@dataclass(frozen=True)
class _Part:
    reference: Stroke
    ink: Strokes


def _part_signature(strokes: Strokes) -> Stroke:
    box = _bounds(strokes)
    return tuple(point for stroke in _normal(strokes, box) for point in _sample(stroke, 4))


def _examples(reference: Strokes, sample: Strokes) -> list[_Example]:
    """Associate pieces of a joined user trace with structural stroke labels."""
    guide = _normal(reference, _bounds(reference))
    sample_box = _bounds(sample)
    candidates = []
    for trace in sample:
        anchors = _sample(trace, min(22, max(4, round(_length(trace) / .027))))
        normal, = _normal((anchors,), sample_box)
        for start in range(len(anchors) - 1):
            for end in range(start + 1, len(anchors)):
                section = normal[start:end + 1]
                candidates.append((_sample(section, 5), anchors[start:end + 1]))
    if not candidates:
        return []
    learned = []
    for base, normalized in zip(reference, guide):
        ideal = _sample(normalized, 5)
        fit, trace = min(candidates, key=lambda candidate: _error(ideal, candidate[0]))
        if _error(ideal, fit) <= .065:
            simplified = _simplify(trace, .003)
            if _length(simplified) >= .008:
                learned.append(_Example(base, simplified, _signature(base)))
    return learned


class StrokeComposer:
    """Recover stroke and component templates from a single writer's samples."""

    def __init__(self, samples: dict[str, Strokes]):
        self.samples = samples
        self.parts: dict[int, list[_Part]] = {}
        self.examples: list[_Example] = []
        proportions: dict[bool, list[tuple[float, float, float, float]]] = {True: [], False: []}
        for char, ink in sorted(samples.items()):
            guide = glyph(char)
            if not guide or not ink:
                continue
            left, top, right, bottom = _bounds(guide)
            a, b, c, d = _bounds(ink)
            if min(right - left, bottom - top, c - a, d - b) >= .08:
                sx, sy = (c - a) / (right - left), (d - b) / (bottom - top)
                proportions[east_asian_width(char) in {'F', 'W'}].append((sx, sy, (a + c - sx * (left + right)) / 2,
                                                                            (b + d - sy * (top + bottom)) / 2))
            if 2 <= len(guide) <= 10 and east_asian_width(char) in {'F', 'W'} and min(c - a, d - b) >= .08:
                # Reuse complete multi-stroke pieces, including the writer's connected pen movements.
                piece = _normal(tuple(_simplify(stroke, .0025) for stroke in ink), (a, b, c, d))
                self.parts.setdefault(len(guide), []).append(_Part(_part_signature(guide), piece))
            self.examples.extend(_examples(guide, ink))
        if not self.examples:
            raise ValueError("样本中还没有可用于重组的笔画，请补写几个结构不同的字。")
        self.metrics = {wide: tuple(map(median, zip(*rows))) if rows else (1.0, 1.0, 0.0, 0.0)
                        for wide, rows in proportions.items()}
        self.direction_examples = {
            direction: [example for example in self.examples if (_bucket(example.reference) - direction) % 8 in (0, 1, 7)]
            for direction in range(8)
        }
        self.linear_examples = [example for example in self.examples
                                if dist(example.trace[0], example.trace[-1]) >= .7 * _length(example.trace)] or self.examples
        self.closed_examples = [example for example in self.examples
                                if dist(example.trace[0], example.trace[-1]) < .17 * _length(example.trace)]
        self.dot = min((tuple(stroke) for ink in samples.values() for stroke in ink), key=_length)

    def _draw_line(self, segment: Stroke) -> Stroke:
        target = _signature(segment)
        example = min(self.linear_examples, key=lambda item: _error(target, item.signature))
        return example.place(segment, joined=True)

    def _draw_stroke(self, reference: Stroke, placement: Stroke) -> Stroke:
        if _length(placement) <= .015:
            center_x, center_y = placement[0]
            x, y = self.dot[0]
            scale = min(1, .018 / max(.001, _length(self.dot)))
            return tuple((center_x + (px - x) * scale, center_y + (py - y) * scale) for px, py in self.dot)
        key = _signature(reference)
        options = self.direction_examples[_bucket(reference)] or self.examples
        closed = dist(placement[0], placement[-1]) < .18 * _length(placement)
        if closed and self.closed_examples:
            example = min(self.closed_examples, key=lambda item: _error(key, item.signature))
            fitted = _fit_box(_normal((example.trace,), _bounds((example.trace,))), _bounds((placement,)))[0]
            return (*fitted, fitted[0])
        example = min(options, key=lambda item: _error(key, item.signature))
        # Use whole exemplars when their topology agrees, and compose hard turns from short real ink curves.
        if not closed and _error(key, example.signature) <= .013 and dist(example.trace[0], example.trace[-1]) >= .24 * _length(example.trace):
            return example.place(placement)
        joints = _simplify(placement, .018)
        segments = [self._draw_line((a, b)) for a, b in pairwise(joints) if dist(a, b) > .003]
        return tuple(point for segment in segments for point in segment) or (placement[0],)

    def _part(self, strokes: Strokes, index: int) -> tuple[int, _Part] | None:
        for size in sorted(self.parts, reverse=True):
            candidate = strokes[index:index + size]
            if len(candidate) != size:
                continue
            left, top, right, bottom = _bounds(candidate)
            if min(right - left, bottom - top) < .1:
                continue
            signature = _part_signature(candidate)
            winner = min(self.parts[size], key=lambda part: _error(signature, part.reference))
            if _error(signature, winner.reference) <= (.005 if size == 2 else .009):
                return size, winner
        return None

    def compose(self, char: str) -> Strokes | None:
        if char in self.samples:
            return self.samples[char]
        reference = glyph(char)
        if not reference:
            return None
        wide = east_asian_width(char) in {'F', 'W'}
        sx, sy, dx, dy = self.metrics[wide]
        sx, sy = min(1.3, max(.28, sx)), min(1.3, max(.34, sy))
        placements = tuple(tuple((x * sx + dx, y * sy + dy) for x, y in stroke) for stroke in reference)
        result, index = [], 0
        while index < len(reference):
            component = self._part(reference, index) if wide else None
            if component:
                count, piece = component
                result.extend(_fit_box(piece.ink, _bounds(placements[index:index + count])))
                index += count
            else:
                result.append(self._draw_stroke(reference[index], placements[index]))
                index += 1
        return _within_em(tuple(result))
