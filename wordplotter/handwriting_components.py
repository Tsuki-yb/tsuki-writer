"""Discover direct Hanzi components and place ink from strictly matched samples.

The bundled component table binds each membership list to ordered guide
geometry. See data/hanzi_components/SOURCES.md for provenance and licenses.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
import gzip
from hashlib import sha256
from itertools import pairwise
import json
from math import dist, isfinite
from pathlib import Path
from struct import pack

from .handwriting_synthesis import _bounds, _sample
from .model import Point, Strokes


@dataclass(frozen=True)
class Component:
    """One named direct child in the IDS, with indices in parent stroke order."""

    label: str
    guide_indices: tuple[int, ...]


@dataclass(frozen=True)
class InkMatch:
    """One complete pen stroke matched to one or more consecutive guide strokes."""

    ink_index: int
    guide_indices: tuple[int, ...]


@dataclass(frozen=True)
class PlacedComponent:
    """Transferred ink with one guide group per stroke, or an opaque contiguous group.

    An empty `guide_groups` places all ink at the first guide index and consumes
    every index in `guide_indices`.
    """

    label: str
    guide_indices: tuple[int, ...]
    ink: Strokes
    guide_groups: tuple[tuple[int, ...], ...]
    source_char: str
    source_ink_indices: tuple[int, ...]


@dataclass(frozen=True)
class _Guide:
    fingerprint: str
    components: tuple[Component, ...]


def _guide_fingerprint(reference: Strokes) -> str:
    digest = sha256()
    for stroke in reference:
        digest.update(pack(">I", len(stroke)))
        for x, y in stroke:
            digest.update(pack(">dd", x, y))
    return digest.hexdigest()


@lru_cache(maxsize=1)
def _guides() -> tuple[dict[str, _Guide], frozenset[str]]:
    path = Path(__file__).with_name("data") / "hanzi_components" / "memberships.json.gz"
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            data = json.load(stream)
        if data["version"] != 1:
            return {}, frozenset()
        guides = {
            char: _Guide(fingerprint, tuple(Component(label, tuple(indices)) for label, indices in groups))
            for char, (fingerprint, groups) in data["glyphs"].items()
        }
    except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError):
        return {}, frozenset()
    labels = frozenset(part.label for guide in guides.values() for part in guide.components)
    return guides, labels


def _verified_guide(char: str, reference: Strokes) -> _Guide | None:
    guide = _guides()[0].get(char)
    if guide and _guide_fingerprint(reference) == guide.fingerprint:
        return guide
    return None


def direct_components(char: str, reference: Strokes) -> tuple[Component, ...]:
    """Return named, validated direct IDS children for the exact standard guide.

    Use the untransformed bundled glyph as `reference`. Results are in IDS child
    order and can contain repeated labels or nonconsecutive guide indices.
    """
    guide = _verified_guide(char, reference)
    return guide.components if guide else ()


def _consecutive(indices: tuple[int, ...]) -> bool:
    return bool(indices) and indices == tuple(range(indices[0], indices[0] + len(indices)))


def _valid_strokes(strokes: Strokes) -> bool:
    return bool(strokes) and all(
        stroke and all(isfinite(x) and isfinite(y) for x, y in stroke)
        for stroke in strokes
    )


def _guide_matches(
    matches: Iterable[InkMatch], guide_count: int, ink_count: int,
) -> dict[int, InkMatch] | None:
    by_guide: dict[int, InkMatch] = {}
    used_ink: set[int] = set()
    for match in matches:
        group = match.guide_indices
        if (not 0 <= match.ink_index < ink_count or match.ink_index in used_ink
                or not _consecutive(group) or group[0] < 0 or group[-1] >= guide_count
                or any(index in by_guide for index in group)):
            return None
        by_guide.update((index, match) for index in group)
        used_ink.add(match.ink_index)
    return by_guide


def _component_matches(
    part: Component, by_guide: dict[int, InkMatch],
) -> tuple[InkMatch, ...]:
    if any(index not in by_guide for index in part.guide_indices):
        return ()
    matches = set(by_guide[index] for index in part.guide_indices)
    ordered = tuple(sorted(matches, key=lambda match: match.ink_index))
    # The equality requires full coverage and excludes ink that also owns
    # another component, or pen strokes observed in a different order.
    if tuple(index for match in ordered for index in match.guide_indices) != part.guide_indices:
        return ()
    return ordered


def _normalized(strokes: Strokes) -> Strokes:
    left, top, right, bottom = _bounds(strokes)
    width, height = right - left, bottom - top
    floor = max(width, height, .000001) * .10
    width, height = max(width, floor), max(height, floor)
    return tuple(
        tuple(((x - left) / width, (y - top) / height) for x, y in stroke)
        for stroke in strokes
    )


def _guide_shape(strokes: Strokes) -> Strokes:
    return tuple(_sample(stroke, 9) for stroke in _normalized(strokes))


def _segment_distance_squared(point: Point, start: Point, end: Point) -> float:
    x, y = point[0] - start[0], point[1] - start[1]
    dx, dy = end[0] - start[0], end[1] - start[1]
    length_squared = dx * dx + dy * dy
    along = min(1.0, max(0.0, (x * dx + y * dy) / length_squared)) if length_squared else 0.0
    return (x - along * dx) ** 2 + (y - along * dy) ** 2


def _covers_paths(probes: Strokes, paths: Strokes, rms_limit: float) -> bool:
    segments = tuple(
        segment for path in paths for segment in (tuple(pairwise(path)) or ((path[0], path[0]),))
    )
    for stroke in probes:
        offsets = [
            min(_segment_distance_squared(point, a, b) for a, b in segments)
            for point in _sample(stroke, 25)
        ]
        if max(offsets) > .23 ** 2 or sum(offsets) / len(offsets) > rms_limit ** 2:
            return False
    return True


def _whole_coverage(reference: Strokes, ink: Strokes) -> bool:
    # Check both directions so missing guide details and stray ink both count.
    guide, observed = _normalized(reference), _normalized(ink)
    return _covers_paths(guide, observed, .155) and _covers_paths(observed, guide, .12)


def _shape_error(source: Strokes, target: Strokes) -> float:
    """Compare corresponding, directed guide strokes in component coordinates."""
    error = 0.0
    for a, b in zip(source, target):
        distances = tuple(dist(point, other) for point, other in zip(a, b))
        mean_square = sum(value ** 2 for value in distances) / len(distances)
        if mean_square > .22 ** 2 or max(distances[0], distances[-1]) > .30:
            return float("inf")
        error += mean_square
    return error / len(target)


def _fit_axis(source_low: float, source_high: float, target_low: float, target_high: float):
    source_span, target_span = source_high - source_low, target_high - target_low
    if source_span <= 1e-8 and target_span > 1e-8:
        return None
    if source_span <= 1e-8:
        return lambda _: target_low + target_span / 2
    return lambda value: target_low + (value - source_low) / source_span * target_span


def _fit_ink(ink: Strokes, target: Strokes) -> Strokes:
    left, top, right, bottom = _bounds(ink)
    x0, y0, x1, y1 = _bounds(target)
    fit_x = _fit_axis(left, right, x0, x1)
    fit_y = _fit_axis(top, bottom, y0, y1)
    if fit_x is None or fit_y is None:
        return ()
    fitted = tuple(tuple((fit_x(x), fit_y(y)) for x, y in stroke) for stroke in ink)
    return fitted if all(len(set(stroke)) >= 2 for stroke in fitted) else ()


@dataclass(frozen=True)
class _Sample:
    char: str
    shape: Strokes
    ink: Strokes
    guide_groups: tuple[tuple[int, ...], ...]
    ink_indices: tuple[int, ...]


class ComponentLibrary:
    """In-memory component examples from one person's original handwriting."""

    def __init__(self):
        self._samples: dict[tuple[str, int], list[_Sample]] = defaultdict(list)

    def add_sample(
        self, char: str, reference: Strokes, ink: Strokes, matches: Iterable[InkMatch] = (),
    ) -> None:
        """Learn complete components from an aligned guide and strict ink matches.

        The caller supplies only full-pen matches it accepted. Unmatched ink
        may remain in the sample. For a standalone component label, complete
        ink can also qualify by geometric coverage when ordered matching fails.
        Use only the writer's original samples here.
        """
        guide = _verified_guide(char, reference)
        if guide is None:
            return
        by_guide = _guide_matches(matches, len(reference), len(ink))
        if by_guide is None:
            return
        parts = guide.components
        if char in _guides()[1]:
            parts += (Component(char, tuple(range(len(reference)))),)
        for part in parts:
            if len(part.guide_indices) < 2:
                continue
            ordered = _component_matches(part, by_guide)
            if ordered:
                ink_indices = tuple(match.ink_index for match in ordered)
            elif part.label == char:
                ink_indices = tuple(range(len(ink)))
            elif (len(ink) == len(reference) and _consecutive(part.guide_indices)
                  and any(index in by_guide for index in part.guide_indices)
                  and any(index not in part.guide_indices for index in by_guide)
                  and all((index in part.guide_indices) == (match.ink_index in part.guide_indices)
                          for index, match in by_guide.items())):
                # The remaining complete pen paths can be checked as one
                # named group when the original pen count agrees and known
                # matches on either side confirm the group's membership.
                ink_indices = part.guide_indices
            else:
                continue
            component_ink = tuple(ink[index] for index in ink_indices)
            if not _valid_strokes(component_ink) or any(len(set(stroke)) < 2 for stroke in component_ink):
                continue
            component_guide = tuple(reference[index] for index in part.guide_indices)
            if not ordered and not _whole_coverage(component_guide, component_ink):
                continue
            positions = {index: position for position, index in enumerate(part.guide_indices)}
            groups = tuple(tuple(positions[index] for index in match.guide_indices) for match in ordered)
            self._samples[part.label, len(part.guide_indices)].append(
                _Sample(char, _guide_shape(component_guide), component_ink, groups, ink_indices)
            )

    def place(
        self, char: str, reference: Strokes, personalized_reference: Strokes,
    ) -> tuple[PlacedComponent, ...]:
        """Fit matching components into the corresponding personalized guide bounds.

        Both guides must use the bundled stroke order. Pass the standard glyph
        first and the same guide after applying the caller's em metrics second.
        Placements are sorted by their first guide index. Interleaved indices
        can occur, so assemble the glyph using each pen stroke's guide group.
        When no direct child can be placed, a matching example may supply a
        standalone target whose exact label is known as a component.
        """
        if len(personalized_reference) != len(reference):
            return ()
        guide = _verified_guide(char, reference)
        if guide is None:
            return ()
        placements = []
        for part in guide.components:
            placement = self._place_part(part, reference, personalized_reference)
            if placement is not None:
                placements.append(placement)
        if not placements and char in _guides()[1]:
            whole = Component(char, tuple(range(len(reference))))
            placement = self._place_part(whole, reference, personalized_reference)
            if placement is not None:
                return (placement,)
        return tuple(sorted(placements, key=lambda part: part.guide_indices[0]))

    def _place_part(
        self, part: Component, reference: Strokes, personalized_reference: Strokes,
    ) -> PlacedComponent | None:
        indices = part.guide_indices
        examples = self._samples.get((part.label, len(indices)), ())
        if not examples:
            return None
        target = tuple(personalized_reference[index] for index in indices)
        if not _valid_strokes(target):
            return None
        shape = _guide_shape(tuple(reference[index] for index in indices))
        best, best_error = None, float("inf")
        for sample in examples:
            error = _shape_error(sample.shape, shape)
            if error >= best_error:
                continue
            groups = tuple(tuple(indices[position] for position in group) for group in sample.guide_groups)
            if not all(_consecutive(group) for group in (groups or (indices,))):
                continue
            ink = _fit_ink(sample.ink, target)
            if ink:
                best = PlacedComponent(part.label, indices, ink, groups, sample.char, sample.ink_indices)
                best_error = error
        return best
