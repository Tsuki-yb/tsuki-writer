"""Map GRBL coordinates to fractional strokes without treating buffered lines as ink."""

import math
from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate

from .model import Stroke, Strokes

XYZ = tuple[float, float, float]


@dataclass(frozen=True)
class Trace:
    origin: XYZ  # confirmed paper corner, at reference Z, in work coordinates
    offset: XYZ  # machine minus work
    actual: XYZ  # latest observed position, including pen-up moves
    cursor: float  # whole strokes plus arc-length fraction of the active one
    limit: int  # exclusive end of this run


def _lengths(stroke: Stroke):
    return tuple(accumulate((math.dist(a, b) for a, b in zip(stroke, stroke[1:])), initial=0.0))


def tail(stroke: Stroke, fraction: float) -> Stroke:
    if not fraction or len(stroke) == 1:
        return stroke
    lengths = _lengths(stroke)
    if not lengths[-1]:
        return stroke
    distance = lengths[-1] * fraction
    i = min(len(stroke) - 1, bisect_right(lengths, distance))
    a, b = stroke[i-1], stroke[i]
    t = (distance - lengths[i-1]) / (lengths[i] - lengths[i-1]) if lengths[i] > lengths[i-1] else 1
    return ((a[0] + (b[0]-a[0])*t, a[1] + (b[1]-a[1])*t), *stroke[i:])


def portion(strokes: Strokes, cursor: float, limit: int) -> Strokes:
    if type(limit) is not int or not 0 <= cursor < limit <= len(strokes):
        raise ValueError("Invalid stroke range")
    i = int(cursor)
    return (tail(strokes[i], cursor-i), *strokes[i+1:limit])


class PathTracker:
    """Index the exact G0, down, G1..., up sequence emitted by _page_program."""

    def __init__(self, strokes: Strokes, start: float, origin: XYZ, offset: XYZ,
                 initial: XYZ, up: float, down: float):
        self.strokes = strokes
        self.start = self.cursor = start
        self.origin, self.offset = origin, offset
        self.initial = self._local(initial)
        self.up, self.down = up, down
        self.ends = tuple(accumulate((len(stroke) + 2 for stroke in strokes), initial=5))
        self.index = -1
        self.lengths = ()

    def _local(self, xyz: XYZ):
        return xyz[0] - self.origin[0], self.origin[1] - xyz[1], xyz[2]

    def _segment(self, line: int):
        i = bisect_right(self.ends, line - 1) - 1
        if i < 0:
            return self.initial, (*self.initial[:2], self.up), 0, 0
        if i == len(self.strokes):
            return (*self.strokes[-1][-1], self.up), (0, 0, self.up), i, i
        stroke = self.strokes[i]
        step = line - self.ends[i]
        if step == 1:
            before = self.strokes[i-1][-1] if i else self.initial[:2]
            return (*before, self.up), (*stroke[0], self.up), i, i
        if step == 2:
            return (*stroke[0], self.up), (*stroke[0], self.down), i, i
        if step == len(stroke) + 2:
            return (*stroke[-1], self.down), (*stroke[-1], self.up), i+1, i+1
        if i != self.index:
            self.index = i
            self.lengths = _lengths(stroke)
        j = step - 2
        a, b = self.lengths[j-1:j+1]
        length = self.lengths[-1] or 1
        return (*stroke[j-1], self.down), (*stroke[j], self.down), i+a/length, i+b/length

    def observe(self, xyz: XYZ, accepted: int, sent: int, idle: bool) -> Trace:
        point = self._local(xyz)
        # Acknowledged lines can still be in the planner. Search only the
        # bounded queue neighbourhood, even on a single very long polyline.
        best, progress = math.inf, 0.0
        if idle and accepted == sent and accepted >= 5:
            # The planner is drained at a verified lift or the final return.
            progress = bisect_right(self.ends, accepted) - 1
        else:
            for line in range(max(5, accepted-32), sent+1):
                a, b, left, right = self._segment(line)
                delta = tuple(y-x for x, y in zip(a, b))
                dot = sum((p-x)*d for p, x, d in zip(point, a, delta))
                t = max(0., min(1., dot / (sum(d*d for d in delta) or 1)))
                distance = sum((p-x-t*d)**2 for p, x, d in zip(point, a, delta))
                if distance < best:
                    best, progress = distance, left + t*(right-left)
        if progress < 1:
            progress = self.start + max(0., progress) * (1 - self.start % 1)
        else:
            progress += int(self.start)
        self.cursor = max(self.cursor, progress)
        return Trace(self.origin, self.offset, xyz, self.cursor, int(self.start) + len(self.strokes))
