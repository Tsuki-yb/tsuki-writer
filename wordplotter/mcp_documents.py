"""Headless adapters for the same document, ink and page models as Workbench."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
import re
from typing import Annotated, Literal
from zipfile import ZipFile

from pydantic import ConfigDict, Field, with_config
from typing_extensions import TypedDict

from .font import FONT_PRESETS, glyph
from .layout import (MAX_LINES_PER_PAGE, Block, DocumentInput, LayoutSettings, document_summary_text,
                     layout_document, parse_text, read_document)
from .mcp_workspace import RequestError, Workspace
from .model import move_page_items
from .project import ProjectState, _settings, load_project, page_layout_key
from .stroke_fonts import FontLibrary, StrokeFont, import_font

FONT_TYPES = {".twfont", ".psf", ".gfont", ".jsonl", ".txt"}
DOC_TYPES = {".paperplot", ".docx", ".txt", ".md"}
PRESETS = dict(FONT_PRESETS)
MIB = 1024 * 1024
PositiveMM = Annotated[float, Field(gt=0)]
NonnegativeMM = Annotated[float, Field(ge=0)]


@with_config(ConfigDict(strict=True, extra="forbid", allow_inf_nan=False))
class LayoutOverrides(TypedDict, total=False):
    """局部更新工程排版。四边独立边距可传 null 恢复沿用统一边距。"""

    width_mm: PositiveMM
    height_mm: PositiveMM
    margin_mm: NonnegativeMM
    margin_left_mm: NonnegativeMM | None
    margin_top_mm: NonnegativeMM | None
    margin_right_mm: NonnegativeMM | None
    margin_bottom_mm: NonnegativeMM | None
    body_size_mm: PositiveMM
    heading_size_mm: PositiveMM
    line_gap_mm: NonnegativeMM
    char_spacing_mm: NonnegativeMM
    lines_per_page: Annotated[int, Field(ge=0, le=MAX_LINES_PER_PAGE, description="0 为手动行距。")]
    naturalness: Annotated[float, Field(ge=0, le=1)]
    seed: Annotated[int, Field(ge=-(2**31), le=2**31 - 1)]
    respect_docx_sizes: bool
    rotation: Literal[0, 90, 180, 270]
    start_corner: Literal["auto", "top_left", "top_right", "bottom_right", "bottom_left"]


def apply_layout(state, overrides):
    if not overrides:
        return state
    try:
        settings = _settings(vars(state.settings) | overrides)
    except ValueError as exc:
        raise RequestError(str(exc)) from None
    return replace(state, settings=settings)


def read_state(work: Workspace, text: str | None, source_path: str | None) -> ProjectState:
    if (text is None) == (source_path is None):
        raise RequestError("请在 text 和 source_path 中指定一项。")
    label = "文本"
    document = None
    if source_path is not None:
        path = work.file(source_path, DOC_TYPES)
        label = path.name
        suffix = path.suffix.lower()
        limit = {".paperplot": 16 * MIB, ".docx": 64 * MIB}.get(suffix, MIB // 2)
        with work.input(path, limit) as local:
            if suffix == ".paperplot":
                return load_project(local)
            if suffix == ".docx":
                with ZipFile(local) as archive:
                    entries = archive.infolist()
                    if len(entries) > 8192 or sum(i.file_size for i in entries) > 128 * MIB:
                        raise RequestError("Word 包解压后超过大小或部件数限制。")
                document = read_document(local)
                text = document_summary_text(document)
            else:
                text = local.read_text(encoding="utf-8-sig")
    if len(text.encode("utf-8")) > MIB // 2:
        raise RequestError("正文超过 512 KiB。")
    return ProjectState(text, document, (), (), LayoutSettings(), source_label=label)


@dataclass(frozen=True)
class SelectedFont:
    preset: str = "standard"
    custom: StrokeFont | None = None
    source: str | None = None

    def describe(self):
        if self.custom is None:
            return {"preset": self.preset, "name": PRESETS[self.preset]}
        font = self.custom
        identity = {"key": font.ref.key, "name": font.name, "source": self.source,
                    "version": font.style_revision, "personal": font.personal}
        if font.style_revision == 6:
            return {**identity, "on_demand": True, "reference_count": len(font.sample_glyphs),
                    "preview_count": len(font.glyphs)}
        return {**identity, "glyph_count": len(font.glyphs),
                "original_count": len(font.sample_glyphs), "composed_count": len(font.donor_chars),
                "donor_count": len({c for donors in font.donor_chars.values() for c in donors})}

    def source_of(self, char):
        if self.custom:
            return self.custom.resolve(char)[1]
        return "builtin" if glyph(char, self.preset) else "missing"


class Fonts:
    def __init__(self, work, library):
        self.work = work
        self.library = library

    @staticmethod
    def _read(root: Workspace, path: Path, label: str):
        with root.input(path, 48 * MIB) as local:
            return SelectedFont(custom=import_font(local), source=label)

    def from_file(self, raw):
        path = self.work.file(raw, FONT_TYPES)
        return self._read(self.work, path, path.as_posix())

    def _workspace_entries(self, folder: Path, *, only_twfont=False):
        try:
            with self.work.directory(folder) as directory:
                suffixes = {".twfont"} if only_twfont else FONT_TYPES
                return sorted(folder / p.name for p in directory.iterdir() if p.suffix.lower() in suffixes)
        except FileNotFoundError:
            return []

    def _library_entries(self):
        if self.library:
            with self.library.directory(Path()) as folder:
                return FontLibrary(folder).entries()
        return ()

    def _installed_font(self, ref):
        path = self.library.file(f"{ref.key}--{ref.name}.twfont", {".twfont"})
        font = self._read(self.library, path, path.name)
        if font.custom.ref.key != ref.key:
            raise ValueError("字库内容与文件指纹不一致。")
        return font

    def list(self):
        entries = [{"id": preset, "name": name} for preset, name in FONT_PRESETS]
        for path in self._workspace_entries(Path("fonts")):
            try:
                font = self.from_file(str(path))
            except (OSError, ValueError):
                continue
            entries.append({"id": path.as_posix(), **font.describe()})
        for ref in self._library_entries():
            try:
                font = self._installed_font(ref)
            except (OSError, ValueError):
                continue
            entries.append({"id": ref.key, **font.describe()})
        return entries

    def select(self, selector: str | None, state: ProjectState, source_path: str | None):
        if selector is None:
            if state.font_ref is None:
                return SelectedFont(state.settings.font_preset)
            selector = state.font_ref.key
        if selector in PRESETS:
            return SelectedFont(selector)
        if not re.fullmatch("[0-9a-f]{64}", selector):
            return self.from_file(selector)

        for ref in self._library_entries():
            if ref.key == selector:
                try:
                    return self._installed_font(ref)
                except (OSError, ValueError):
                    continue
        paths = self._workspace_entries(Path("fonts"))
        if source_path:
            parent = self.work.file(source_path, DOC_TYPES).parent
            paths.extend(self._workspace_entries(parent, only_twfont=True))
        for path in dict.fromkeys(paths):
            try:
                font = self.from_file(str(path))
            except (ValueError, OSError):
                continue
            if font.custom.ref.key == selector:
                return font
        raise RequestError(f"找不到指纹 {selector} 的字库。请把原字库放入工作区 fonts/，"
                           "或通过 font 指定原字库路径。桌面端可在「管理字库 → 导入成品字库（保留版本）…」安装。")


def with_font(state, selected, *, preserve_reference):
    reference = selected.custom.ref if selected.custom else None
    if preserve_reference and reference and state.font_ref and state.font_ref.key == reference.key:
        reference = state.font_ref
    return replace(state, settings=replace(state.settings, font_preset=selected.preset), font_ref=reference)


def document_for(state):
    return state.document if state.document is not None else parse_text(state.text)


def _text_spans(blocks):
    for block in blocks:
        if block.table:
            for cell in block.table.cells:
                yield from _text_spans(cell.blocks)
        else:
            yield from (span.text for span in block.spans if not span.formula)


def coverage(state, selected):
    counts = Counter(c for span in _text_spans(document_for(state).blocks) for c in span if not c.isspace())
    sources = Counter()
    missing = []
    for char, count in counts.most_common():
        source = selected.source_of(char)
        sources[source] += 1
        if source == "missing":
            missing.append({"char": char, "count": count})
    return {"unique": len(counts), "covered": len(counts) - len(missing), "occurrences": counts.total(),
            "by_source": dict(sources), "missing": missing}


def arrange(state, selected):
    doc = document_for(state)
    doc = DocumentInput(doc.blocks + tuple(Block(drawing=d) for d in state.drawings), doc.warnings)
    provider = selected.custom.layout_glyph if selected.custom else lambda c: glyph(c, selected.preset)
    result = layout_document(doc, state.settings, provider)
    if not state.layout_moves:
        return result
    saved = defaultdict(dict)
    for move in state.layout_moves:
        saved[move.page_index, move.page_key][move.item_index] = move.offset_mm
    pages = list(result.pages)
    pending = len(state.layout_moves)
    for i, page in enumerate(pages):
        offsets = saved.get((i, page_layout_key(page)), {})
        moves = {item: delta for item, delta in offsets.items() if item < len(page.items)}
        if moves:
            pages[i] = move_page_items(page, moves)
            pending -= len(moves)
    warnings = (f"{pending} 处拖动与当前排版不匹配，暂未套用。",) if pending else ()
    return replace(result, pages=tuple(pages), warnings=warnings + result.warnings)
