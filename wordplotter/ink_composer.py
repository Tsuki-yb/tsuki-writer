"""Compose from complete original pen paths using literal symbolic Hanzi IDS.

Juxtaposition uses measured whitespace. A small set of full enclosures can
reuse an observed outer frame with its original lift sequence. Coordinates
in this module come from the supplied samples.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property, lru_cache
from itertools import pairwise
from math import isfinite
from pathlib import Path
from statistics import median

from .model import Strokes


Box = tuple[float, float, float, float]
_ROLES = {"⿰": ("left", "right"), "⿱": ("top", "bottom"),
          "⿲": ("left", "middle-x", "right"), "⿳": ("top", "middle-y", "bottom")}
_ARITY = {op: len(roles) for op, roles in _ROLES.items()} | dict.fromkeys("⿴⿵⿶⿷⿸⿹⿺⿻", 2)
_SIMPLE = frozenset("一丨丿丶乀乁乚乛亅乙")


def _needs_position(label: str, role: str) -> bool:
    # Left 阝 (阜) and right 阝 (邑) share a code point. Other encoded
    # variants such as 氵, 忄 and ⺼ already have distinct literal IDS keys.
    return label == "阝" and role != "whole"


@lru_cache(1)
def _dictionary() -> dict[str, str]:
    path = Path(__file__).with_name("data") / "hanzi_components" / "ink_ids.tsv"
    with path.open(encoding="utf-8") as stream:
        return dict(line.rstrip().split("\t") for line in stream if not line.startswith("#"))


@lru_cache(1)
def _unique_names() -> dict[str, str]:
    names = defaultdict(list)
    for char, ids in _dictionary().items():
        names[ids].append(char)
    return {ids: chars[0] for ids, chars in names.items() if len(chars) == 1 and "？" not in ids}


@lru_cache(maxsize=None)
def _children(ids: str) -> tuple[str, ...]:
    """Keep each operand's entire prefix expression, including anonymous groups."""
    result = []
    start = 1
    for _ in range(_ARITY[ids[0]]):
        end, pending = start, 1
        while pending:
            pending += _ARITY.get(ids[end], 0) - 1
            end += 1
        result.append(ids[start:end])
        start = end
    if start != len(ids):
        raise ValueError(f"Trailing characters in IDS {ids!r}")
    return tuple(result)


def _structure(label: str) -> str:
    ids = label if len(label) > 1 else _dictionary().get(label, "")
    if not ids or ids[0] not in _ROLES or "？" in ids:
        return ""
    # A directional IDS can describe touching/interlocking strokes (土, 口,
    # 工, 士 ...). Whitespace layout is unsafe for these primitive compounds.
    if label not in ("二", "三") and any(child in _SIMPLE for child in _children(ids)):
        return ""
    return ids


def _bounds(ink: Strokes) -> Box:
    xs, ys = zip(*(point for stroke in ink for point in stroke))
    return min(xs), min(ys), max(xs), max(ys)


def _fit(ink: Strokes, source: Box, target: Box, *, standalone: bool) -> Strokes:
    scales = [(target[i + 2] - target[i]) / (source[i + 2] - source[i])
              for i in (0, 1) if source[i + 2] > source[i]]
    scale = min(scales, default=1.)
    sx = sy = scale
    width, height = source[2] - source[0], source[3] - source[1]
    if standalone and min(width, height) > .20 * max(width, height):
        # A standalone square may need to become a tall side or a wide top.
        # Limit the change of aspect and apply it to the complete pen group.
        sx, sy = (min(s, 1.6 * scale) for s in scales)
    dx, dy = ((target[i] + target[i + 2] - s * (source[i] + source[i + 2])) / 2
              for i, s in enumerate((sx, sy)))
    return tuple(tuple((min(1., max(0., x * sx + dx)), min(1., max(0., y * sy + dy)))
                       for x, y in pen) for pen in ink)


def _split(ink: Strokes, axis: int, count: int) -> tuple[Strokes, ...]:
    """Find unique interior whitespace seams in whole-pen projections."""
    intervals = []
    for pen in ink:
        coords = [p[axis] for p in pen]
        intervals.append((min(coords), max(coords)))
    start = min(a for a, _ in intervals)
    span = max(b for _, b in intervals) - start
    if span <= 1e-8:
        return ()
    cuts = []
    edge = start
    for a, b in sorted(intervals):
        middle = (a + edge) / 2
        if a - edge > .018 * span and .13 < (middle - start) / span < .87:
            cuts.append(middle)
        edge = max(edge, b)
    if len(cuts) != count - 1:
        return ()
    groups = [[] for _ in range(count)]
    for pen, (a, _) in zip(ink, intervals):
        groups[sum(a > cut for cut in cuts)].append(pen)
    return tuple(tuple(group) for group in groups)


def _split_children(ink: Strokes, axis: int, children: tuple[str, ...]) -> tuple[Strokes, ...]:
    groups = _split(ink, axis, len(children))
    if groups:
        return groups
    # E.g. 三 is ⿱一二 and a writer can leave two equally clear gaps.
    # With exactly one expandable same-axis child, IDS determines which
    # adjacent bands belong to that child. Keep their original pen order.
    sizes = []
    for child in children:
        ids = _structure(child)
        aligned = ids and int(ids[0] in "⿱⿳") == axis
        sizes.append(len(_children(ids)) if aligned else 1)
    if sum(size > 1 for size in sizes) != 1:
        return ()
    bands = _split(ink, axis, sum(sizes))
    if not bands:
        return ()
    result = []
    start = 0
    for size in sizes:
        pens = {id(pen) for band in bands[start:start + size] for pen in band}
        result.append(tuple(pen for pen in ink if id(pen) in pens))
        start += size
    return tuple(result)


@dataclass(frozen=True)
class _Ink:
    char: str
    paths: Strokes
    bounds: Box
    standalone: bool


@dataclass(frozen=True)
class _Enclosure:
    donor: str
    opening: Strokes
    closing: Strokes
    inside: Box


def _continuous_span(intervals, lo, hi):
    """Require actual projected edge segments across the specified span."""
    edge = lo
    for a, b in sorted(intervals):
        if a > edge + .015:
            break
        edge = max(edge, b)
    return edge >= hi


def _enclosure(char: str, ink: Strokes, bounds: Box) -> _Enclosure | None:
    # Inspect in bounding-box units. Return slices of the unmodified input.
    width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    if min(width, height) < 1e-8 or len(ink) < 3:
        return None
    norm = tuple(tuple(((x - bounds[0]) / width, (y - bounds[1]) / height) for x, y in pen)
                 for pen in ink)
    boxes = [_bounds((pen,)) for pen in norm]
    # Look for a low, nearly horizontal sealing pen with endpoints on
    # opposite sides. Some plotter fonts split tiny pieces off its ends.
    def is_seal(i):
        left, top, right, bottom = boxes[i]
        return (top >= .68 and bottom - top <= .12 and left <= .18 and right >= .82
                and abs(norm[i][-1][0] - norm[i][0][0]) >= .66)

    last = next((i for i in reversed(range(len(ink))) if is_seal(i)), None)
    if last is None:
        return None
    ends = norm[last][0], norm[last][-1]

    def is_seal_tip(i):
        pen = norm[i]
        return any((a, b) in (pen[0], pen[-1])
                   and all(max(abs(x - a), abs(y - b)) < .045 for x, y in pen)
                   for a, b in ends)

    if any(not is_seal_tip(i) for i in range(last + 1, len(ink))):
        return None
    closing = last
    while closing and is_seal_tip(closing - 1):
        closing -= 1

    def on_edge(box):
        return box[0] <= .045 or box[1] <= .045 or box[2] >= .955

    middle = next((i for i in range(closing) if not on_edge(boxes[i])), closing)
    if middle == 0 or middle == closing or any(on_edge(b) for b in boxes[middle:closing]):
        return None
    x0, y0, x1, y1 = _bounds(norm[middle:closing])
    if min(x1 - x0, y1 - y0) < .18 or y1 + .025 >= min(box[1] for box in boxes[closing:]):
        return None

    # Verify a clear rectangular slot even for segments with no sampled point
    # in the middle. Require coverage of the roof and both walls.
    left, right, roof = [], [], []
    for pen in norm[:middle]:
        for (a, b), (c, d) in zip(pen, pen[1:] or pen):
            xmin, xmax = sorted((a, c))
            ymin, ymax = sorted((b, d))
            # A return beneath the occupied columns would close the frame
            # early. Inside these columns only the roof belongs to the prefix.
            if xmax >= x0 - .02 and xmin <= x1 + .02 and ymax >= y0 - .02:
                return None
            if xmax < min(.22, x0 - .02):
                left.append((ymin, ymax))
            if xmin > max(.78, x1 + .02):
                right.append((ymin, ymax))
            if ymax < y0 - .02:
                roof.append((xmin, xmax))
    # Both side walls must reach the sealing stroke, allowing small gaps in
    # handwriting. If *both* continue well past it, a low interior horizontal
    # could be masquerading as the seal of an unfinished frame.
    if not _continuous_span(roof, min(.18, x0), max(.82, x1)):
        return None
    walls = tuple(zip((left, right), sorted(ends)))
    if not all(_continuous_span(side, y0, max(y1, end_y - .15)) for side, (_, end_y) in walls):
        return None
    if all(max(b for _, b in side) > end_y + .16 for side, (_, end_y) in walls):
        return None
    return _Enclosure(char, ink[:middle], ink[closing:], _bounds(ink[middle:closing]))


@dataclass(frozen=True)
class _Enclosed:
    frame: _Enclosure
    inside_char: str
    paths: Strokes


@dataclass(frozen=True)
class _Assembly:
    ids: str
    parts: tuple["_Ink | _Assembly", ...]


@dataclass(frozen=True)
class _Missing:
    labels: tuple[str, ...]
    partial: bool = False


def _median_box(boxes: Iterable[Box]) -> Box:
    return tuple(map(median, zip(*boxes)))


def _in_box(relative: Box, frame: Box) -> Box:
    return tuple(frame[i % 2] + value * (frame[i % 2 + 2] - frame[i % 2])
                 for i, value in enumerate(relative))


def _operand_keys(ids: str):
    return tuple((ids[0], i, child) for i, child in enumerate(_children(ids)))


def _matched_observations(table, ids: str):
    # Prefer an observed complete layout. A partial match needs the same
    # literal operand in the same slot; a shared IDS operator alone says
    # nothing about how much space that operand needs.
    exact = table.get(ids)
    return [exact or table.get(key) for key in _operand_keys(ids)]


class InkComposer:
    """A snapshot of one writer's original, labeled strokes in normalized em space."""

    def __init__(self, samples: Mapping[str, Strokes]):
        self._ink: dict[tuple[str, str], _Ink] = {}
        self._plans: dict[tuple[str, str], _Ink | _Assembly | _Enclosed | _Missing] = {}
        profiles = defaultdict(list)
        instances = defaultdict(list)
        compound_boxes = defaultdict(list)
        boxes = []
        for char, paths in sorted(samples.items()):
            if len(char) != 1 or not paths or not all(paths):
                continue
            ink = tuple(tuple((x, y) for x, y in pen) for pen in paths)
            if any(not isfinite(v) or not 0 <= v <= 1 for pen in ink for p in pen for v in p):
                continue
            bounds = _bounds(ink)
            self._ink[char, "whole"] = _Ink(char, ink, bounds, True)
            if ord(char) >= 0x2E80 and bounds[:2] != bounds[2:]:
                boxes.append(bounds)
            if self._harvest(char, char, ink, bounds, profiles, instances, set()):
                ids = _structure(char)
                for key in (ids, *_operand_keys(ids)):
                    compound_boxes[key].append(bounds)

        # Cross-axis size and offset, slot proportions, and the empty space
        # between slots are all observable without a reference glyph.
        self._profiles = {key: tuple(_median_box(column) for column in zip(*layouts))
                          for key, layouts in profiles.items()}
        for key, examples in instances.items():
            typical = _median_box(box for box, _ in examples)
            _, self._ink[key] = min(examples, key=lambda entry: sum(
                (v - avg) ** 2 for v, avg in zip(entry[0], typical)))
        self._frame = self._writer_frame(boxes)
        self._frames = {key: self._writer_frame(group) for key, group in compound_boxes.items()}
        # Prefer 国's occupied slot for its broader interior. Keep the frame
        # and slot from the same observation, including the actual closing pens.
        self._enclosures = []
        for char in "国回":
            sample = self._ink.get((char, "whole"))
            if sample and _dictionary().get(char, "").startswith("⿴囗"):
                frame = _enclosure(char, sample.paths, sample.bounds)
                if frame:
                    self._enclosures.append(frame)

    @staticmethod
    def _writer_frame(boxes: list[Box]) -> Box:
        if not boxes:
            return (0., 0., 1., 1.)
        frame = list(_median_box(boxes))
        # One thin sample (including an exactly horizontal 一) still provides
        # a writer size and center. Give a stack room along its empty axis.
        for axis in (0, 1):
            other = 1 - axis
            span = frame[other + 2] - frame[other]
            if frame[axis + 2] - frame[axis] < .15 * span:
                extent = .7 * span
                lo = (frame[axis] + frame[axis + 2] - extent) / 2
                frame[axis] = min(1. - extent, max(0., lo))
                frame[axis + 2] = frame[axis] + extent
        return tuple(frame)

    def _harvest(self, char, label, ink, bounds, profiles, instances, ancestors):
        ids = _structure(label)
        if not ids or ids in ancestors:
            return False
        op = ids[0]
        children = _children(ids)
        axis = int(op in "⿱⿳")
        groups = _split_children(ink, axis, children)
        if not groups or any(bounds[i + 2] - bounds[i] < 1e-8 for i in (0, 1)):
            return False
        boxes = tuple(_bounds(group) for group in groups)
        if any(box[:2] == box[2:] for box in boxes):
            return False
        layout = tuple(tuple((value - bounds[i % 2]) / (bounds[i % 2 + 2] - bounds[i % 2])
                             for i, value in enumerate(box)) for box in boxes)
        profiles[ids].append(layout)
        for i, (child, role, group, box) in enumerate(zip(children, _ROLES[op], groups, boxes)):
            profiles[op, i, child].append(layout)
            instances[child, role].append((layout[i], _Ink(char, group, box, False)))
            if not _needs_position(child, role):
                self._harvest(char, child, group, box, profiles, instances, ancestors | {ids})
        return True

    def _resolve_enclosure(self, label: str, child: str) -> _Enclosed | _Missing:
        inside = self._ink.get((child, "whole"))
        if inside is None:
            return _Missing((child,), partial=True)
        for frame in self._enclosures:
            slot = frame.inside
            fitted = _fit(inside.paths, inside.bounds, slot, standalone=True)
            box = _bounds(fitted)
            # A dot or very thin replacement cannot fill the observed
            # two-dimensional interior even after bounded aspect fitting.
            if all(box[i + 2] - box[i] >= .50 * (slot[i + 2] - slot[i]) for i in (0, 1)):
                return _Enclosed(frame, inside.char, fitted)
        return _Missing((label,))

    def _resolve(self, label, role="whole", ancestors=frozenset()):
        key = label, role
        if key in self._plans:
            return self._plans[key]
        observed = self._ink.get(key)
        sensitive = _needs_position(label, role)
        if observed is None and not sensitive:
            observed = self._ink.get((label, "whole"))
            if observed is None and len(label) > 1:
                # E.g. the bottom operand in 森 is literally ⿰木木. A
                # complete 林 can preserve a join across that internal seam.
                name = _unique_names().get(label)
                observed = self._ink.get((name, role)) or self._ink.get((name, "whole"))
            if observed is None and role == "whole" and label != "阝":
                for context in ("left", "right", "top", "bottom", "middle-x", "middle-y"):
                    if not _needs_position(label, context):
                        observed = self._ink.get((label, context))
                        if observed is not None:
                            break
        if observed is not None and (role == "whole" or observed.bounds[:2] != observed.bounds[2:]):
            self._plans[key] = observed
            return observed

        # Only complete, observed interiors in audited whole-character
        # enclosures. A 囗 or 口 by itself carries no observable closing slot.
        if self._enclosures and role == "whole" and label in ("囚", "因", "困"):
            literal = _dictionary().get(label, "")
            if literal.startswith("⿴囗"):
                plan = self._resolve_enclosure(label, _children(literal)[1])
                self._plans[key] = plan
                return plan

        ids = _structure(label) if not sensitive else ""
        plan = _Missing((label,))
        if ids and ids not in ancestors:
            children = _children(ids)
            resolved = tuple(self._resolve(child, slot, ancestors | {ids})
                             for child, slot in zip(children, _ROLES[ids[0]]))
            missing = []
            partial = False
            for child, result in zip(children, resolved):
                if isinstance(result, _Missing):
                    # Prefer a named sample (青 in 清/晴) to multiple leaves
                    # when no part of that child has any observed ink.
                    missing.extend((child,) if len(child) == 1 and not result.partial else result.labels)
                    partial |= result.partial
                else:
                    partial = True
            if not missing:
                plan = _Assembly(ids, resolved)
            elif any(len(item) != 1 for item in missing):
                # An anonymous unresolved subtree has no character to sample.
                plan = _Missing((label,))
            else:
                plan = _Missing(tuple(dict.fromkeys(missing)), partial)
        self._plans[key] = plan
        return plan

    @cached_property
    def candidates(self) -> tuple[str, ...]:
        """All drawable characters, including originals, in code point order."""
        labels = _dictionary().keys() | {label for label, _ in self._ink if len(label) == 1}
        return tuple(c for c in sorted(labels) if not isinstance(self._resolve(c), _Missing))

    def missing_parts(self, char: str) -> tuple[str, ...]:
        """Deduplicated missing labels in IDS order, or () for a drawable glyph.

        A positional allograph needs a sample containing that label in the
        required slot. An opaque/unsupported target can be sampled directly.
        """
        if len(char) != 1:
            return ()
        result = self._resolve(char)
        return result.labels if isinstance(result, _Missing) else ()

    def donors(self, char: str) -> tuple[str, ...]:
        """Original sample labels whose pen paths occur in this result, in IDS order."""
        if len(char) != 1:
            return ()
        def visit(node):
            if isinstance(node, _Ink):
                yield node.char
            elif isinstance(node, _Enclosed):
                yield node.frame.donor
                yield node.inside_char
            elif isinstance(node, _Assembly):
                for child in node.parts:
                    yield from visit(child)
        return tuple(dict.fromkeys(visit(self._resolve(char))))

    def _slots(self, node: _Assembly) -> tuple[Box, ...]:
        ids = node.ids
        op = ids[0]
        axis = int(op in "⿱⿳")
        cross = 1 - axis
        children = _children(ids)
        matches = _matched_observations(self._profiles, ids)
        relevant = [layout for layout in matches if layout]
        # 品, 晶, 森, etc. have one copy above a pair of the same operand.
        # With no matching measurement, give both rows the height of one
        # copy and center the upper copy over the two lower columns.
        repeated_triangle = op == "⿱" and children[1] == "⿰" + children[0] * 2
        if relevant:
            typical = tuple(_median_box(column) for column in zip(*relevant))
            seams = [(left[axis + 2] + right[axis]) / 2 for left, right in pairwise(typical)]
        else:
            # Without an observed cut, reserve more space for naturally wide
            # (or tall) ink. A side radical usually leaves room for the body.
            weights = []
            for part in node.parts:
                box = part.bounds if isinstance(part, _Ink) else self._frame
                along = box[axis + 2] - box[axis]
                across = box[cross + 2] - box[cross]
                ratio = along / max(.015, across)
                weights.append(max(.6, min(1.65, ratio ** .5)))
            if op == "⿰":
                weights[0] *= .86
                weights[1] *= 1.14
            if ids == "⿱一二":
                weights = [1., 2.]
            elif repeated_triangle:
                weights = [1., 1.]
            total = sum(weights)
        slots = []
        for i, label in enumerate(children):
            box = [0., 0., 1., 1.]
            if relevant:
                # Take axial boundaries from whole layouts together so a left
                # and a right component learned in different words cannot cross.
                lo, hi = typical[i][axis], typical[i][axis + 2]
                # A layout observed on thin strokes can have zero axial
                # extent. Give a different operand room up to the measured seam.
                left_limit = seams[i - 1] if i else 0.
                right_limit = seams[i] if i < len(seams) else 1.
                if hi - lo < .12:
                    pad = .02 if matches[i] else .30
                    lo = max(lo - pad, left_limit)
                    hi = min(hi + pad, right_limit)
                box[axis], box[axis + 2] = lo, hi
            else:
                box[axis] = (sum(weights[:i]) + (.045 if i else 0.)) / total
                box[axis + 2] = (sum(weights[:i + 1]) - (.045 if i + 1 < len(weights) else 0.)) / total
            if matches[i]:
                for j in (cross, cross + 2):
                    box[j] = matches[i][i][j]
                if box[cross + 2] - box[cross] < .02:
                    box[cross] = max(0., box[cross] - .01)
                    box[cross + 2] = min(1., box[cross + 2] + .01)
            elif i == 0 and ids in ("⿱一一", "⿱一二"):
                box[0], box[2] = .16, .84
            elif i == 0 and repeated_triangle and not relevant:
                box[0], box[2] = .25, .75
            slots.append(tuple(box))
        return tuple(slots)

    def _draw(self, node, frame):
        if isinstance(node, _Ink):
            return _fit(node.paths, node.bounds, frame, standalone=node.standalone)
        return tuple(pen for part, slot in zip(node.parts, self._slots(node))
                     for pen in self._draw(part, _in_box(slot, frame)))

    def compose(self, char: str) -> Strokes | None:
        """Return complete original or assembled ink. Missing even one part returns None."""
        if len(char) != 1:
            return None
        original = self._ink.get((char, "whole"))
        if original is not None:
            return original.paths
        plan = self._resolve(char)
        if isinstance(plan, _Missing):
            return None
        if isinstance(plan, _Enclosed):
            frame = plan.frame
            return frame.opening + plan.paths + frame.closing
        frame = self._frame
        if isinstance(plan, _Assembly):
            frames = [box for box in _matched_observations(self._frames, plan.ids) if box]
            if frames:
                frame = _median_box(frames)
        return self._draw(plan, frame)
