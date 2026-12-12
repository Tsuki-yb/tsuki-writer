"""Learn pen paths from whole and joined strokes in one writer's samples."""

from dataclasses import dataclass
from functools import lru_cache
from itertools import accumulate, pairwise
from math import dist, hypot
from statistics import median
from unicodedata import east_asian_width

from .font import glyph
from .handwriting_components import ComponentLibrary, InkMatch
from .handwriting_synthesis import _bounds, _length, _sample, _simplify, _within_em
from .model import Stroke, Strokes


_POINTS = 9


def _wide(char: str) -> bool:
    return east_asian_width(char) in {"F", "W"}


def _frame(strokes: Strokes) -> tuple[float, float, float, float]:
    left, top, right, bottom = _bounds(strokes)
    width, height = max(.10, right - left), max(.10, bottom - top)
    return (left + right - width) / 2, (top + bottom - height) / 2, width, height


def _normalize(stroke: Stroke, frame) -> Stroke:
    left, top, width, height = frame
    return tuple(((x - left) / width, (y - top) / height) for x, y in stroke)


def _error(first: Stroke, second: Stroke) -> float:
    return sum((x - a) ** 2 + (y - b) ** 2 for (x, y), (a, b) in zip(first, second)) / len(first)


@dataclass(frozen=True)
class _Match:
    error: float
    stroke: Stroke
    pen: int
    start: int
    end: int
    last: int


def _matching_trace(guide: Stroke, trace: Stroke, flexible: bool) -> tuple[float, Stroke]:
    candidates = [trace]
    if flexible:
        candidates.append(trace[::-1])
        # A handwritten Latin loop can begin at any point and still form
        # the same stroke. Shift the phase only when both paths close.
        if (dist(guide[0], guide[-1]) < .13 * _length(guide)
                and dist(trace[0], trace[-1]) < .16 * _length(trace)):
            ring = trace[:-1]
            for offset in range(1, len(ring)):
                shifted = ring[offset:] + ring[:offset + 1]
                candidates.extend((shifted, shifted[::-1]))
    return min((_error(guide, candidate), candidate) for candidate in candidates)


def _matches(reference: Strokes, ink: Strokes, *, flexible: bool = False) -> dict[int, _Match]:
    """Assign each portion of observed ink at most once, with a reject option."""
    if len(ink) > 3 * len(reference):
        return {}
    ink_frame = _frame(ink)
    guide_frame = _frame(reference)
    guides = tuple(_sample(_normalize(path, guide_frame), _POINTS) for path in reference)
    traces = tuple(_sample(_normalize(path, ink_frame), _POINTS) for path in ink)
    candidates = []
    for index, guide in enumerate(guides):
        for pen, trace in enumerate(traces):
            error, fitted = _matching_trace(guide, trace, flexible)
            if error < (.043 if flexible else .028) and _compatible_length(guide, fitted):
                candidates.append((error, index, _Match(error, fitted, pen, 0, _POINTS - 1, _POINTS - 1)))

    found = {}
    used = set()
    for _, index, match in sorted(candidates, key=lambda item: item[:2]):
        if index not in found and match.pen not in used:
            found[index] = match
            used.add(match.pen)

    # A joined trace may contain several ordered reference strokes. Pick disjoint
    # sections, leaving pen transitions and geometry with no counterpart unused.
    cuts = []
    for pen, stroke in enumerate(ink):
        if pen in used or len(stroke) < 5:
            continue
        path = _normalize(stroke, ink_frame)
        if _length(path) < .20:
            continue
        points = _sample(path, max(18, min(72, round(_length(path) * 29))))
        for index, guide in enumerate(guides):
            if index in found:
                continue
            starts = set(_nearby_indices(points, guide[0]))
            ends = set(_nearby_indices(points, guide[-1]))
            if flexible:
                starts = ends = starts | ends
            for start in sorted(starts):
                for end in sorted(ends):
                    if end <= start + 1:
                        continue
                    trace = _sample(points[start:end + 1], _POINTS)
                    error, fitted = _matching_trace(guide, trace, flexible)
                    if error < (.032 if flexible else .021) and _compatible_length(guide, fitted):
                        cuts.append((error, index, _Match(error, fitted, pen, start, end, len(points) - 1)))

    accepted: dict[int, list[tuple[int, _Match]]] = {}
    for _, index, match in sorted(cuts, key=lambda item: item[:2]):
        if index in found:
            continue
        if any(
            (index < other and match.end > previous.start)
            or (index > other and match.start < previous.end)
            for other, previous in accepted.get(match.pen, ())
        ):
            continue
        found[index] = match
        accepted.setdefault(match.pen, []).append((index, match))
    return found


def _nearby_indices(points: Stroke, anchor) -> list[int]:
    return sorted(range(len(points)), key=lambda index: dist(points[index], anchor))[:4]


def _complete_pen_matches(matches: dict[int, _Match]) -> tuple[InkMatch, ...]:
    by_pen = {}
    for index, match in sorted(matches.items()):
        by_pen.setdefault(match.pen, []).append((index, match))
    complete = []
    for pen, parts in by_pen.items():
        indices, regions = zip(*parts)
        first, last = regions[0], regions[-1]
        slack = last.last * .12
        if (indices[-1] - indices[0] + 1 == len(indices)
                and first.start <= slack and last.last - last.end <= slack
                and all(0 <= b.start - a.end <= slack for a, b in pairwise(regions))):
            complete.append(InkMatch(pen, indices))
    return tuple(complete)


def _compatible_length(first: Stroke, second: Stroke) -> bool:
    expected, observed = _length(first), _length(second)
    if expected < .03:
        return observed < .12
    return .48 * expected <= observed <= 1.75 * expected


def _descriptor(path: Stroke) -> tuple:
    x, y = path[0]
    length = max(.025, _length(path))
    signature = tuple((round((px - x) / length, 2), round((py - y) / length, 2)) for px, py in path[1:])
    return signature, round(x, 1), round(y, 1), round(length, 1)


@dataclass(frozen=True)
class _PenPath:
    descriptor: tuple
    offsets: Stroke
    fit: float


def _latin_stems(ink: Strokes, frame) -> list[_PenPath]:
    """Observe real ascenders and crossbars even in a differently formed letter."""
    stems = []
    for raw in ink:
        path = _normalize(raw, frame)
        if len(path) < 2:
            continue
        for section in (path, path[1:len(path) * 3 // 4], path[len(path) // 4:-1]):
            if len(section) < 2:
                continue
            trace = _sample(section, _POINTS)
            x0, y0 = trace[0]
            x1, y1 = trace[-1]
            dx, dy = abs(x1 - x0), abs(y1 - y0)
            if max(dx, dy) < .32 or min(dx, dy) > .33 * max(dx, dy) or dist(trace[0], trace[-1]) < .87 * _length(trace):
                continue
            if dx > dy:
                center = (y0 + y1) / 2
                start, end = (x0, center), (x1, center)
            else:
                center = (x0 + x1) / 2
                start, end = (center, y0), (center, y1)
            guide = _sample((start, end), _POINTS)
            offsets = tuple((x - a, y - b) for (x, y), (a, b) in zip(trace, guide))
            stems.extend((_PenPath(_descriptor(guide), offsets, .039),
                          _PenPath(_descriptor(guide[::-1]), offsets[::-1], .039)))
            break
    return stems


def _pick_pen_path(candidate: tuple, examples: list[_PenPath]) -> _PenPath | None:
    shape, x, y, length = candidate
    best, lowest = None, float("inf")
    for example in examples:
        outline, a, b, size = example.descriptor
        difference = _error(shape, outline)
        if difference > .022 or (length < .1) != (size < .1):
            continue
        loss = difference * 2.2 + .040 * ((x - a) ** 2 + (y - b) ** 2) + .013 * (length - size) ** 2
        loss += example.fit * .85
        if loss < lowest:
            best, lowest = example, loss
    return best if lowest <= .071 else None


def _direction_key(descriptor: tuple) -> tuple[int, int]:
    shape = descriptor[0]
    x, y = shape[-1]
    if hypot(x, y) < .31:
        x, y = shape[len(shape) // 2]
    return round(x * 3), round(y * 3)


def _fit_paths(reference: Stroke, placed: Stroke, frame, example: _PenPath,
               junctions: tuple[bool, bool]) -> Stroke:
    # Transfer the observed path relative to its structural landmarks. Keep
    # displacement within the target stroke's neighborhood and preserve corners.
    width, height = frame[2:]
    steps = tuple(accumulate((dist(a, b) for a, b in pairwise(reference)), initial=0.))
    if steps[-1] <= 1e-8:
        return placed
    size = steps[-1]
    scale = size / max(.13, example.descriptor[-1])
    bound = min(.115, max(.024, size * .18))
    positions = sorted({*(step / size for step in steps), *(i / (_POINTS - 1) for i in range(_POINTS))})
    output, segment = [], 1
    for ratio in positions:
        distance = ratio * size
        while steps[segment] < distance and segment < len(steps) - 1:
            segment += 1
        span = steps[segment] - steps[segment - 1]
        blend = (distance - steps[segment - 1]) / span if span > 1e-8 else 0.
        a, b = placed[segment - 1], placed[segment]
        x, y = a[0] + (b[0] - a[0]) * blend, a[1] + (b[1] - a[1]) * blend
        index = min(_POINTS - 2, int(ratio * (_POINTS - 1)))
        mix = ratio * (_POINTS - 1) - index
        u, v = example.offsets[index], example.offsets[index + 1]
        dx, dy = (u[0] + (v[0] - u[0]) * mix) * scale, (u[1] + (v[1] - u[1]) * mix) * scale
        # Near a pre-existing junction, retain the reference endpoint rather
        # than letting independently learned pen strokes break the contact.
        strength = min(1., .25 + 5 * ratio if junctions[0] else 1.,
                       .25 + 5 * (1 - ratio) if junctions[1] else 1.)
        output.append((x + width * strength * max(-bound, min(bound, dx)),
                       y + height * strength * max(-bound, min(bound, dy))))
    return _simplify(tuple(output), .0025)


def _near_stroke(point, path: Stroke, threshold: float) -> bool:
    x, y = point
    for (ax, ay), (bx, by) in pairwise(path):
        if not (min(ax, bx) - threshold <= x <= max(ax, bx) + threshold
                and min(ay, by) - threshold <= y <= max(ay, by) + threshold):
            continue
        dx, dy = bx - ax, by - ay
        squared = dx ** 2 + dy ** 2
        blend = max(0., min(1., ((x - ax) * dx + (y - ay) * dy) / squared)) if squared else 0.
        if (x - ax - blend * dx) ** 2 + (y - ay - blend * dy) ** 2 <= threshold ** 2:
            return True
    return False


class PersonalComposer:
    """Transfer only observed ink with a reliable structural correspondence."""

    def __init__(self, samples: dict[str, Strokes]):
        self.samples = samples
        self.components = ComponentLibrary()
        self.metrics = {}
        self.examples: dict[tuple[bool, int, int], list[_PenPath]] = {}
        self.find_pen_path = lru_cache(maxsize=4096)(self._find_pen_path)
        sizes: dict[bool, list[tuple]] = {True: [], False: []}
        for char, ink in sorted(samples.items()):
            guide = glyph(char)
            if not guide or not ink:
                continue
            wide = _wide(char)
            reference = _frame(guide)
            drawn = _frame(ink)
            if (min(reference[2:]) >= .22 and min(drawn[2:]) >= .17
                    and .35 <= drawn[2] / reference[2] <= 1.45
                    and .35 <= drawn[3] / reference[3] <= 1.45):
                x, y, w, h = reference
                left, top, width, height = drawn
                sx, sy = width / w, height / h
                sizes[wide].append((sx, sy, left + width / 2 - sx * (x + w / 2),
                                    top + height / 2 - sy * (y + h / 2)))

            matches = _matches(guide, ink, flexible=not wide)
            if wide:
                self.components.add_sample(char, guide, ink, _complete_pen_matches(matches))
            for index, match in matches.items():
                path = _sample(_normalize(guide[index], reference), _POINTS)
                desc = _descriptor(path)
                offsets = tuple((x - a, y - b) for (x, y), (a, b) in zip(match.stroke, path))
                self.examples.setdefault((wide, *_direction_key(desc)), []).append(_PenPath(desc, offsets, match.error))
            if char.isascii() and char.isalpha():
                for example in _latin_stems(ink, drawn):
                    self.examples.setdefault((False, *_direction_key(example.descriptor)), []).append(example)

        for wide, rows in sizes.items():
            self.metrics[wide] = tuple(map(median, zip(*rows))) if rows else (1., 1., 0., 0.)

    def _find_pen_path(self, wide: bool, descriptor: tuple) -> _PenPath | None:
        x, y = _direction_key(descriptor)
        examples = [
            example
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
            for example in self.examples.get((wide, x + dx, y + dy), ())
        ]
        return _pick_pen_path(descriptor, examples)

    def synthesize(self, char: str) -> tuple[Strokes | None, str]:
        if char in self.samples:
            return self.samples[char], "sample"
        guide = glyph(char)
        if not guide:
            return guide, "fallback" if guide is not None else "missing"
        wide = _wide(char)
        sx, sy, dx, dy = self.metrics[wide]
        frame = _frame(guide)
        placed = tuple(tuple((x * sx + dx, y * sy + dy) for x, y in stroke) for stroke in guide)
        fit_frame = _frame(placed)
        component_starts, component_indices = {}, set()
        for part in self.components.place(char, guide, placed) if wide else ():
            ink = tuple(_simplify(stroke, .0025) for stroke in part.ink)
            if part.guide_groups:
                component_starts.update((group[0], (stroke,)) for group, stroke in zip(part.guide_groups, ink))
            else:
                component_starts[part.guide_indices[0]] = ink
            component_indices.update(part.guide_indices)
        paths, covered = [], len(component_indices)
        for index, (source, template) in enumerate(zip(guide, placed)):
            if index in component_indices:
                paths.extend(component_starts.get(index, ()))
                continue
            normalized = _normalize(source, frame)
            sampled = _sample(normalized, _POINTS)
            example = self.find_pen_path(wide, _descriptor(sampled)) if char.isalnum() else None
            if example is not None:
                others = guide[:index] + guide[index + 1:]
                junctions = tuple(any(_near_stroke(point, other, .021) for other in others) for point in (source[0], source[-1]))
                paths.append(_fit_paths(normalized, template, fit_frame, example, junctions))
                covered += 1
            else:
                paths.append(template)
        if not covered:
            return guide, "fallback"
        return _within_em(tuple(paths)), "generated" if covered / len(guide) >= .75 else "assisted"

    def compose(self, char: str) -> Strokes | None:
        return self.synthesize(char)[0]
