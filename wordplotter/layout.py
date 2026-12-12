"""Read documents and lay out pen strokes on physical pages."""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from itertools import accumulate, groupby
from math import ceil, cos, isfinite, radians, sin
from pathlib import Path
from random import Random

from .model import FontGlyph, Page, PageItem, Stroke, Strokes, VectorShape, rotate_page, with_start_corner

GlyphProvider = Callable[[str], Strokes | FontGlyph | None]


MAX_LINES_PER_PAGE = 200
_PAGE_FIT_TOLERANCE = 1e-10


@dataclass(frozen=True)
class Span:
    text: str
    size_mm: float | None = None
    formula: bool = False


@dataclass(frozen=True)
class Block:
    spans: tuple[Span, ...] = ()
    role: str = "body"
    drawing: VectorShape | None = None
    table: WordTable | None = None
    alignment: str | None = None


@dataclass(frozen=True)
class TableCell:
    row: int
    column: int
    row_span: int
    column_span: int
    blocks: tuple[Block, ...]


@dataclass(frozen=True)
class WordTable:
    grid_widths: tuple[int, ...]
    row_count: int
    cells: tuple[TableCell, ...]
    header_rows: int = 0


@dataclass(frozen=True)
class DocumentInput:
    blocks: tuple[Block, ...]
    warnings: tuple[str, ...] = ()


def _finite_number(value: float) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True)
class LayoutSettings:
    width_mm: float = 150
    height_mm: float = 183
    margin_mm: float = 9
    body_size_mm: float = 4.4
    heading_size_mm: float = 6.4
    line_gap_mm: float = 2.2
    char_spacing_mm: float = 0.25
    naturalness: float = 0.0
    seed: int = 42
    respect_docx_sizes: bool = False
    rotation: int = 0
    font_preset: str = "standard"
    margin_left_mm: float | None = None
    margin_top_mm: float | None = None
    margin_right_mm: float | None = None
    margin_bottom_mm: float | None = None
    lines_per_page: int = 0
    start_corner: str = "auto"

    @property
    def margins_mm(self) -> tuple[float, float, float, float]:
        """Resolve the left, top, right, and bottom margins in document orientation."""
        return (
            self.margin_mm if self.margin_left_mm is None else self.margin_left_mm,
            self.margin_mm if self.margin_top_mm is None else self.margin_top_mm,
            self.margin_mm if self.margin_right_mm is None else self.margin_right_mm,
            self.margin_mm if self.margin_bottom_mm is None else self.margin_bottom_mm,
        )

    @property
    def line_pitch_mm(self) -> float | None:
        """Return the distance between page grid baselines, or None in manual mode."""
        count = self.lines_per_page
        if type(count) is not int or not 0 <= count <= MAX_LINES_PER_PAGE:
            raise ValueError(f"lines_per_page must be an integer from 0 to {MAX_LINES_PER_PAGE}.")
        if count == 0:
            return None
        _, height = self._printable_size_mm()
        pitch = height / count
        if pitch <= 0:
            raise ValueError("The printable height is too small for the requested line count.")
        return pitch

    def _printable_size_mm(self) -> tuple[float, float]:
        left, top, right, bottom = self.margins_mm
        if any(not _finite_number(value) or value < 0 for value in (self.margin_mm, left, top, right, bottom)):
            raise ValueError("Margins must be nonnegative and finite.")
        if any(not _finite_number(value) or value <= 0 for value in (self.width_mm, self.height_mm)):
            raise ValueError("Paper dimensions must be positive and finite.")
        horizontal = left + right
        vertical = top + bottom
        if self.width_mm <= horizontal or self.height_mm <= vertical:
            raise ValueError("Printable dimensions must be positive.")
        return self.width_mm - horizontal, self.height_mm - vertical


@dataclass(frozen=True)
class LayoutResult:
    pages: tuple[Page, ...]
    warnings: tuple[str, ...]


_MARKUP = re.compile(
    r"(?P<heading>^[ \t]{0,3}#{1,6}(?:[ \t]+|(?=\n|\Z)))"
    r"|\$\$(?P<display>(?:\\[\s\S]|[^\\$]|\$(?!\$))+)\$\$"
    r"|(?<!\$)\$(?!\s)(?P<inline>(?:\\[^\n]|[^\\$\n])+)(?<!\s)\$(?![\d$])"
    r"|\\(?P<escape>[\\$])"
    r"|(?P<newline>\n)",
    re.MULTILINE,
)
_WORD_CHEMISTRY = re.compile(r"\{\{(chem|rxn):([^{}\r\n]+)\}\}", re.IGNORECASE)


def parse_text(text: str) -> DocumentInput:
    """Read line breaks, Markdown headings, dollar math, and form feeds."""
    blocks: list[Block] = []
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for index, section in enumerate(text.split("\f")):
        if index:
            blocks.append(Block(role="page_break"))
        blocks.extend(_text_blocks(section))
    return DocumentInput(tuple(blocks))


def _text_blocks(text: str) -> Iterator[Block]:
    spans: list[Span] = []
    plain: list[str] = []
    role = "body"
    display_on_line = False
    cursor = 0

    def flush_plain() -> None:
        value = "".join(plain)
        if value:
            spans.append(Span(value))
        plain.clear()

    def finish_line(keep_empty: bool) -> Block | None:
        if role == "heading":
            closing = r"[ \t]+#+[ \t]*$" if spans else r"(?:^|[ \t]+)#+[ \t]*$"
            value = re.sub(closing, "", "".join(plain))
            plain[:] = [value]
        flush_plain()
        has_content = any(span.formula or span.text.strip() for span in spans)
        block = Block(tuple(spans), role) if keep_empty or has_content else None
        spans.clear()
        return block

    for token in _MARKUP.finditer(text):
        plain.append(text[cursor:token.start()])
        cursor = token.end()
        if token.lastgroup == "heading":
            role = "heading"
        elif token.lastgroup == "inline":
            flush_plain()
            spans.append(Span(token["inline"].strip(), formula=True))
        elif token.lastgroup == "escape":
            plain.append(token["escape"])
        else:
            block = finish_line(keep_empty=token.lastgroup == "newline" and not display_on_line)
            if block is not None:
                yield block
            role = "body"
            display_on_line = token.lastgroup == "display"
            if display_on_line:
                yield Block((Span(token["display"].strip(), formula=True),), "display")

    if cursor < len(text) or spans or any(plain) or role == "heading":
        plain.append(text[cursor:])
        block = finish_line(keep_empty=not display_on_line)
        if block is not None:
            yield block


_MATH_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_WORD_WRAPPERS = {_W + name for name in ("sdt", "sdtContent", "customXml", "ins", "moveTo", "hyperlink", "fldSimple")}
_WORD_IGNORED = {_W + name for name in ("del", "moveFrom", "pPr", "rPr", "sdtPr", "sdtEndPr", "customXmlPr")}
_WORD_DRAWINGS = {_W + name for name in ("drawing", "pict", "object")}
_OFF = {"0", "false", "off"}
_MATH_PROPERTIES = {_MATH_NS + name for name in ("argPr", "oMathParaPr")}
_LATEX_LITERALS = str.maketrans({char: "\\" + char for char in "{}_$#%&"} | {"\\": r"\backslash "})


def _omml_latex(element) -> str:
    tag = element.tag.removeprefix(_MATH_NS)

    def argument(name: str) -> str:
        child = element.find(_MATH_NS + name)
        return _omml_latex(child) if child is not None else ""

    if tag == "r":
        return "".join((child.text or "").translate(_LATEX_LITERALS) for child in element.findall(_MATH_NS + "t"))
    if tag in {"oMath", "oMathPara", "num", "den", "deg", "e", "sub", "sup"}:
        return "".join(_omml_latex(child) for child in element if child.tag not in _MATH_PROPERTIES)
    if tag == "f":
        return r"\frac{" + argument("num") + "}{" + argument("den") + "}"
    if tag == "rad":
        hidden = element.find(f"{_MATH_NS}radPr/{_MATH_NS}degHide")
        hide_degree = hidden is not None and hidden.get(_MATH_NS + "val", "1") not in {"0", "false", "off"}
        degree = "" if hide_degree else argument("deg")
        prefix = rf"\sqrt[{degree}]" if degree else r"\sqrt"
        return prefix + "{" + argument("e") + "}"
    if tag in {"sSup", "sSub", "sSubSup"}:
        base = "{" + argument("e") + "}"
        subscript = "_{" + argument("sub") + "}" if tag != "sSup" else ""
        superscript = "^{" + argument("sup") + "}" if tag != "sSub" else ""
        return base + subscript + superscript
    raise ValueError(f"unsupported OMML element {tag}")


def read_document(path: str | Path) -> DocumentInput:
    """Read UTF-8 text/Markdown or the body content of a Word document."""
    source = Path(path)
    extension = source.suffix.lower()
    if extension in {".txt", ".md"}:
        return parse_text(source.read_text(encoding="utf-8-sig"))
    if extension != ".docx":
        raise ValueError(f"Unsupported document extension {source.suffix!r}")

    from docx import Document

    document = Document(source)
    reader = _WordReader(document)
    blocks = tuple(reader.blocks(document.element.body))
    return DocumentInput(blocks, tuple(dict.fromkeys(reader.warnings)))


def _word_children(parent) -> Iterator:
    for child in parent:
        if child.tag in _WORD_WRAPPERS:
            yield from _word_children(child)
        elif child.tag == _MC + "AlternateContent":
            choices = child.findall(_MC + "Choice")
            branch = next((choice for choice in choices if next(choice.iter(_W + "drawing"), None) is not None), None)
            if branch is None:
                branch = child.find(_MC + "Fallback")
            if branch is None and choices:
                branch = choices[0]
            if branch is not None:
                yield from _word_children(branch)
        elif child.tag not in _WORD_IGNORED:
            yield child


def _word_integer(element, path: str, default: int) -> int:
    node = element.find("/".join(_W + part for part in path.split("/")))
    try:
        return int(node.get(_W + "val")) if node is not None else default
    except (TypeError, ValueError):
        return default


def _word_property(paragraph, name: str):
    value = getattr(paragraph.paragraph_format, name)
    style = paragraph.style
    while value is None and style is not None:
        value = getattr(style.paragraph_format, name)
        style = style.base_style
    return value


def _continuation_blocks(blocks: tuple[Block, ...]) -> tuple[Block, ...]:
    return blocks if any(block.spans or block.drawing for block in blocks) else ()


class _WordReader:
    def __init__(self, document):
        self.document = document
        self.warnings: list[str] = []
        self.paragraph_number = 0

    def blocks(self, parent, in_cell: bool = False) -> Iterator[Block]:
        for element in _word_children(parent):
            if element.tag == _W + "p":
                yield from self.paragraph(element, in_cell)
            elif element.tag == _W + "tbl":
                if in_cell:
                    self.warnings.append("A nested Word table was flattened within its parent cell.")
                    for row in _word_children(element):
                        if row.tag == _W + "tr":
                            for cell in _word_children(row):
                                if cell.tag == _W + "tc":
                                    yield from self.blocks(cell, in_cell=True)
                else:
                    table = self.table(element)
                    if table is not None:
                        yield Block(role="table", table=table)
            elif element.tag == _W + "altChunk":
                self.warnings.append("A Word embedded document could not be imported.")
            else:
                plain = self.fallback_text(element)
                if plain:
                    yield Block((Span(plain),))

    def fallback_text(self, element) -> str:
        plain = "".join(node.text or "" for node in element.iter(_W + "t"))
        if plain:
            name = element.tag.rsplit("}", 1)[-1]
            self.warnings.append(f"Word {name} formatting is unsupported. Its plain text was retained.")
        return plain

    def chemistry(self, spans: list[Span], number: int, alignment: str | None) -> Block | None:
        text = "".join(span.text for span in spans).strip()
        if "{{chem:" not in text.lower() and "{{rxn:" not in text.lower():
            return None
        marker = _WORD_CHEMISTRY.fullmatch(text)
        if marker is None or any(span.formula for span in spans):
            self.warnings.append(f"Word 第 {number} 段的化学标记应独占一个段落。")
            return None

        from .molecule import DEFAULT_REACTION_SIZE_MM, DEFAULT_SIZE_MM, molecule_shape, reaction_shape

        kind = marker.group(1).lower()
        source, *options = (part.strip() for part in marker.group(2).split("|"))
        try:
            if kind == "chem" and len(options) <= 1:
                size = float(options[0]) if options and options[0] else DEFAULT_SIZE_MM
                shape = molecule_shape(source, size)
            elif kind == "rxn" and len(options) <= 3:
                size, conditions, arrow = (options + [""] * 3)[:3]
                if arrow not in ("", "eq"):
                    raise ValueError("可逆箭头用 eq 标记。")
                shape = reaction_shape(source, float(size) if size else DEFAULT_REACTION_SIZE_MM,
                                       conditions=conditions, reversible=arrow == "eq")
            else:
                raise ValueError("字段过多，请检查宽度、条件和箭头。")
        except (ValueError, RuntimeError) as error:
            self.warnings.append(f"Word 第 {number} 段的化学图未转换。{error}")
            return None
        return Block(role="chemical", drawing=shape, alignment=alignment)

    def paragraph(self, element, in_cell: bool) -> Iterator[Block]:
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.text.paragraph import Paragraph
        from docx.text.run import Run

        self.paragraph_number += 1
        number = self.paragraph_number
        paragraph = Paragraph(element, self.document)
        style_name = paragraph.style.name.casefold()
        role = "heading" if style_name == "title" or style_name.startswith("heading ") else "body"
        alignment = {
            WD_ALIGN_PARAGRAPH.LEFT: "left",
            WD_ALIGN_PARAGRAPH.CENTER: "center",
            WD_ALIGN_PARAGRAPH.RIGHT: "right",
            WD_ALIGN_PARAGRAPH.JUSTIFY: "justify",
        }.get(_word_property(paragraph, "alignment"))
        blocks: list[Block] = []
        spans: list[Span] = []

        def flush() -> None:
            if spans:
                blocks.append(self.chemistry(spans, number, alignment) or Block(tuple(spans), role, alignment=alignment))
                spans.clear()

        def page_break() -> None:
            if in_cell:
                self.warnings.append("A Word page break inside a table cell was treated as a line break.")
                spans.append(Span("\n"))
            else:
                flush()
                blocks.append(Block(role="page_break"))

        if _word_property(paragraph, "page_break_before"):
            page_break()

        for child in _word_children(element):
            if child.tag == _W + "r":
                size = _word_run_size(Run(child, paragraph), paragraph.style)
                size_mm = size.mm if size is not None else None
                run_text: list[str] = []
                for item in _word_children(child):
                    tag = item.tag
                    if tag == _W + "t":
                        run_text.append(item.text or "")
                    elif tag in {_W + "tab", _W + "ptab"}:
                        run_text.append("\t")
                    elif tag in {_W + "br", _W + "cr"} and item.get(_W + "type", "textWrapping") == "textWrapping":
                        run_text.append("\n")
                    elif tag == _W + "noBreakHyphen":
                        run_text.append("-")
                    elif tag == _W + "sym":
                        try:
                            run_text.append(chr(int(item.get(_W + "char", ""), 16)))
                        except ValueError:
                            self.warnings.append(f"Word paragraph {number} contains an unreadable symbol.")
                    elif tag in _WORD_DRAWINGS or tag == _W + "br":
                        plain = "".join(run_text)
                        if plain:
                            spans.append(Span(plain, size_mm))
                        run_text.clear()
                        if tag == _W + "br":
                            if item.get(_W + "type") == "page":
                                page_break()
                            else:
                                self.warnings.append("A Word column break was treated as a line break.")
                                spans.append(Span("\n", size_mm))
                        else:
                            flush()
                            blocks.extend(self.drawing(item, number))
                    else:
                        run_text.append(self.fallback_text(item))
                plain = "".join(run_text)
                if plain:
                    spans.append(Span(plain, size_mm))
            elif child.tag == _MATH_NS + "oMathPara":
                flush()
                for formula in child.findall(_MATH_NS + "oMath"):
                    span = _word_formula(formula, number, self.warnings)
                    if span is not None:
                        blocks.append(Block((span,), "display"))
            elif child.tag == _MATH_NS + "oMath":
                span = _word_formula(child, number, self.warnings)
                if span is not None:
                    spans.append(span)
            elif child.tag in _WORD_DRAWINGS:
                flush()
                blocks.extend(self.drawing(child, number))
            else:
                plain = self.fallback_text(child)
                if plain:
                    spans.append(Span(plain))

        flush()
        yield from blocks or (Block(role=role, alignment=alignment),)

    def drawing(self, element, number: int) -> Iterator[Block]:
        if element.tag == _W + "object":
            self.warnings.append(f"Word paragraph {number} contains an unsupported embedded object.")
        else:
            from .word_vectors import extract_word_drawing

            shape, warnings = extract_word_drawing(element, self.document.part)
            self.warnings.extend(warnings)
            if shape is not None:
                yield Block(drawing=shape)
            elif not warnings:
                self.warnings.append(f"Word paragraph {number} contains an unsupported drawing.")
        plain = self.fallback_text(element)
        if plain:
            yield Block((Span(plain),))

    def table(self, element) -> WordTable | None:
        grid = []
        for col in element.findall(f"{_W}tblGrid/{_W}gridCol"):
            try:
                grid.append(col.w.twips if col.w is not None else 0)
            except (AttributeError, OverflowError, ValueError):
                grid.append(0)
        borders = (border for name in ("tblBorders", "tcBorders")
                   for group in element.iter(_W + name) for border in group)
        if any(border.get(_W + "val") not in (None, "single") for border in borders):
            self.warnings.append("Custom Word table borders were rendered as a single-line grid.")
        cells: list[TableCell] = []
        active: dict[tuple[int, int], int] = {}
        row_count = header_rows = 0
        column_count = len(grid)
        for row in _word_children(element):
            if row.tag != _W + "tr":
                continue
            header = row.find(f"{_W}trPr/{_W}tblHeader")
            if header is not None and header.get(_W + "val") not in _OFF:
                if header_rows == row_count:
                    header_rows += 1
                else:
                    self.warnings.append("Only consecutive Word header rows at the start of a table can repeat.")
            column = max(0, _word_integer(row, "trPr/gridBefore", 0))
            row_cells: list[tuple[TableCell, str | None]] = []
            horizontal = False
            for cell in _word_children(row):
                if cell.tag != _W + "tc":
                    continue
                span = max(1, _word_integer(cell, "tcPr/gridSpan", 1))
                blocks = tuple(self.blocks(cell, in_cell=True))
                merge_h = cell.find(f"{_W}tcPr/{_W}hMerge")
                merge_v = cell.find(f"{_W}tcPr/{_W}vMerge")
                v_mode = merge_v.get(_W + "val", "continue") if merge_v is not None else None
                if merge_h is not None and merge_h.get(_W + "val", "continue") != "restart" and horizontal:
                    previous, v_mode = row_cells[-1]
                    row_cells[-1] = (replace(previous, column_span=previous.column_span + span,
                                             blocks=previous.blocks + _continuation_blocks(blocks)), v_mode)
                else:
                    row_cells.append((TableCell(row_count, column, 1, span, blocks), v_mode))
                    horizontal = merge_h is not None and merge_h.get(_W + "val") == "restart"
                column += span
            column_count = max(column_count, column + max(0, _word_integer(row, "trPr/gridAfter", 0)))
            next_active: dict[tuple[int, int], int] = {}
            for cell, v_mode in row_cells:
                key = cell.column, cell.column_span
                if v_mode == "continue" and key in active:
                    index = active[key]
                    previous = cells[index]
                    cells[index] = replace(previous, row_span=previous.row_span + 1,
                                           blocks=previous.blocks + _continuation_blocks(cell.blocks))
                    next_active[key] = index
                else:
                    if v_mode == "continue":
                        self.warnings.append("An unmatched Word vertical merge was imported as a separate cell.")
                    if v_mode is not None:
                        next_active[key] = len(cells)
                    cells.append(cell)
            active = next_active
            row_count += 1
        if not row_count or not column_count:
            self.warnings.append("An empty Word table was omitted.")
            return None
        if len(grid) != column_count or any(width <= 0 for width in grid):
            self.warnings.append("Missing Word grid widths were estimated for table layout.")
            known = [width for width in grid if width > 0]
            default = sum(known) // len(known) if known else 1
            grid = [width if width > 0 else default for width in grid]
            grid.extend([default] * (column_count - len(grid)))
        return WordTable(tuple(grid), row_count, tuple(cells), header_rows)


def _word_run_size(run, paragraph_style):
    if run.font.size is not None:
        return run.font.size
    for style in (run.style, paragraph_style):
        while style is not None:
            if style.font.size is not None:
                return style.font.size
            style = style.base_style
    return None


def _word_formula(element, number: int, warnings: list[str]) -> Span | None:
    try:
        latex = _omml_latex(element)
        if not latex.strip():
            raise ValueError("empty equation")
    except ValueError as exc:
        text = "".join(node.text or "" for node in element.iter(_MATH_NS + "t"))
        status = "was imported as plain text" if text else "was omitted"
        warnings.append(f"Word paragraph {number} has an equation that {status} ({exc}).")
        return Span(text) if text else None
    return Span(latex, formula=True)


def document_summary_text(document: DocumentInput) -> str:
    """Render imported blocks as editable text, including a tab-separated table preview."""
    def block_text(block: Block) -> str:
        if block.drawing is not None:
            return "[化学结构图]" if block.role == "chemical" else "[Vector drawing]"
        if block.role == "page_break":
            return "\f"
        text = "".join(f"${span.text}$" if span.formula else span.text for span in block.spans)
        if block.role == "display" and len(block.spans) == 1 and block.spans[0].formula:
            return f"$${block.spans[0].text}$$"
        return text

    parts: list[str] = []
    for block in document.blocks:
        if block.table is None:
            parts.append(block_text(block))
            continue
        table = block.table
        rows: dict[int, dict[int, str]] = defaultdict(dict)
        for cell in table.cells:
            text = " ".join(block_text(item) for item in cell.blocks)
            rows[cell.row][cell.column] = text.replace("\t", " ").replace("\n", " ")
        for index in range(table.row_count):
            row = rows.get(index, {})
            parts.append("\t".join(row.get(column, "") for column in range(len(table.grid_widths))))
    return "\n".join(parts)


_PLACEHOLDER: Strokes = (
    ((0.14, 0.14), (0.86, 0.14), (0.86, 0.86), (0.14, 0.86), (0.14, 0.14)),
    ((0.14, 0.14), (0.86, 0.86)),
    ((0.86, 0.14), (0.14, 0.86)),
)


def _bounds(strokes: Strokes) -> tuple[float, float, float, float]:
    points = [point for stroke in strokes for point in stroke]
    if not points:
        return 0, 0, 0, 0
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def _transform(strokes: Strokes, scale: float, dx: float, dy: float) -> Strokes:
    return tuple(tuple((x * scale + dx, y * scale + dy) for x, y in stroke) for stroke in strokes)


def _fit_shape(shape: VectorShape, width: float, height: float) -> VectorShape:
    left, top, right, bottom = _bounds(shape.strokes)
    left, top = min(0, left), min(0, top)
    actual_width = max(shape.width_mm, right) - left
    actual_height = max(shape.height_mm, bottom) - top
    scale = min(1, width / (actual_width or width), height / (actual_height or height))
    if scale == 1 and left == top == 0 and (actual_width, actual_height) == (shape.width_mm, shape.height_mm):
        return shape
    strokes = _transform(shape.strokes, scale, -left * scale, -top * scale)
    return VectorShape(actual_width * scale, actual_height * scale, strokes)


def _vary_glyph(shape: VectorShape, strength: float, rng: Random) -> VectorShape:
    angle = radians(rng.uniform(-5, 5) * strength)
    scale = 1 + rng.uniform(-0.09, 0.03) * strength
    cosine, sine = cos(angle) * scale, sin(angle) * scale
    cx, cy = shape.width_mm / 2, shape.height_mm / 2
    dx = rng.uniform(-0.045, 0.045) * strength * shape.width_mm
    dy = rng.uniform(-0.045, 0.045) * strength * shape.height_mm
    rotated = tuple(
        tuple(((x - cx) * cosine - (y - cy) * sine, (x - cx) * sine + (y - cy) * cosine)
              for x, y in stroke)
        for stroke in shape.strokes
    )
    left, top, right, bottom = _bounds(rotated)
    fit = min(1, shape.width_mm / (right - left or shape.width_mm),
              shape.height_mm / (bottom - top or shape.height_mm))
    # Limit translation to the ink box so every stroke keeps the same transform.
    x = max(-left * fit, min(cx + dx, shape.width_mm - right * fit))
    y = max(-top * fit, min(cy + dy, shape.height_mm - bottom * fit))
    return VectorShape(shape.width_mm, shape.height_mm, _transform(rotated, fit, x, y))


def _wide(char: str) -> bool:
    return unicodedata.east_asian_width(char) in {"F", "W"}


def _glyph_shape(char: str, size: float, glyph_provider: GlyphProvider, warnings: list[str]) -> VectorShape:
    letter = glyph_provider(char)
    strokes = letter.strokes if isinstance(letter, FontGlyph) else letter
    if not strokes or not any(strokes):
        warnings.append(f"Missing glyph for {char!r} (U+{ord(char):04X}).")
        if isinstance(letter, FontGlyph):
            return VectorShape(letter.advance_em * size, size, ())
        strokes = _PLACEHOLDER
    left, top, right, bottom = _bounds(strokes)
    width = max(right, letter.advance_em) if isinstance(letter, FontGlyph) else (1 if _wide(char) else right)
    advance = size * max(.35, min(1, width))
    shape = VectorShape(advance, size, _transform(strokes, size, 0, 0))
    if left >= 0 and top >= 0 and right <= 1 and bottom <= 1:
        return shape
    return _fit_shape(shape, advance, size)


def _formula_shape(latex: str, size: float, warnings: list[str]) -> VectorShape:
    try:
        from .vectors import formula_paths

        shape = formula_paths(latex, size)
        if not any(shape.strokes):
            raise ValueError("formula produced no strokes")
        return shape
    except (ImportError, ValueError, NotImplementedError) as exc:
        warnings.append(f"Could not render formula {latex!r} ({exc}).")
        return VectorShape(size, size, _transform(_PLACEHOLDER, size, 0, 0))


_NO_LINE_START = frozenset("。，、！？；：）】》〉〕］｝」』”’…％")
_NO_LINE_END = frozenset("（【《〈〔［｛「『“‘")


def _shaped_tokens(block: Block, base_size: float, settings: LayoutSettings,
                   glyph_provider: GlyphProvider, warnings: list[str],
                   rng: Random, width: float, height: float) -> Iterator[tuple[tuple[VectorShape, ...] | None, str, str]]:
    strength = min(settings.naturalness, 1)
    word: list[tuple[str, VectorShape]] = []

    def word_token() -> tuple[tuple[VectorShape, ...], str, str]:
        return tuple(shape for _, shape in word), word[0][0], word[-1][0]

    for span in block.spans:
        size = span.size_mm if settings.respect_docx_sizes and span.size_mm is not None else base_size
        if not isfinite(size) or size <= 0:
            warnings.append(f"Invalid text size {size!r}; used the default size.")
            size = base_size
        if span.formula:
            if word:
                yield word_token()
                word.clear()
            yield (_fit_shape(_formula_shape(span.text, size, warnings), width, height),), "", ""
            continue
        for part in re.findall(r"\n|[^\S\n]+|\S+", span.text):
            if part.isspace() and word:
                yield word_token()
                word.clear()
            if part == "\n":
                yield None, "", ""
            elif part.isspace():
                advance = sum(4 if char == "\t" else 1 / 0.35 if _wide(char) else 1 for char in part)
                yield (VectorShape(advance * size * 0.35, 0, ()),), "", ""
            else:
                for wide, chars in groupby(part, _wide):
                    if wide and word:
                        yield word_token()
                        word.clear()
                    for char in chars:
                        shape = _glyph_shape(char, size, glyph_provider, warnings)
                        if strength:
                            shape = _vary_glyph(shape, strength, rng)
                        if shape.width_mm > width or shape.height_mm > height:
                            shape = _fit_shape(shape, width, height)
                        if wide:
                            yield (shape,), char, char
                        else:
                            word.append((char, shape))
    if word:
        yield word_token()


def _tokens(block: Block, base_size: float, settings: LayoutSettings,
            glyph_provider: GlyphProvider, warnings: list[str],
            rng: Random, width: float, height: float) -> Iterator[tuple[VectorShape, ...] | None]:
    pending: list[VectorShape] = []
    trailing = ""
    for shapes, first, last in _shaped_tokens(block, base_size, settings, glyph_provider, warnings, rng, width, height):
        if shapes is None or not shapes[0].strokes:
            if pending:
                yield tuple(pending)
                pending.clear()
            yield shapes
            trailing = ""
            continue
        if pending and first not in _NO_LINE_START and trailing not in _NO_LINE_END:
            yield tuple(pending)
            pending.clear()
        pending.extend(shapes)
        trailing = last
    if pending:
        yield tuple(pending)


def _lines(tokens: Iterator[tuple[VectorShape, ...] | None], width: float,
           spacing: float) -> Iterator[tuple[float, list[tuple[float, VectorShape]], bool]]:
    line: list[tuple[float, VectorShape]] = []
    used = pending_space = 0.0
    for token in tokens:
        if token is None:
            yield used, line, False
            line = []
            used = pending_space = 0.0
            continue
        if not token[0].strokes:
            pending_space += token[0].width_mm
            continue

        token_width = sum(shape.width_mm for shape in token) + spacing * (len(token) - 1)
        if (line and (pending_space or token_width <= width)
                and used + pending_space + spacing + token_width > width):
            yield used, line, True
            line = []
            used = pending_space = 0.0
        if used + pending_space + (spacing if line else 0) + min(token_width, width) <= width:
            used += pending_space
        pending_space = 0.0

        for shape in token:
            x = used + spacing if line else used
            if line and x + shape.width_mm > width:
                yield used, line, True
                line = []
                x = 0.0
            line.append((x, shape))
            used = x + shape.width_mm
    yield used, line, False


def _justify(line: list[tuple[float, VectorShape]], extra: float, spacing: float) -> list[tuple[float, VectorShape]]:
    gaps = {index for index in range(1, len(line))
            if line[index][0] - (line[index - 1][0] + line[index - 1][1].width_mm) > spacing + 1e-8}
    if not gaps:
        return line
    expanded = []
    spaces = 0
    for index, (x, shape) in enumerate(line):
        spaces += index in gaps
        expanded.append((x + extra * spaces / len(gaps), shape))
    return expanded


def _block_lines(block: Block, settings: LayoutSettings, glyph_provider: GlyphProvider,
                 warnings: list[str], rng: Random, width: float, height: float):
    if block.drawing is not None:
        shape = _fit_shape(block.drawing, width, height)
        offset = width - shape.width_mm
        if block.alignment == "left":
            offset = 0
        elif block.alignment != "right":
            offset /= 2
        yield [(0, shape)], shape.height_mm, offset
        return
    size = settings.heading_size_mm if block.role == "heading" else settings.body_size_mm
    tokens = _tokens(block, size, settings, glyph_provider, warnings, rng, width, height)
    for line_width, line, wrapped in _lines(tokens, width, settings.char_spacing_mm):
        line_height = max((shape.height_mm for _, shape in line), default=min(size, height))
        offset = 0.0
        if block.alignment == "right":
            offset = width - line_width
        elif block.alignment == "center" or block.role == "display":
            offset = (width - line_width) / 2
        elif block.alignment == "justify" and wrapped:
            line = _justify(line, width - line_width, settings.char_spacing_mm)
        yield line, line_height, offset


def _cell_ink(cell: TableCell, settings: LayoutSettings, glyph_provider: GlyphProvider,
              warnings: list[str], rng: Random, width: float, height: float) -> VectorShape:
    strokes: list[Stroke] = []
    bottom = 0.0
    gap = 0.0
    for block in cell.blocks:
        for line, line_height, offset in _block_lines(block, settings, glyph_provider, warnings, rng, width, height):
            bottom += gap + line_height
            for x, shape in line:
                strokes.extend(_transform(shape.strokes, 1, x + offset, bottom - shape.height_mm))
            gap = settings.line_gap_mm
    return VectorShape(width, bottom, tuple(strokes))


def _table_borders(edges: dict[tuple[bool, float], list[tuple[float, float]]]) -> Iterator[Stroke]:
    for (vertical, fixed), intervals in edges.items():
        start = end = None
        for low, high in sorted(intervals):
            if end is not None and low <= end:
                end = max(end, high)
                continue
            if end is not None and start < end:
                yield ((fixed, start), (fixed, end)) if vertical else ((start, fixed), (end, fixed))
            start, end = low, high
        if end is not None and start < end:
            yield ((fixed, start), (fixed, end)) if vertical else ((start, fixed), (end, fixed))


def _table_fragments(table: WordTable, settings: LayoutSettings, glyph_provider: GlyphProvider,
                     warnings: list[str], rng: Random, width: float, height: float,
                     first_height: float) -> Iterator[VectorShape | None]:
    """Yield table fragments separated by page breaks."""
    pad_y = min(1.0, height * 0.1)
    ideal_width = sum(table.grid_widths)
    columns = [width * (value / ideal_width) for value in accumulate(table.grid_widths, initial=0)]
    row_heights = [min(height, settings.body_size_mm + 2 * pad_y)] * table.row_count
    row_cells: list[list[tuple[TableCell, VectorShape]]] = [[] for _ in row_heights]
    merged_heights: list[tuple[TableCell, float]] = []
    merge_edges = [0] * (table.row_count + 1)
    for cell in sorted(table.cells, key=lambda cell: (cell.row, cell.column)):
        cell_width = columns[cell.column + cell.column_span] - columns[cell.column]
        pad_x = min(1.0, cell_width * 0.15)
        ink = _cell_ink(cell, settings, glyph_provider, warnings, rng, cell_width - 2 * pad_x, height)
        row_cells[cell.row].append((cell, ink))
        needed = min(height, ink.height_mm + 2 * pad_y)
        if cell.row_span == 1:
            row_heights[cell.row] = max(needed, row_heights[cell.row])
        else:
            merged_heights.append((cell, needed))

    for cell, needed in sorted(merged_heights, key=lambda item: item[0].row_span):
        end = cell.row + cell.row_span
        deficit = needed - sum(row_heights[cell.row:end])
        if deficit > 0:
            increase = deficit / cell.row_span
            for index in range(cell.row, end):
                row_heights[index] += increase
        merge_edges[cell.row + 1] += 1
        merge_edges[end] -= 1

    totals = list(accumulate(row_heights, initial=0.0))
    breakable = [index for index, active in enumerate(accumulate(merge_edges)) if not active]
    headers = table.header_rows
    repeatable = 0 < headers < table.row_count and headers in breakable
    if 0 < headers < table.row_count and not repeatable:
        warnings.append("Word header rows that share a merged cell with the body could not repeat.")
    header_cells = [item for row in row_cells[:headers] for item in row] if repeatable else []

    start = 0
    available = first_height
    carried: list[tuple[TableCell, VectorShape]] = []
    epsilon = height * _PAGE_FIT_TOLERANCE
    while start < table.row_count:
        repeat = repeatable and start >= headers and totals[headers] + row_heights[start] <= available + epsilon
        head_height = totals[headers] if repeat else 0.0
        limit = totals[start] + available + epsilon
        end = bisect_right(totals, limit - head_height, lo=start) - 1
        if end > start:
            safe_end = breakable[bisect_right(breakable, end) - 1]
            if repeat and safe_end <= start:
                without_header = bisect_right(totals, limit, lo=start) - 1
                safe_without_header = breakable[bisect_right(breakable, without_header) - 1]
                if safe_without_header > start:
                    repeat = False
                    head_height = 0.0
                    safe_end = safe_without_header
            if safe_end > start:
                end = safe_end
            elif available < height - epsilon:
                end = start
            if (start == 0 and 0 < headers < table.row_count and end <= headers
                    and available < height - epsilon and totals[headers + 1] <= height + epsilon):
                end = start

        if end > start:
            if repeatable and start >= headers and not repeat:
                warnings.append("Word header rows could not repeat on a page with a tall table row or merge.")
            edges: dict[tuple[bool, float], list[tuple[float, float]]] = defaultdict(list)
            strokes: list[Stroke] = []

            def draw_rows(contents, first: int, last: int, offset: float) -> None:
                for cell, ink in contents:
                    left, right = columns[cell.column], columns[cell.column + cell.column_span]
                    top = offset + (totals[max(cell.row, first)] - totals[first])
                    bottom = offset + (totals[min(cell.row + cell.row_span, last)] - totals[first])
                    edges[False, top].append((left, right))
                    edges[False, bottom].append((left, right))
                    edges[True, left].append((top, bottom))
                    edges[True, right].append((top, bottom))
                    if cell.row >= first and ink.strokes:
                        pad_x = min(1.0, (right - left) * 0.15)
                        space = bottom - top - 2 * pad_y
                        if ink.height_mm > space + epsilon:
                            warnings.append("Word table cell content was scaled to fit its page fragment.")
                            ink = _fit_shape(ink, ink.width_mm, space)
                        strokes.extend(_transform(ink.strokes, 1, left + pad_x, top + pad_y))

            if repeat:
                draw_rows(header_cells, 0, headers, 0)
            visible = carried + [item for row in row_cells[start:end] for item in row]
            draw_rows(visible, start, end, head_height)
            carried = [item for item in visible if item[0].row + item[0].row_span > end]
            if carried:
                warnings.append("A tall Word table merge was continued on the next page.")
            strokes.extend(_table_borders(edges))
            yield VectorShape(width, head_height + (totals[end] - totals[start]), tuple(strokes))
            start = end
        if start < table.row_count:
            yield None
        available = height


def layout_document(document: DocumentInput, settings: LayoutSettings,
                    glyph_provider: GlyphProvider) -> LayoutResult:
    """Build the same bounded, y-down stroke pages for preview and plotting."""
    width, height = settings._printable_size_mm()
    pitch = settings.line_pitch_mm
    if any(not _finite_number(value) or value <= 0 for value in (settings.body_size_mm, settings.heading_size_mm)):
        raise ValueError("Text sizes must be positive and finite.")
    if any(not _finite_number(value) or value < 0 for value in
           (settings.line_gap_mm, settings.char_spacing_mm, settings.naturalness)):
        raise ValueError("Spacing and naturalness must be nonnegative and finite.")

    rng = Random(settings.seed)
    warnings = list(document.warnings)
    pages: list[Page] = []
    strokes: list[Stroke] = []
    items: list[PageItem] = []
    used_height = 0.0
    used_rows = 0
    has_line = False
    left_margin, top_margin, right_margin, bottom_margin = settings.margins_mm
    right = settings.width_mm - right_margin
    bottom = settings.height_mm - bottom_margin
    epsilon = height * _PAGE_FIT_TOLERANCE

    def page_break() -> None:
        nonlocal strokes, items, used_height, used_rows, has_line
        if strokes:
            pages.append(Page(settings.width_mm, settings.height_mm, tuple(strokes), items=tuple(items)))
        strokes = []
        items = []
        used_height = 0.0
        used_rows = 0
        has_line = False

    def place(line: list[tuple[float, VectorShape]], line_height: float, offset: float, *, kind: str) -> None:
        nonlocal used_height, used_rows, has_line
        if pitch is None:
            y = used_height + settings.line_gap_mm if has_line else 0.0
            if has_line and y + line_height > height + epsilon:
                page_break()
                y = 0.0
            used_height = y + line_height
            has_line = True
        else:
            # Use the same page-relative tolerance as table fragmentation.
            rows = max(1, ceil((line_height / height - _PAGE_FIT_TOLERANCE) * settings.lines_per_page))
            if used_rows + rows > settings.lines_per_page:
                page_break()
            y = used_rows * pitch
            used_rows += rows
            if kind == "text":
                # Align the line box so glyphs retain their internal whitespace.
                y = used_rows * pitch - line_height
        start = len(strokes)
        for x, shape in line:
            left = left_margin + offset + x
            top = top_margin + y + (line_height - shape.height_mm)
            # Parts have already been fitted. Remove floating-point drift at paper edges.
            strokes.extend(
                tuple((min(right, max(left_margin, left + px)), min(bottom, max(top_margin, top + py)))
                      for px, py in stroke)
                for stroke in shape.strokes
            )
        if any(strokes[index] for index in range(start, len(strokes))):
            items.append(PageItem(start, len(strokes), kind))

    for block in document.blocks:
        if block.role == "page_break":
            page_break()
        elif block.table is not None:
            if pitch is None:
                available = height - used_height - settings.line_gap_mm if has_line else height
            else:
                available = (settings.lines_per_page - used_rows) * pitch if used_rows else height
            for fragment in _table_fragments(block.table, settings, glyph_provider, warnings, rng, width, height, available):
                if fragment is None:
                    page_break()
                else:
                    place([(0, fragment)], fragment.height_mm, 0.0, kind="table")
        else:
            kind = "drawing" if block.drawing is not None else "text"
            for line, line_height, offset in _block_lines(block, settings, glyph_provider, warnings, rng, width, height):
                place(line, line_height, offset, kind=kind)

    page_break()
    if not pages:
        pages.append(Page(settings.width_mm, settings.height_mm, ()))
    placed = tuple(with_start_corner(rotate_page(page, settings.rotation), settings.start_corner) for page in pages)
    return LayoutResult(placed, tuple(dict.fromkeys(warnings)))
