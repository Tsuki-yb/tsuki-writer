from dataclasses import dataclass, field, replace
from math import inf, isfinite, nextafter
from typing import TypeAlias


Point: TypeAlias = tuple[float, float]
Stroke: TypeAlias = tuple[Point, ...]
Strokes: TypeAlias = tuple[Stroke, ...]
DEFAULT_PEN_LIFT_MM = 0.8
MAX_PEN_LIFT_MM = 3.0
START_CORNERS = ("auto", "top_left", "top_right", "bottom_right", "bottom_left")


@dataclass(frozen=True)
class FontGlyph:
    strokes: Strokes
    advance_em: float


@dataclass(frozen=True)
class VectorShape:
    width_mm: float
    height_mm: float
    strokes: Strokes


@dataclass(frozen=True)
class PageItem:
    """A draggable object covering the stroke indices [start, stop)."""

    start: int
    stop: int
    kind: str


@dataclass(frozen=True)
class Page:
    width_mm: float
    height_mm: float
    strokes: Strokes
    origin_mm: Point = (0.0, 0.0)
    items: tuple[PageItem, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class PageTravel:
    left: float
    right: float
    away: float
    toward: float


def rotate_page(page: Page, degrees: int) -> Page:
    """Rotate physical page geometry clockwise and retain the same task-start corner."""
    if degrees not in (0, 90, 180, 270):
        raise ValueError("Page rotation must be 0, 90, 180, or 270 degrees.")
    if degrees == 0:
        return page
    width, height = page.width_mm, page.height_mm

    def transform(point: Point) -> Point:
        horizontal, vertical = point
        if degrees == 90:
            return height - vertical, horizontal
        if degrees == 180:
            return width - horizontal, height - vertical
        return vertical, width - horizontal

    size = (height, width) if degrees in (90, 270) else (width, height)
    return Page(*size, tuple(tuple(map(transform, stroke)) for stroke in page.strokes),
                transform(page.origin_mm), page.items)


def with_start_corner(page: Page, corner: str) -> Page:
    """Select a physical paper corner after rotation without changing the strokes."""
    if corner not in START_CORNERS:
        raise ValueError("Unknown page start corner.")
    if corner == "auto":
        return page
    x = page.width_mm if corner in ("top_right", "bottom_right") else 0.0
    y = page.height_mm if corner in ("bottom_left", "bottom_right") else 0.0
    return replace(page, origin_mm=(x, y))


def _finite_mm(value: float, label: str) -> float:
    if type(value) in (int, float):
        try:
            number = float(value)
            if isfinite(number):
                return number
        except OverflowError:
            pass
    raise ValueError(f"{label} must be a finite number.")


def _validate_page_items(page: Page) -> Point:
    if not isinstance(page, Page):
        raise ValueError("Expected a Page.")
    width = _finite_mm(page.width_mm, "Page width")
    height = _finite_mm(page.height_mm, "Page height")
    if min(width, height) <= 0:
        raise ValueError("Page dimensions must be positive.")
    if not isinstance(page.strokes, tuple) or not isinstance(page.items, tuple):
        raise ValueError("Page strokes and items must be tuples.")
    previous_stop = 0
    for item in page.items:
        if (not isinstance(item, PageItem) or item.kind not in ("text", "drawing", "table")
                or type(item.start) is not int or type(item.stop) is not int
                or not previous_stop <= item.start < item.stop <= len(page.strokes)):
            raise ValueError("Page items must have valid, ordered, disjoint stroke ranges.")
        previous_stop = item.stop
    return width, height


def _item_strokes(page: Page, item_index: int) -> Strokes:
    if type(item_index) is not int or not 0 <= item_index < len(page.items):
        raise ValueError("Page item index is out of range.")
    item = page.items[item_index]
    return page.strokes[item.start:item.stop]


def _point_mm(point: Point, label: str) -> Point:
    if not isinstance(point, (tuple, list)) or len(point) != 2:
        raise ValueError(f"{label} must have two coordinates.")
    return _finite_mm(point[0], label), _finite_mm(point[1], label)


def _limit_item_delta(strokes: Strokes, size: Point, offset: Point) -> Point:
    dx_mm, dy_mm = _point_mm(offset, "Page item offset")
    width, height = size
    left = top = inf
    right = bottom = -inf
    for stroke in strokes:
        if not isinstance(stroke, (tuple, list)):
            raise ValueError("A page item stroke must be a sequence of points.")
        for point in stroke:
            x, y = _point_mm(point, "Page item point")
            left, right = min(left, x), max(right, x)
            top, bottom = min(top, y), max(bottom, y)
    if left == inf or not (0 <= left <= right <= width and 0 <= top <= bottom <= height):
        raise ValueError("A page item must have ink within the paper bounds.")

    def limit(delta: float, low: float, high: float, extent: float) -> float:
        clamped = max(-low, min(extent - high, delta))
        # Rounding the subtraction can put the translated edge just outside the paper.
        return nextafter(clamped, -inf) if high + clamped > extent else clamped

    return limit(dx_mm, left, right, width), limit(dy_mm, top, bottom, height)


def limit_page_item_delta(page: Page, item_index: int, dx_mm: float, dy_mm: float) -> Point:
    """Clamp a translation in the supplied page's x-right, y-down millimeter coordinates."""
    size = _validate_page_items(page)
    return _limit_item_delta(_item_strokes(page, item_index), size, (dx_mm, dy_mm))


def move_page_items(page: Page, offsets: dict[int, Point]) -> Page:
    """Translate stroke groups from the supplied page, preserving their order and origin.

    Pass the original page and absolute offsets to rebuild a series of edits.
    """
    size = _validate_page_items(page)
    if not isinstance(offsets, dict):
        raise ValueError("Page item offsets must be a dictionary.")
    moved: list[Stroke] | None = None
    for index, offset in offsets.items():
        source = _item_strokes(page, index)
        dx, dy = _limit_item_delta(source, size, offset)
        if dx == dy == 0:
            continue
        if moved is None:
            moved = list(page.strokes)
        item = page.items[index]
        moved[item.start:item.stop] = [
            tuple((x + dx if dx else x, y + dy if dy else y) for x, y in stroke)
            for stroke in source
        ]
    return page if moved is None else replace(page, strokes=tuple(moved))


def page_travel(page: Page) -> PageTravel:
    """Compute signed travel including the return to the chosen start corner."""
    origin_x, origin_y = page.origin_mm
    low_x = high_x = origin_x
    low_y = high_y = origin_y
    for stroke in page.strokes:
        for horizontal, vertical in stroke:
            low_x, high_x = min(low_x, horizontal), max(high_x, horizontal)
            low_y, high_y = min(low_y, vertical), max(high_y, vertical)
    return PageTravel(origin_x - low_x, high_x - origin_x, origin_y - low_y, high_y - origin_y)
