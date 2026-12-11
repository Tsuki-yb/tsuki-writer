"""Import, store and learn single-line font sets without a network service."""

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
from .model import FontGlyph, Strokes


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

    @cached_property
    def ref(self) -> FontRef:
        payload = _json([self.style_revision, self.personal, self.glyphs, self.advances])
        return FontRef(sha256(payload).hexdigest(), self.name)

    @cached_property
    def styles(self) -> dict[bool, _Style | HandwritingStyle]:
        # Older project fingerprints retain the learning rule used when they were saved.
        learner = learn_style if self.style_revision == 2 else _learn
        return {wide: learner((char, strokes) for char, strokes in self.glyphs.items()
                              if (east_asian_width(char) in {"F", "W"}) == wide) for wide in (True, False)}

    def resolve(self, char: str) -> tuple[Strokes | None, str]:
        strokes = self.glyphs.get(char)
        if strokes:
            return strokes, "sample" if self.personal else "font"
        base = glyph(char)
        if base and self.personal and char.isalnum():
            style = self.styles[east_asian_width(char) in {"F", "W"}]
            if not style.is_neutral:
                return style.apply(base), "learned"
        return base, "fallback" if base is not None else "missing"

    def strokes(self, char: str) -> Strokes | None:
        return self.resolve(char)[0]

    def layout_glyph(self, char: str) -> Strokes | FontGlyph | None:
        strokes = self.strokes(char)
        width = self.advances.get(char)
        return FontGlyph(strokes, width) if width is not None and strokes else strokes


def make_font(name: str, glyphs: dict, *, personal: bool = False, notice: str = "", advances: dict | None = None,
              style_revision: int | None = None) -> StrokeFont:
    if not isinstance(name, str):
        raise ValueError("缺少字库名称。")
    name = name.strip()
    FontRef("0" * 64, name)
    if type(personal) is not bool or not isinstance(notice, str) or len(notice) > 32_768:
        raise ValueError("字库来源信息无效。")
    if style_revision is None:
        style_revision = 2 if personal else 1
    if type(style_revision) is not int or style_revision not in (1, 2) or (style_revision == 2 and not personal):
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
    if len(normalized) < (MIN_SAMPLES if personal else 1):
        raise ValueError(f"个人字库至少需要 {MIN_SAMPLES} 个采样字。" if personal else "字体中没有可用笔画。")
    if advances is None:
        advances = {}
    if not isinstance(advances, dict) or len(advances) > _MAX_GLYPHS:
        raise ValueError("字库字宽无效。")
    widths = {}
    for char, width in advances.items():
        if char not in normalized or type(width) not in (float, int) or not 0 < width <= 1:
            raise ValueError("字宽须对应有效字形，并位于 0–1 的字格内。")
        widths[char] = max(.000001, round(width, 6))
    return StrokeFont(name, normalized, personal, notice, widths, style_revision)


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _load_twfont(path: Path) -> StrokeFont:
    try:
        value = json.loads(_read_text(path), object_pairs_hook=_unique_keys)
    except (RecursionError, ValueError) as error:
        raise ValueError(f"无法读取月书字库：{error}") from error
    if (not isinstance(value, dict) or value.get("format") != "tsuki-strokes"
            or type(value.get("version")) is not int or value["version"] not in (1, 2)):
        raise ValueError("需要月书笔画字库格式 v1 或 v2。")
    return make_font(value.get("name"), value.get("glyphs"), personal=value.get("personal", False),
                     notice=value.get("notice", ""), advances=value.get("advances"), style_revision=value["version"])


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
    raise ValueError("请选择明文 v3 .gfont、penplot .psf、月书 .twfont 或含 medians 的 .jsonl/.txt。")


def save_font(path: Path, font: StrokeFont) -> None:
    data = _json({"format": "tsuki-strokes", "version": font.style_revision, "name": font.name, "personal": font.personal,
                  "notice": font.notice, "glyphs": font.glyphs, "advances": font.advances})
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
