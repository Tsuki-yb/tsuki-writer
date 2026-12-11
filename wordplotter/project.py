"""Save editable projects and export batches from laid-out pages."""

from __future__ import annotations

import errno
import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, fields
from hashlib import sha256
from math import isfinite
from pathlib import Path
from struct import pack
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import TYPE_CHECKING, Literal

from .font import FONT_PRESETS
from .layout import MAX_LINES_PER_PAGE, Block, DocumentInput, LayoutSettings, Span, TableCell, WordTable
from .model import DEFAULT_PEN_LIFT_MM, MAX_PEN_LIFT_MM, START_CORNERS, Page, Point, VectorShape
from .stroke_fonts import FontRef

if TYPE_CHECKING:
    from .grbl import GrblConfig


@dataclass(frozen=True)
class PageMove:
    page_index: int
    page_key: str
    item_index: int
    offset_mm: Point


@dataclass(frozen=True)
class ProjectState:
    text: str
    document: DocumentInput | None
    drawings: tuple[VectorShape, ...]
    drawing_names: tuple[str, ...]
    settings: LayoutSettings
    source_label: str = ""
    page_index: int = 0
    device_port: str = "COM7"
    feed_mm_min: int = 4000
    pen_lift_mm: float = DEFAULT_PEN_LIFT_MM
    layout_moves: tuple[PageMove, ...] = ()
    font_ref: FontRef | None = None


_VERSION = 3
_MAX_PROJECT_BYTES = 16 * 1024 * 1024
_MAX_JSON_DEPTH = 24
_MAX_JSON_MARKS = 1_500_000
_JSON_MARK = re.compile(rb'\\.|["\[\]{},:]', re.DOTALL)
_PAGE_KEY = re.compile(r"[0-9a-f]{64}")
_LIMITS = {
    "text bytes": 512 * 1024,
    "blocks": 20_000,
    "spans": 40_000,
    "warnings": 20_000,
    "drawings": 2_000,
    "strokes": 60_000,
    "points": 250_000,
    "table grid slots": 250_000,
    "page moves": 20_000,
}
_FIELDS = {
    cls: tuple(field.name for field in fields(cls))
    for cls in (ProjectState, PageMove, DocumentInput, Block, Span, VectorShape, LayoutSettings, TableCell, WordTable, FontRef)
}
_MARGIN_FIELDS = ("margin_left_mm", "margin_top_mm", "margin_right_mm", "margin_bottom_mm")


def page_layout_key(page: Page) -> str:
    """Identify exactly the automatic page to which a saved move belongs."""
    digest = sha256(b"tw-layout-v1")
    digest.update(pack("!4d2I", page.width_mm, page.height_mm, *page.origin_mm, len(page.items), len(page.strokes)))
    for item in page.items:
        digest.update(pack("!2I", item.start, item.stop))
        digest.update(item.kind.encode("ascii") + b"\0")
    for stroke in page.strokes:
        digest.update(pack("!I", len(stroke)))
        for point in stroke:
            digest.update(pack("!2d", *point))
    return digest.hexdigest()


class _Budget:
    def __init__(self):
        self.remaining = _LIMITS.copy()

    def use(self, category: str, count: int, label: str) -> None:
        self.remaining[category] -= count
        if self.remaining[category] < 0:
            raise ValueError(f"{label} exceeds the project limit of {_LIMITS[category]:,} {category}.")

    def string(self, value, label: str) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{label} must be a string.")
        # A UTF-8 byte budget also bounds the size of the temporary encoding.
        if len(value) > self.remaining["text bytes"]:
            self.use("text bytes", len(value), label)
        try:
            self.use("text bytes", len(value.encode("utf-8")), label)
        except UnicodeEncodeError as exc:
            raise ValueError(f"{label} contains invalid Unicode.") from exc
        return value


def _record(value, cls, label: str, defaults: dict | None = None) -> dict:
    if isinstance(value, cls):
        value = vars(value)
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object.")
    if defaults:
        value = defaults | value
    names = _FIELDS[cls]
    for name in names:
        if name not in value:
            raise ValueError(f"{label}.{name} is required.")
    if len(value) != len(names):
        raise ValueError(f"{label} contains unknown fields.")
    return value


def _array(value, label: str) -> list | tuple:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be an array.")
    return value


def _number(value, label: str) -> float:
    if type(value) in (int, float):
        try:
            if isfinite(value):
                return value
        except OverflowError:
            pass
    raise ValueError(f"{label} must be a finite number.")


def _integer(value, label: str, minimum: int = -(2**31)) -> int:
    maximum = 2**31 - 1
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer from {minimum} to {maximum}.")
    return value


def _boolean(value, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{label} must be a boolean.")
    return value


def _nonnegative(value, label: str) -> float:
    result = _number(value, label)
    if result < 0:
        raise ValueError(f"{label} must be nonnegative.")
    return result


def _point(value, label: str) -> Point:
    point = _array(value, label)
    if len(point) != 2:
        raise ValueError(f"{label} must have two coordinates.")
    return _number(point[0], f"{label} X"), _number(point[1], f"{label} Y")


def _shape(value, label: str, budget: _Budget) -> VectorShape:
    data = _record(value, VectorShape, label)
    width = _nonnegative(data["width_mm"], f"{label}.width_mm")
    height = _nonnegative(data["height_mm"], f"{label}.height_mm")
    strokes = _array(data["strokes"], f"{label}.strokes")
    budget.use("strokes", len(strokes), label)
    result = []
    for index, stroke in enumerate(strokes):
        stroke_label = f"{label}.strokes[{index}]"
        points = _array(stroke, stroke_label)
        budget.use("points", len(points), stroke_label)
        result.append(tuple(_point(point, stroke_label) for point in points))
    return VectorShape(width, height, tuple(result))


def _span(value, label: str, budget: _Budget) -> Span:
    data = _record(value, Span, label)
    size = data["size_mm"]
    return Span(
        budget.string(data["text"], f"{label}.text"),
        None if size is None else _number(size, f"{label}.size_mm"),
        _boolean(data["formula"], f"{label}.formula"),
    )


def _block(value, label: str, budget: _Budget) -> Block:
    data = _record(value, Block, label, {"table": None, "alignment": None})
    spans = _array(data["spans"], f"{label}.spans")
    budget.use("spans", len(spans), label)
    drawing = data["drawing"]
    if drawing is not None:
        budget.use("drawings", 1, label)
        drawing = _shape(drawing, f"{label}.drawing", budget)
    alignment = data["alignment"]
    if alignment not in (None, "left", "center", "right", "justify"):
        raise ValueError(f"{label}.alignment is not supported.")
    return Block(
        tuple(_span(span, f"{label}.spans[{index}]", budget) for index, span in enumerate(spans)),
        budget.string(data["role"], f"{label}.role"),
        drawing,
        None if data["table"] is None else _table(data["table"], f"{label}.table", budget),
        alignment,
    )


def _table(value, label: str, budget: _Budget) -> WordTable:
    data = _record(value, WordTable, label)
    raw_widths = _array(data["grid_widths"], f"{label}.grid_widths")
    rows = _integer(data["row_count"], f"{label}.row_count", 1)
    if not raw_widths:
        raise ValueError(f"{label} has no columns.")
    budget.use("table grid slots", rows * len(raw_widths), label)
    widths = tuple(_integer(width, f"{label} column width", 1) for width in raw_widths)
    headers = _integer(data["header_rows"], f"{label}.header_rows", 0)
    if headers > rows:
        raise ValueError(f"{label} has more headers than rows.")
    cells = []
    occupied = set()
    for value in _array(data["cells"], f"{label}.cells"):
        cell = _record(value, TableCell, f"{label} cell")
        row = _integer(cell["row"], f"{label} cell row", 0)
        column = _integer(cell["column"], f"{label} cell column", 0)
        row_span = _integer(cell["row_span"], f"{label} cell row span", 1)
        column_span = _integer(cell["column_span"], f"{label} cell column span", 1)
        if row + row_span > rows or column + column_span > len(widths):
            raise ValueError(f"{label} cell lies outside the table grid.")
        for row_index in range(row, row + row_span):
            for column_index in range(column, column + column_span):
                slot = (row_index, column_index)
                if slot in occupied:
                    raise ValueError(f"{label} contains overlapping cells.")
                occupied.add(slot)
        blocks = _array(cell["blocks"], f"{label} cell blocks")
        budget.use("blocks", len(blocks), label)
        cells.append(TableCell(row, column, row_span, column_span,
                               tuple(_block(block, f"{label} cell block", budget) for block in blocks)))
    return WordTable(widths, rows, tuple(cells), headers)


def _document(value, budget: _Budget) -> DocumentInput | None:
    if value is None:
        return None
    data = _record(value, DocumentInput, "document")
    blocks = _array(data["blocks"], "document.blocks")
    warnings = _array(data["warnings"], "document.warnings")
    budget.use("blocks", len(blocks), "document")
    budget.use("warnings", len(warnings), "document")
    return DocumentInput(
        tuple(_block(block, f"document.blocks[{index}]", budget) for index, block in enumerate(blocks)),
        tuple(budget.string(warning, "document.warnings entry") for warning in warnings),
    )


def _settings(value) -> LayoutSettings:
    defaults = dict.fromkeys(_MARGIN_FIELDS) | {
        "rotation": 0, "font_preset": "standard", "lines_per_page": 0, "start_corner": "auto",
    }
    data = _record(value, LayoutSettings, "settings", defaults)
    rotation = _integer(data["rotation"], "settings.rotation", 0)
    if rotation not in (0, 90, 180, 270):
        raise ValueError("settings.rotation must be 0, 90, 180, or 270.")
    start_corner = data["start_corner"]
    if start_corner not in START_CORNERS:
        raise ValueError("settings.start_corner is not supported.")
    preset = data["font_preset"]
    if preset not in tuple(key for key, _ in FONT_PRESETS):
        raise ValueError("settings.font_preset is not supported.")
    lines = _integer(data["lines_per_page"], "settings.lines_per_page", 0)
    if lines > MAX_LINES_PER_PAGE:
        raise ValueError(f"settings.lines_per_page must be at most {MAX_LINES_PER_PAGE}.")
    margins = {name: None if data[name] is None else _nonnegative(data[name], f"settings.{name}")
               for name in _MARGIN_FIELDS}
    settings = LayoutSettings(
        width_mm=_number(data["width_mm"], "settings.width_mm"),
        height_mm=_number(data["height_mm"], "settings.height_mm"),
        margin_mm=_nonnegative(data["margin_mm"], "settings.margin_mm"),
        body_size_mm=_number(data["body_size_mm"], "settings.body_size_mm"),
        heading_size_mm=_number(data["heading_size_mm"], "settings.heading_size_mm"),
        line_gap_mm=_nonnegative(data["line_gap_mm"], "settings.line_gap_mm"),
        char_spacing_mm=_nonnegative(data["char_spacing_mm"], "settings.char_spacing_mm"),
        naturalness=_number(data["naturalness"], "settings.naturalness"),
        seed=_integer(data["seed"], "settings.seed"),
        respect_docx_sizes=_boolean(data["respect_docx_sizes"], "settings.respect_docx_sizes"),
        rotation=rotation,
        font_preset=preset,
        lines_per_page=lines,
        start_corner=start_corner,
        **margins,
    )
    left, top, right, bottom = settings.margins_mm
    if settings.width_mm <= left + right or settings.height_mm <= top + bottom:
        raise ValueError("settings must leave positive printable dimensions.")
    if min(settings.body_size_mm, settings.heading_size_mm) <= 0:
        raise ValueError("settings text sizes must be positive.")
    if not 0 <= settings.naturalness <= 1:
        raise ValueError("settings.naturalness must be between 0 and 1.")
    return settings


def _project(value) -> ProjectState:
    data = _record(value, ProjectState, "project", {"pen_lift_mm": DEFAULT_PEN_LIFT_MM, "layout_moves": (), "font_ref": None})
    budget = _Budget()
    reference = data["font_ref"]
    if reference is not None:
        reference = _record(reference, FontRef, "font_ref")
        reference = FontRef(reference["key"], budget.string(reference["name"], "font_ref.name"))
    drawings = _array(data["drawings"], "drawings")
    names = _array(data["drawing_names"], "drawing_names")
    if len(drawings) != len(names):
        raise ValueError("drawing_names must contain one name for each drawing.")
    budget.use("drawings", len(drawings), "drawings")
    pen_lift = _number(data["pen_lift_mm"], "pen_lift_mm")
    if not 0 <= pen_lift <= MAX_PEN_LIFT_MM:
        raise ValueError(f"pen_lift_mm must be between 0 and {MAX_PEN_LIFT_MM:g}.")
    moves = _array(data["layout_moves"], "layout_moves")
    budget.use("page moves", len(moves), "layout_moves")
    positions = []
    scopes = set()
    for index, move in enumerate(moves):
        label = f"layout_moves[{index}]"
        record = _record(move, PageMove, label)
        page = _integer(record["page_index"], f"{label}.page_index", 0)
        key = record["page_key"]
        if not isinstance(key, str) or not _PAGE_KEY.fullmatch(key):
            raise ValueError(f"{label}.page_key must identify an automatic layout page.")
        item = _integer(record["item_index"], f"{label}.item_index", 0)
        scope = (page, key, item)
        if scope in scopes:
            raise ValueError(f"{label} duplicates a page item move.")
        scopes.add(scope)
        positions.append(PageMove(*scope, _point(record["offset_mm"], f"{label}.offset_mm")))
    return ProjectState(
        text=budget.string(data["text"], "text"),
        document=_document(data["document"], budget),
        drawings=tuple(_shape(drawing, f"drawings[{index}]", budget) for index, drawing in enumerate(drawings)),
        drawing_names=tuple(budget.string(name, "drawing_names entry") for name in names),
        settings=_settings(data["settings"]),
        source_label=budget.string(data["source_label"], "source_label"),
        page_index=_integer(data["page_index"], "page_index", 0),
        device_port=budget.string(data["device_port"], "device_port"),
        feed_mm_min=_integer(data["feed_mm_min"], "feed_mm_min", 1),
        pen_lift_mm=pen_lift,
        layout_moves=tuple(positions),
        font_ref=reference,
    )


def _file_size_error() -> ValueError:
    return ValueError(f"Project JSON exceeds the {_MAX_PROJECT_BYTES:,} byte limit.")


def save_project(path: str | Path, state: ProjectState) -> None:
    """Validate and atomically save a UTF-8 project."""
    target = Path(path)
    validated = _project(state)
    payload = {"version": _VERSION if validated.font_ref else 2, **vars(validated)}
    if not validated.font_ref:
        payload.pop("font_ref")
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"), default=vars)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, prefix=".paperplot-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            size = 0
            for chunk in encoder.iterencode(payload):
                data = chunk.encode("utf-8")
                size += len(data)
                if size > _MAX_PROJECT_BYTES:
                    raise _file_size_error()
                stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except BaseException as exc:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as cleanup_error:
                exc.add_note(f"Could not remove {temporary}: {cleanup_error}")
        raise


def _check_json_size(data: bytes) -> None:
    # Bound allocations before decoding, including objects outside the project schema.
    depth = marks = 0
    in_string = False
    for match in _JSON_MARK.finditer(data):
        mark = match[0]
        if mark == b'"':
            in_string = not in_string
        elif not in_string:
            if mark in (b"]", b"}"):
                depth -= 1
            elif mark in (b"[", b"{", b",", b":"):
                marks += 1
                depth += mark in (b"[", b"{")
                if depth > _MAX_JSON_DEPTH:
                    raise ValueError(f"Project JSON exceeds nesting depth {_MAX_JSON_DEPTH}.")
                if marks > _MAX_JSON_MARKS:
                    raise ValueError(f"Project JSON exceeds the {_MAX_JSON_MARKS:,} structure limit.")


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"Duplicate field {name[:60]!r}.")
        result[name] = value
    return result


def _reject_constant(value: str):
    raise ValueError(f"Invalid JSON number {value}.")


def load_project(path: str | Path) -> ProjectState:
    """Read a self-contained project, reporting malformed data as ValueError."""
    with Path(path).open("rb") as stream:
        data = stream.read(_MAX_PROJECT_BYTES + 1)
    if len(data) > _MAX_PROJECT_BYTES:
        raise _file_size_error()
    _check_json_size(data)
    try:
        payload = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid project JSON ({exc}).") from exc
    if not isinstance(payload, dict):
        raise ValueError("Project JSON must contain an object.")
    version = payload.pop("version", None)
    if type(version) is not int or version not in (1, 2, _VERSION):
        raise ValueError(f"Expected project version 1, 2 or {_VERSION}, got {version!r}.")
    return _project(payload)


def _validate_page(page: Page, number: int) -> None:
    label = f"Page {number}"
    if not isinstance(page, Page):
        raise ValueError(f"{label} must be a Page.")
    width = _number(page.width_mm, f"{label} width")
    height = _number(page.height_mm, f"{label} height")
    if min(width, height) <= 0:
        raise ValueError(f"{label} dimensions must be positive.")
    for stroke in _array(page.strokes, f"{label} strokes"):
        for point in _array(stroke, f"{label} stroke"):
            _point(point, f"{label} point")


def _collision(path: Path) -> FileExistsError:
    return FileExistsError(errno.EEXIST, "Batch output already exists", path)


def _publish_batch(staging: Path, paths: tuple[Path, ...]) -> None:
    published = []
    try:
        for path in paths:
            staged = staging / path.name
            try:
                # Windows rename and POSIX link both fail when the target exists.
                if os.name == "nt":
                    staged.rename(path)
                else:
                    os.link(staged, path)
            except OSError:
                if os.path.lexists(path):
                    raise _collision(path) from None
                raise
            published.append(path)
    except BaseException as exc:
        for path in reversed(published):
            try:
                path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                exc.add_note(f"Could not remove {path}: {cleanup_error}")
        raise


def export_pages(
    pages: Iterable[Page], destination: str | Path, kind: Literal["svg", "gcode"], config: GrblConfig | None = None,
) -> tuple[Path, ...]:
    """Write numbered files in a directory and fail on any name collision."""
    if kind not in ("svg", "gcode"):
        raise ValueError("Export kind must be 'svg' or 'gcode'.")
    pages = tuple(pages)
    if not pages:
        return ()

    folder = Path(destination)
    paths = tuple(folder / f"page-{number:03d}.{kind}" for number in range(1, len(pages) + 1))
    for path in paths:
        if os.path.lexists(path):
            raise _collision(path)
    for number, page in enumerate(pages, 1):
        _validate_page(page, number)

    if kind == "svg":
        from .widgets import export_svg
    else:
        from .grbl import GrblConfig, GrblError, build_gcode

        if config is None:
            config = GrblConfig()

    # Render the whole batch before exposing any of its final names.
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder, prefix=".paperplot-") as temporary:
        staging = Path(temporary)
        for number, (page, path) in enumerate(zip(pages, paths), 1):
            staged = staging / path.name
            if kind == "svg":
                export_svg(page, staged)
            else:
                try:
                    program = build_gcode(page, config)
                except GrblError as exc:
                    raise GrblError(f"Page {number}: {exc}") from exc
                staged.write_text("\n".join(program) + "\n", encoding="ascii", newline="\n")
        _publish_batch(staging, paths)
    return paths
