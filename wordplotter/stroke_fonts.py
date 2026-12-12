"""Import, store and learn single-line font sets without a network service."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from statistics import median
from tempfile import NamedTemporaryFile
from unicodedata import category, east_asian_width

from .font import glyph, load_gfont
from .handwriting import HandwritingStyle, learn_style
from .ink_composer import InkComposer
from .model import FontGlyph, Strokes
from .writer_model import WriterModel


_MAX_BYTES = 48 * 1024 * 1024
_MAX_GLYPHS = 65_535
_MAX_POINTS = 2_000_000
_MAX_GLYPH_POINTS = 32_767
_MAX_MEDIAN_LINE_BYTES = 256 * 1024
_FONT_KEY = re.compile(r"[0-9a-f]{64}")
MIN_SAMPLES = 3
GLYPH_SAMPLES = "永月日木中文国书心大小年山水人AaHof"


def is_glyph_character(char: str) -> bool:
    return isinstance(char, str) and len(char) == 1 and not char.isspace() and category(char) not in {"Cc", "Cf", "Cs"}


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("字库中有重复的字段或字形。")
    return result


def _read_text(path: Path) -> str:
    with path.open("rb") as stream:
        content = stream.read(_MAX_BYTES + 1)
    if len(content) > _MAX_BYTES:
        raise ValueError("字库超过 48 MiB。")
    return content.decode("utf-8-sig")


def _normal_strokes(value) -> Strokes:
    if not isinstance(value, (tuple, list)) or len(value) > _MAX_GLYPH_POINTS:
        raise ValueError("字形需要由多段单线笔画组成。")
    points = 0
    strokes = []
    for stroke in value:
        if not isinstance(stroke, (tuple, list)) or not stroke or len(stroke) > _MAX_GLYPH_POINTS:
            raise ValueError("字形包含空笔画或过长的笔画。")
        points += len(stroke)
        if points > _MAX_GLYPH_POINTS:
            raise ValueError("一个字的笔迹点数超过上限。")
        normalized = []
        for point in stroke:
            if not isinstance(point, (tuple, list)) or len(point) != 2 or any(
                type(coordinate) not in (int, float) or not 0 <= coordinate <= 1 for coordinate in point
            ):
                raise ValueError("笔迹点必须位于 0–1 的字格内。")
            normalized.append(tuple(round(float(coordinate), 6) for coordinate in point))
        strokes.append(tuple(normalized))
    return tuple(strokes)


@dataclass(frozen=True)
class FontRef:
    key: str
    name: str

    def __post_init__(self):
        if not isinstance(self.key, str) or not _FONT_KEY.fullmatch(self.key):
            raise ValueError("字库指纹无效。")
        if not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 80 or any(
            category(char).startswith("C") for char in self.name
        ):
            raise ValueError("字库名称须为 1–80 个可显示字符。")


def _ink_bounds(strokes: Strokes) -> tuple[float, float, float, float]:
    xs, ys = zip(*(point for stroke in strokes for point in stroke))
    return min(xs), min(ys), max(xs), max(ys)


def _limit(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _fit_em(strokes: Strokes) -> Strokes:
    left, top, right, bottom = _ink_bounds(strokes)
    scale = min(1, 1 / max(right - left, bottom - top, 1))
    dx = max(-left * scale, min(0, 1 - right * scale))
    dy = max(-top * scale, min(0, 1 - bottom * scale))
    return tuple(tuple((_limit(x * scale + dx, 0, 1), _limit(y * scale + dy, 0, 1)) for x, y in stroke)
                 for stroke in strokes)


def _stem_slant(strokes: Strokes) -> float | None:
    slopes = []
    for stroke in strokes:
        dx = stroke[-1][0] - stroke[0][0]
        dy = stroke[-1][1] - stroke[0][1]
        if abs(dy) >= .14 and abs(dx) <= .65 * abs(dy):
            slopes.append(dx / dy)
    return median(slopes) if slopes else None


@dataclass(frozen=True)
class _Style:
    width: float = 1
    height: float = 1
    shift_x: float = 0
    shift_y: float = 0
    slant: float = 0

    @property
    def is_neutral(self) -> bool:
        return self == _Style()

    def apply(self, strokes: Strokes) -> Strokes:
        left, top, right, bottom = _ink_bounds(strokes)
        cx, cy = (left + right) / 2, (top + bottom) / 2
        transformed = tuple(
            tuple((cx + (x - cx) * self.width + (y - cy) * self.slant + self.shift_x,
                   cy + (y - cy) * self.height + self.shift_y) for x, y in stroke)
            for stroke in strokes
        )
        return _fit_em(transformed)


def _learn(samples) -> _Style:
    widths, heights, shifts_x, shifts_y, slants = [], [], [], [], []
    for char, sample in samples:
        reference = glyph(char)
        if not reference or not char.isalnum():
            continue
        l0, t0, r0, b0 = _ink_bounds(reference)
        l1, t1, r1, b1 = _ink_bounds(sample)
        if min(r0 - l0, r1 - l1) >= .1:
            widths.append((r1 - l1) / (r0 - l0))
            shifts_x.append((l1 + r1 - l0 - r0) / 2)
        if min(b0 - t0, b1 - t1) >= .1:
            heights.append((b1 - t1) / (b0 - t0))
            shifts_y.append((t1 + b1 - t0 - b0) / 2)
        base, drawn = _stem_slant(reference), _stem_slant(sample)
        if base is not None and drawn is not None:
            slants.append(drawn - base)
    return _Style(
        _limit(median(widths) if widths else 1, .65, 1.3),
        _limit(median(heights) if heights else 1, .65, 1.25),
        _limit(median(shifts_x) if shifts_x else 0, -.14, .14),
        _limit(median(shifts_y) if shifts_y else 0, -.16, .16),
        _limit(median(slants) if slants else 0, -.28, .28),
    )


@dataclass(frozen=True)
class StrokeFont:
    name: str
    glyphs: dict[str, Strokes]
    personal: bool = False
    notice: str = ""
    advances: dict[str, float] = field(default_factory=dict)
    style_revision: int = 1
    original_chars: str = ""
    assisted_chars: str = ""
    donor_chars: dict[str, str] = field(default_factory=dict)
    writer_model: WriterModel | None = None
    references: dict[str, Strokes] = field(default_factory=dict)

    @cached_property
    def ref(self) -> FontRef:
        if self.writer_model is not None:
            # The optional preview inventory does not affect any rendered character.
            payload = [self.style_revision, self.writer_model.to_dict(), self.references]
            return FontRef(sha256(_json(payload)).hexdigest(), self.name)
        fields = [self.style_revision, self.personal, self.glyphs, self.advances]
        if self.style_revision >= 3:
            fields.append(self.original_chars)
        if self.style_revision >= 4:
            fields.append(self.assisted_chars)
        if self.style_revision >= 5:
            fields.append(self.donor_chars)
        payload = _json(fields)
        return FontRef(sha256(payload).hexdigest(), self.name)

    @property
    def sample_glyphs(self) -> dict[str, Strokes]:
        if not self.personal:
            return {}
        if self.style_revision == 6:
            return dict(self.references)
        return {char: self.glyphs[char] for char in self.original_chars} if self.style_revision >= 3 else dict(self.glyphs)

    @cached_property
    def styles(self) -> dict[bool, _Style | HandwritingStyle]:
        # Older project fingerprints retain the learning rule used when they were saved.
        learner = learn_style if self.style_revision == 2 else _learn
        return {wide: learner((char, strokes) for char, strokes in self.glyphs.items()
                              if (east_asian_width(char) in {"F", "W"}) == wide) for wide in (True, False)}

    @cached_property
    def _predict(self):
        return lru_cache(maxsize=768)(self.writer_model.render)

    def resolve(self, char: str) -> tuple[Strokes | None, str]:
        if self.style_revision == 6:
            if char.isspace():
                return (), "space"
            strokes = self._predict(char)
            return (strokes, "styled") if strokes else (None, "missing")
        strokes = self.glyphs.get(char)
        if strokes:
            if self.style_revision >= 3 and char not in self.original_chars:
                return strokes, "assisted" if char in self.assisted_chars else "generated"
            return strokes, "sample" if self.personal else "font"
        if self.style_revision == 5:
            return ((), "space") if char.isspace() else (None, "missing")
        base = glyph(char)
        if base and self.personal and self.style_revision < 3 and char.isalnum():
            style = self.styles[east_asian_width(char) in {"F", "W"}]
            if not style.is_neutral:
                return style.apply(base), "learned"
        return base, "fallback" if base is not None else "missing"

    def strokes(self, char: str) -> Strokes | None:
        return self.resolve(char)[0]

    @cached_property
    def _handwriting_em(self) -> tuple[float, float, float]:
        if self.style_revision == 5:
            # Calibrate to the capture cell from the writer's own ink. Keep
            # aspect ratio, relative sizes, and the original portable samples.
            boxes = [_ink_bounds(strokes) for char, strokes in self.sample_glyphs.items()
                     if char.isalnum() and east_asian_width(char) in {"F", "W"}]
            rows = [(max(r-l, b-t), (r+l)/2, (b+t)/2) for l, t, r, b in boxes if min(r-l, b-t) >= .14]
            if len(rows) < MIN_SAMPLES:
                return 1., 0., 0.
            extent, x, y = map(median, zip(*rows))
            gain = _limit(.78 / extent, .8, 1.9)
            return gain, .5 - gain * x, .5 - gain * y
        measurements = []
        for char, sample in self.sample_glyphs.items():
            if not char.isalnum() or east_asian_width(char) not in {"F", "W"}:
                continue
            reference = glyph(char)
            if not reference:
                continue
            left, top, right, bottom = _ink_bounds(sample)
            x0, y0, x1, y1 = _ink_bounds(reference)
            if min(right - left, bottom - top, x1 - x0, y1 - y0) < .20:
                continue
            ratio = min((x1 - x0) / (right - left), (y1 - y0) / (bottom - top))
            measurements.append((ratio, (left + right) / 2, (top + bottom) / 2,
                                 (x0 + x1) / 2, (y0 + y1) / 2))
        if len(measurements) < MIN_SAMPLES:
            return 1., 0., 0.
        gain, x, y, ref_x, ref_y = map(median, zip(*measurements))
        gain = _limit(gain, .8, 1.9)
        return gain, ref_x - gain * x, ref_y - gain * y

    @cached_property
    def _model_em(self):
        # A writer may fill half of a mouse capture cell and most of a paper
        # cell. Size typeset text in ems using a single similarity per script.
        # Keep relative glyph sizes, internal proportions, and Latin baselines.
        frames = {}
        for wide, anchors in ((True, "中日永木国田"), (False, "Hamngo")):
            measurements = []
            for c in anchors:
                sample = self._predict(c)
                neutral = glyph(c)
                if sample and neutral:
                    l, t, r, b = _ink_bounds(sample)
                    x, y, u, v = _ink_bounds(neutral)
                    extent = max(r-l, b-t)
                    if extent > .01:
                        measurements.append((max(u-x, v-y)/extent, (l+r)/2, (t+b)/2, (x+u)/2, (y+v)/2))
            if measurements:
                scale, cx, cy, base_x, base_y = map(median, zip(*measurements))
                scale = _limit(scale, .55, 3.)
                frames[wide] = scale, base_x - scale*cx, base_y - scale*cy
        return frames

    def layout_glyph(self, char: str) -> Strokes | FontGlyph | None:
        strokes = self.strokes(char)
        if strokes is None and self.style_revision in (5, 6):
            return FontGlyph((), 1. if east_asian_width(char) in {"F", "W"} else .55)
        if strokes:
            gain, dx, dy = 1., 0., 0.
            wide = east_asian_width(char) in {"F", "W"}
            if self.style_revision == 6:
                gain, dx, dy = self._model_em.get(wide, (1., 0., 0.))
            elif self.style_revision in (4, 5) and char in self.glyphs and char.isalnum() and wide:
                gain, dx, dy = self._handwriting_em
            if (gain, dx, dy) != (1., 0., 0.):
                strokes = _fit_em(tuple(tuple((gain * x + dx, gain * y + dy) for x, y in stroke) for stroke in strokes))
        width = self.advances.get(char)
        return FontGlyph(strokes, width) if width is not None and strokes else strokes


def make_font(name: str, glyphs: dict, *, personal: bool = False, notice: str = "", advances: dict | None = None,
              style_revision: int | None = None, original_chars: str = "", assisted_chars: str = "",
              donor_chars: dict[str, str] | None = None) -> StrokeFont:
    if not isinstance(name, str):
        raise ValueError("缺少字库名称。")
    name = name.strip()
    FontRef("0" * 64, name)
    if type(personal) is not bool or not isinstance(notice, str) or len(notice) > 32_768:
        raise ValueError("字库来源信息无效。")
    if style_revision is None:
        style_revision = 2 if personal else 1
    if type(style_revision) is not int or style_revision not in (1, 2, 3, 4, 5) or (style_revision > 1 and not personal):
        raise ValueError("字库的笔迹学习版本无效。")
    if not isinstance(glyphs, dict) or len(glyphs) > _MAX_GLYPHS:
        raise ValueError("字库的字形数量超出上限。")
    normalized = {}
    points = 0
    for char, value in glyphs.items():
        if not value and isinstance(value, (list, tuple)):
            continue  # Empty records in imported fonts should fall back to the built-in glyph.
        if not is_glyph_character(char):
            raise ValueError("每个字形需要一个可显示的 Unicode 字符。")
        strokes = _normal_strokes(value)
        points += sum(len(stroke) for stroke in strokes)
        if points > _MAX_POINTS:
            raise ValueError("字库的笔迹点数超出上限。")
        normalized[char] = strokes
    minimum = MIN_SAMPLES if personal and style_revision < 5 else 1
    if len(normalized) < minimum:
        raise ValueError(f"个人字库至少需要 {minimum} 个采样字。" if personal else "字体中没有可用笔画。")
    if advances is None:
        advances = {}
    if not isinstance(advances, dict) or len(advances) > _MAX_GLYPHS:
        raise ValueError("字库字宽无效。")
    widths = {}
    for char, width in advances.items():
        if char not in normalized or type(width) not in (float, int) or not 0 < width <= 1:
            raise ValueError("字宽须对应有效字形，并位于 0–1 的字格内。")
        widths[char] = max(.000001, round(width, 6))
    if style_revision >= 3:
        if (not isinstance(original_chars, str) or not minimum <= len(original_chars) <= len(normalized)
                or len(set(original_chars)) != len(original_chars)
                or any(char not in normalized for char in original_chars)):
            raise ValueError("独立手写字库需要标出原始采样字。")
        original_chars = "".join(sorted(original_chars))
    else:
        original_chars = ""
    if style_revision >= 4:
        originals = set(original_chars)
        if (not isinstance(assisted_chars, str) or len(assisted_chars) > len(normalized) - len(originals)
                or len(set(assisted_chars)) != len(assisted_chars)
                or any(char not in normalized or char in originals for char in assisted_chars)):
            raise ValueError("部分学习字必须对应未采样的有效字形。")
        assisted_chars = "".join(sorted(assisted_chars))
    else:
        assisted_chars = ""
    if donor_chars is None:
        donor_chars = {}
    if not isinstance(donor_chars, dict):
        raise ValueError("字形的笔迹来源无效。")
    if style_revision == 5:
        originals = set(original_chars)
        if (assisted_chars or donor_chars.keys() != normalized.keys() - originals
                or any(not isinstance(value, str) or not value or not set(value) <= originals
                       for value in donor_chars.values())):
            raise ValueError("重组字需要标出原始笔迹来源。")
    elif donor_chars:
        raise ValueError("此版本不支持重组字来源。")
    return StrokeFont(name, normalized, personal, notice, widths, style_revision, original_chars, assisted_chars,
                      dict(donor_chars))


def compose_legacy_ink_font(source: StrokeFont, *, name: str | None = None,
                            characters: str | None = None, progress=None) -> StrokeFont:
    """Reproduce historic v5 assets for comparison with older releases."""
    samples = source.sample_glyphs if source.personal else source.glyphs
    if not samples:
        raise ValueError("请先录入或导入至少一个原始字样。")
    composer = InkComposer(samples)
    inventory = characters if characters is not None else composer.candidates
    target = tuple(dict.fromkeys(char for char in inventory if is_glyph_character(char)))
    glyphs = dict(samples)
    donors = {}
    if progress:
        progress(0, len(target))
    for index, char in enumerate(target, 1):
        if char not in glyphs:
            strokes = composer.compose(char)
            if strokes:
                glyphs[char] = strokes
                donors[char] = "".join(dict.fromkeys(composer.donors(char)))
        if progress and (index % 128 == 0 or index == len(target)):
            progress(index, len(target))
    notice = "字形由原始笔迹及其部件组成。组字关系来自 Make Me a Hanzi 字典。"
    if source.notice and source.style_revision != 5:
        notice += "\n原字库说明：" + source.notice
        if len(notice) > 32_768:
            notice = source.notice
    elif source.style_revision == 5:
        notice = source.notice
    advances = {char: width for char, width in source.advances.items() if char in samples}
    return make_font(name or source.name, glyphs, personal=True, style_revision=5,
                     original_chars="".join(samples), donor_chars=donors, advances=advances, notice=notice)


def _model_font(name: str, references: dict[str, Strokes], model: WriterModel, preview_chars: str,
                notice: str) -> StrokeFont:
    FontRef("0" * 64, name)
    if not isinstance(notice, str) or len(notice) > 32_768:
        raise ValueError("字库来源信息无效。")
    if (not isinstance(preview_chars, str) or len(preview_chars) > 128
            or not all(is_glyph_character(c) for c in preview_chars)):
        raise ValueError("风格字库的预览字符无效。")
    preview = {}
    for char in dict.fromkeys(preview_chars):
        paths = model.render(char)
        if paths:
            preview[char] = paths
    return StrokeFont(name, preview, personal=True, notice=notice, style_revision=6,
                      original_chars="".join(sorted(references)), writer_model=model, references=references)


def learn_personal_font(source: StrokeFont, *, name: str | None = None,
                        characters: str | None = None, progress=None) -> StrokeFont:
    """Fit a writer profile. Training ink is retained for editing, never used for rendering."""
    references = source.sample_glyphs if source.personal else source.glyphs
    if not references:
        raise ValueError("请至少提供一个可用于学习的参考字。")
    if progress:
        progress(0, 2)
    model = WriterModel.fit(references)
    if progress:
        progress(1, 2)
    preview = dict.fromkeys(c for c in (characters if characters is not None else sorted(references))
                            if is_glyph_character(c))
    notice = "从参考字学习书写结构，按目标字符的内容骨架重新生成笔迹。"
    if source.notice:
        notice = source.notice if source.style_revision == 6 else (notice + "\n原字库说明：" + source.notice)
        if len(notice) > 32_768:
            notice = source.notice
    font = _model_font(name or source.name, dict(references), model, "".join(list(preview)[:128]), notice)
    if progress:
        progress(2, 2)
    return font


# Existing Python clients pick up the same default as the desktop and MCP.
compose_personal_font = learn_personal_font


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _load_twfont(path: Path) -> StrokeFont:
    try:
        value = json.loads(_read_text(path), object_pairs_hook=_unique_keys)
    except (RecursionError, ValueError) as error:
        raise ValueError(f"无法读取月书字库：{error}") from error
    if (not isinstance(value, dict) or value.get("format") != "tsuki-strokes"
            or type(value.get("version")) is not int or value["version"] not in (1, 2, 3, 4, 5, 6)):
        raise ValueError("需要月书笔画字库格式 v1–v6。")
    if value["version"] == 6:
        if value.get("personal") is not True or any(
                key in value for key in ("glyphs", "donor_chars", "assisted_chars", "advances")):
            raise ValueError("风格字库不能携带用于直接输出的字形。")
        source = make_font(value.get("name"), value.get("references"), notice=value.get("notice", ""))
        model = WriterModel.from_dict(value.get("model"))
        return _model_font(source.name, source.glyphs, model, value.get("preview_chars", ""), source.notice)
    return make_font(value.get("name"), value.get("glyphs"), personal=value.get("personal", False),
                     notice=value.get("notice", ""), advances=value.get("advances"), style_revision=value["version"],
                     original_chars=value.get("original_chars", ""), assisted_chars=value.get("assisted_chars", ""),
                     donor_chars=value.get("donor_chars", {}))


def _median_strokes(medians) -> Strokes:
    if not isinstance(medians, list) or not medians:
        raise ValueError("需要非空的 medians 中轴笔画列表。请使用上游 graphics 数据。")
    strokes = []
    points = 0
    for stroke in medians:
        if not isinstance(stroke, list) or not stroke:
            raise ValueError("medians 中的每笔需要至少一个坐标点。")
        points += len(stroke)
        if points > _MAX_GLYPH_POINTS:
            raise ValueError("一个字的笔迹点数超过上限。")
        normalized = []
        for point in stroke:
            if not isinstance(point, list) or len(point) != 2 or any(
                type(coordinate) not in (int, float) or not -4096 <= coordinate <= 4096 for coordinate in point
            ):
                raise ValueError("medians 的点须为有限数值对 [x, y]，且坐标绝对值不得超过 4096。")
            x, y = point
            normalized.append((x / 1024, (900 - y) / 1024))
        strokes.append(tuple(normalized))
    # The upstream graphics exports share a 1024-unit em, with a top at y=900.
    # Animation medians can overshoot it. Fit the whole glyph to preserve its shape.
    return _fit_em(tuple(strokes))


def _load_medians(path: Path) -> StrokeFont:
    glyphs = {}
    seen = set()
    points = 0
    remaining = _MAX_BYTES
    with path.open("rb") as stream:
        number = 0
        while raw := stream.readline(min(remaining, _MAX_MEDIAN_LINE_BYTES) + 1):
            number += 1
            remaining -= len(raw)
            if remaining < 0:
                raise ValueError("中轴字库超过 48 MiB。")
            if len(raw) > _MAX_MEDIAN_LINE_BYTES:
                raise ValueError(f"中轴字库第 {number} 行超过 256 KiB。")
            try:
                line = raw.decode("utf-8-sig" if number == 1 else "utf-8").strip()
                if not line:
                    continue
                record = json.loads(line, object_pairs_hook=_unique_keys)
                if not isinstance(record, dict):
                    raise ValueError("每行需要一个 JSON 对象。")
                char, medians = record.get("character"), record.get("medians")
                # AnimCJK includes a U+3000 record with no ink.
                empty_space = (medians == [] and isinstance(char, str) and len(char) == 1 and category(char) == "Zs")
                if not (is_glyph_character(char) or empty_space):
                    raise ValueError("每行 JSON 对象需要一个可显示的 Unicode 字符 character。")
                if char in seen:
                    raise ValueError(f"重复定义字形「{char}」。")
                if len(seen) >= _MAX_GLYPHS:
                    raise ValueError("字库的字形数量超出上限。")
                seen.add(char)
                if medians == []:
                    continue
                strokes = _median_strokes(medians)
                points += sum(map(len, strokes))
                if points > _MAX_POINTS:
                    raise ValueError("字库的笔迹点数超出上限。")
                glyphs[char] = strokes
            except UnicodeDecodeError as error:
                raise ValueError(f"中轴字库第 {number} 行不是有效的 UTF-8。") from error
            except (json.JSONDecodeError, RecursionError) as error:
                raise ValueError(f"中轴字库第 {number} 行需要完整的 character + medians JSON 对象。") from error
            except ValueError as error:
                raise ValueError(f"中轴字库第 {number} 行：{error}") from error
    if not glyphs:
        raise ValueError("中轴字库没有字形。请选择包含 character 和 medians 的 graphics 文件。")
    notice = (
        "从逐行 JSON 提取 medians 中轴，并将坐标转换为月书字格。"
        "Make Me a Hanzi 和 AnimCJK 的官方 graphics 数据适用 Arphic Public License。"
        "再分发时请保留原始来源与许可文本。\n"
        "Make Me a Hanzi: https://github.com/skishore/makemeahanzi/blob/master/COPYING\n"
        "AnimCJK: https://github.com/parsimonhi/animCJK/blob/master/licenses/COPYING.txt"
    )
    return make_font(path.stem[:80], glyphs, notice=notice)


def _psf_number(value: str) -> float:
    number = float(value)
    if not isfinite(number) or abs(number) > 1_000_000:
        raise ValueError("PSF 坐标或字格大小超出范围。")
    return number


def _load_psf(path: Path) -> StrokeFont:
    # Implement the public penplot PSF v1 line format, using the same em convention as gfont.
    name, size, header = path.stem[:80], 0.0, False
    notes, records, advances = [], {}, {}
    current = None
    points = 0
    for number, raw in enumerate(_read_text(path).splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            header |= line == "#psf 1"
            if not records and len(notes) < 64:
                notes.append(line[:500])
            continue
        line = line.partition("#")[0].rstrip()
        field, *tail = line.split(maxsplit=1)
        field = field.lower()
        rest = tail[0] if tail else ""
        if field == "name" and current is None:
            name = rest.strip()
        elif field == "size" and current is None:
            size = _psf_number(rest)
        elif field in {"family", "author", "type"} and not records:
            notes.append(raw.strip()[:500])
        elif field == "glyph":
            fields = rest.split()
            try:
                char = chr(int(fields[0], 0))
            except (IndexError, ValueError, OverflowError) as error:
                raise ValueError(f"PSF 第 {number} 行的码点无效。") from error
            if char in records or len(records) >= _MAX_GLYPHS:
                raise ValueError(f"PSF 第 {number} 行重复定义字形或超出上限。")
            current = records[char] = []
            declared_width = next((value[4:] for value in fields[1:] if value.lower().startswith("adv=")), None)
            if declared_width is not None:
                width = _psf_number(declared_width)
                if width > 0:
                    advances[char] = width
        elif field == "end" and current is not None:
            current = None
        elif field in {"m", "l"} and current is not None and (field == "m" or current):
            coordinates = rest.split()
            if len(coordinates) != 2 or points >= _MAX_POINTS:
                raise ValueError(f"PSF 第 {number} 行坐标无效或超出点数上限。")
            point = tuple(_psf_number(value) for value in coordinates)
            if field == "m":
                current.append([point])
            else:
                current[-1].append(point)
            points += 1
        else:
            raise ValueError(f"PSF 第 {number} 行包含不支持的指令。")
    if not header or size <= 0:
        raise ValueError("需要 #psf 1 文件头和正的字格大小。")
    top, bottom, em = -size, 0.0, max(size, max(advances.values(), default=0))
    ink = {char: _ink_bounds(strokes) for char, strokes in records.items() if strokes and is_glyph_character(char)}
    for left, y0, right, y1 in ink.values():
        top, bottom = min(top, y0), max(bottom, y1)
        em = max(em, right - min(0, left), bottom - top)
    glyphs = {}
    for char, (left, _, _, _) in ink.items():
        origin = min(left, 0)
        glyphs[char] = tuple(tuple((_limit((x - origin) / em, 0, 1), _limit((y - top) / em, 0, 1))
                                   for x, y in stroke) for stroke in records[char])
    widths = {char: _limit(width / em, .000001, 1) for char, width in advances.items() if char in glyphs}
    return make_font(name, glyphs, notice="\n".join(notes), advances=widths)


def import_font(path: Path) -> StrokeFont:
    suffix = path.suffix.casefold()
    if suffix == ".gfont":
        glyphs = {char: strokes for char, strokes in load_gfont(path).items() if is_glyph_character(char)}
        return make_font(path.stem[:80], glyphs)
    if suffix == ".psf":
        return _load_psf(path)
    if suffix == ".twfont":
        return _load_twfont(path)
    if suffix in {".jsonl", ".txt"}:
        return _load_medians(path)
    raise ValueError("请选择 v3/v5 .gfont、penplot .psf、月书 .twfont 或含 medians 的 .jsonl/.txt。")


def save_font(path: Path, font: StrokeFont) -> None:
    content = {"format": "tsuki-strokes", "version": font.style_revision, "name": font.name, "personal": font.personal,
               "notice": font.notice, "glyphs": font.glyphs, "advances": font.advances}
    if font.style_revision >= 3:
        content["original_chars"] = font.original_chars
    if font.style_revision >= 4:
        content["assisted_chars"] = font.assisted_chars
    if font.style_revision >= 5:
        content["donor_chars"] = font.donor_chars
    if font.style_revision == 6:
        content = {"format": "tsuki-strokes", "version": 6, "name": font.name, "personal": True,
                   "notice": font.notice, "references": font.references, "model": font.writer_model.to_dict(),
                   "preview_chars": "".join(sorted(font.glyphs))}
    data = _json(content)
    if len(data) > _MAX_BYTES:
        raise ValueError("保存后的字库超过 48 MiB。")
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".twfont-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@lru_cache(maxsize=4)
def _cached_font(path: Path, stamp: int, size: int) -> StrokeFont:
    return _load_twfont(path)


class FontLibrary:
    def __init__(self, directory: Path):
        self.directory = directory

    def entries(self) -> tuple[FontRef, ...]:
        refs = []
        for path in self.directory.glob("*.twfont"):
            key, _, name = path.stem.partition("--")
            if _FONT_KEY.fullmatch(key) and name:
                try:
                    refs.append(FontRef(key, name))
                except ValueError:
                    continue
        return tuple(sorted(refs, key=lambda ref: (ref.name.casefold(), ref.key)))

    def add(self, font: StrokeFont) -> FontRef:
        self.directory.mkdir(parents=True, exist_ok=True)
        ref = font.ref
        saved_name = re.sub(r'[<>:"/\\|?*]', "·", ref.name).rstrip(". ") or "字库"
        save_font(self.directory / f"{ref.key}--{saved_name}.twfont", font)
        return FontRef(ref.key, saved_name)

    def load(self, ref: FontRef) -> StrokeFont:
        entries = (entry for entry in self.entries() if entry.key == ref.key)
        preferred = sorted(entries, key=lambda entry: entry != ref)
        if not preferred:
            raise ValueError(f"缺少字库「{ref.name}」。请在「管理字库」重新导入该字库，或选择另一套字体。")
        for entry in preferred:
            path = self.directory / f"{entry.key}--{entry.name}.twfont"
            try:
                stamp = path.stat()
                font = _cached_font(path, stamp.st_mtime_ns, stamp.st_size)
            except (OSError, ValueError):
                continue
            if font.ref.key == ref.key:
                return font
        raise ValueError(f"无法读取字库「{ref.name}」的原笔画版本，请重新关联原字库。")
