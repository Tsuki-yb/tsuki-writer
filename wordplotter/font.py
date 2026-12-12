"""Single-line glyphs and runtime treatments of the bundled stroke data.

2026-12-11: added horizontal scaling and shear to the Hanzi Writer 2.0.1
medians at lookup time. The source medians are distributed with data/ARPHICPL.TXT.
"""

import gzip
import json
from functools import lru_cache
from math import isfinite
from pathlib import Path
from struct import error as StructError, iter_unpack, unpack, unpack_from
from typing import BinaryIO
from unicodedata import east_asian_width
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZlibError

from .latin import latin_glyph
from .model import Point, Strokes


FONT_PRESETS: tuple[tuple[str, str], ...] = (
    ("standard", "标准"),
    ("compact", "紧凑（派生）"),
    ("relaxed", "舒展（派生）"),
    ("slanted", "右倾（派生）"),
)

# Horizontal scale and rightward slant per unit of vertical rise.
_TREATMENTS = {
    "compact": (0.76, 0.0),
    "relaxed": (1.22, 0.0),
    "slanted": (1.0, 0.24),
}
_LATIN_ALIASES = {"！": "!", "？": "?", "［": "[", "］": "]", "＋": "+", "＝": "=", "％": "%", "∶": ":"}


_PUNCTUATION: dict[str, Strokes] = {
    "，": (((.195, .806), (.239, .854), (.215, .923), (.156, .972)),),
    "。": (((.317, .840), (.278, .767), (.205, .762), (.142, .811), (.142, .884), (.200, .928), (.275, .918), (.317, .840)),),
    "、": (((.18, .73), (.29, .89)),),
    "：": (((.22, .37), (.24, .39)), ((.22, .73), (.24, .75))),
    "；": (((.22, .37), (.24, .39)), ((.23, .73), (.28, .81), (.19, .95))),
    "（": (((.62, .08), (.46, .28), (.41, .50), (.46, .73), (.62, .93)),),
    "）": (((.30, .08), (.46, .28), (.51, .50), (.46, .73), (.30, .93)),),
    "「": (((.63, .13), (.28, .13), (.28, .60)),),
    "」": (((.29, .39), (.64, .39), (.64, .88)),),
    "《": (((.59, .13), (.32, .50), (.59, .88)), ((.82, .13), (.55, .50), (.82, .88))),
    "》": (((.18, .13), (.45, .50), (.18, .88)), ((.41, .13), (.68, .50), (.41, .88))),
    "“": (((.26, .11), (.16, .25), (.23, .31)), ((.47, .11), (.37, .25), (.44, .31))),
    "”": (((.58, .13), (.64, .20), (.54, .33)), ((.79, .13), (.85, .20), (.75, .33))),
    "‘": (((.30, .11), (.20, .25), (.27, .31)),),
    "’": (((.68, .13), (.74, .20), (.64, .33)),),
    "—": (((.06, .51), (.94, .51)),),
    "…": (((.19, .50), (.22, .51)), ((.48, .50), (.51, .51)), ((.77, .50), (.80, .51))),
    "～": (((.07, .53), (.18, .44), (.28, .41), (.39, .44), (.60, .54), (.72, .57), (.82, .54), (.92, .46)),),
    "℃": (((.26, .18), (.24, .12), (.18, .10), (.12, .12), (.10, .18), (.12, .24), (.18, .26),
           (.24, .24), (.26, .18)),
          ((.88, .28), (.80, .20), (.68, .17), (.54, .19), (.43, .29), (.37, .45), (.37, .62),
           (.42, .76), (.54, .84), (.69, .86), (.82, .81), (.88, .73))),
}


@lru_cache(maxsize=1)
def _dataset() -> dict[str, list]:
    path = Path(__file__).with_name("data") / "hanzi.json.gz"
    with gzip.open(path, "rt", encoding="utf-8") as source:
        glyphs = json.load(source)
    glyphs.pop("_notice", None)
    return glyphs


def _standard_glyph(char: str) -> Strokes | None:
    if char in _PUNCTUATION:
        return _PUNCTUATION[char]
    strokes = _dataset().get(char)
    if strokes:
        return tuple(tuple((horizontal / 1024, (900 - vertical) / 1024) for horizontal, vertical in stroke) for stroke in strokes)
    return latin_glyph(_LATIN_ALIASES.get(char, char))


@lru_cache(maxsize=4096)
def glyph(char: str, preset: str = "standard") -> Strokes | None:
    """Return y-down em strokes, () for a space, or None for a missing glyph.

    An unknown preset ID raises ValueError.
    """
    if preset == "standard":
        return _standard_glyph(char)
    try:
        scale, slant = _TREATMENTS[preset]
    except KeyError:
        raise ValueError(f"Unknown font preset: {preset!r}") from None

    strokes = _standard_glyph(char)
    if not strokes:
        return strokes
    wide = east_asian_width(_LATIN_ALIASES.get(char, char)) in {"F", "W"}
    x_anchor = 0.5 if wide else 0.0
    slant_anchor = 0.5 if wide else 0.75
    if char in _PUNCTUATION:
        # CJK punctuation has intentional side bearings and vertical placement.
        xs, ys = zip(*(point for stroke in strokes for point in stroke))
        x_anchor = (min(xs) + max(xs)) / 2
        slant_anchor = (min(ys) + max(ys)) / 2

    styled = tuple(tuple((x_anchor + (x - x_anchor) * scale + (slant_anchor - y) * slant, y)
                         for x, y in stroke) for stroke in strokes)
    left = min(x for stroke in styled for x, _ in stroke)
    right = max(x for stroke in styled for x, _ in stroke)
    if 0 <= left and right <= 1:
        return styled

    # Shift the whole glyph into the em. Fit its width only when shifting is insufficient.
    width = right - left
    origin = max(0.0, min(left, 1 - width))
    divisor = max(1.0, width)
    return tuple(tuple((origin + (x - left) / divisor, y) for x, y in stroke) for stroke in styled)


# Plain v3 layout described at https://github.com/ZLF0621/kdraw-gfont-tools and
# verified with the workspace's own APL-covered Hanzi Writer 2.0.1 export.
_GFONT_HEADER = b"\x00\x00\x00\x03\x00\x07kvenjoy"
_GFONT_SIZE_LIMIT = 16 * 1024 * 1024


def load_gfont(path: str | Path) -> dict[str, Strokes]:
    """Load the stroke archive from a local v3 or v5 .gfont.

    V3 uses its recorded design reference. V5 estimates a common character
    cell from the recorded ink. Both formats store coordinates with y down.
    Missing characters can be resolved with glyph(). Malformed or unsupported
    files raise ValueError, and file I/O errors propagate.
    """
    with Path(path).open("rb") as source:
        size = source.seek(0, 2)
        if size > _GFONT_SIZE_LIMIT:
            raise ValueError("The .gfont file exceeds the size limit.")
        source.seek(0)
        version = int.from_bytes(source.read(4), "big")
        try:
            if version == 5:
                metadata_size, = unpack(">I", source.read(4))
                if metadata_size > size - 12:
                    raise ValueError("Invalid v5 .gfont metadata length.")
                source.seek(metadata_size, 1)
                previews, = unpack(">I", source.read(4))
                reference, glyph_count = None, None
            elif version == 3 and source.read(len(_GFONT_HEADER) - 4) == _GFONT_HEADER[4:]:
                reference, glyph_count, previews = _read_gfont_metadata(source)
            else:
                raise ValueError("Expected a plain v3 .gfont header or a v5 .gfont header.")
            if previews > 65_535:
                raise ValueError("Invalid .gfont preview count.")
            _skip_gfont_previews(source, previews)
            offset = source.tell()
            if source.read(4) != b"PK\x03\x04":
                raise ValueError("Missing .gfont glyph archive.")
            with ZipFile(source) as archive:
                entries = archive.infolist()
                if (not 1 <= len(entries) <= 65_536 or previews > len(entries)
                        or (glyph_count is not None and len(entries) != glyph_count)
                        or min(entry.header_offset for entry in entries) != offset
                        or sum(entry.file_size for entry in entries) > _GFONT_SIZE_LIMIT):
                    raise ValueError("Invalid .gfont glyph archive size or entry count.")
                glyphs = {}
                for entry in entries:
                    # A record has at most 32,767 points (two floats and one flag each).
                    if (entry.flag_bits & 1 or entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                            or entry.file_size > 10 + 32_767 * 9):
                        raise ValueError("Unsupported .gfont glyph archive entry.")
                    with archive.open(entry) as record:
                        char, strokes = _gfont_strokes(entry.filename, record.read(entry.file_size + 1), version)
                    if char in glyphs:
                        raise ValueError(f"Duplicate .gfont glyph for {char!r}.")
                    glyphs[char] = strokes
        except (BadZipFile, StructError, ZlibError, EOFError, NotImplementedError) as error:
            label = "plain v3" if version == 3 else "v5"
            raise ValueError(f"Malformed {label} .gfont.") from error

    if reference is None:
        # Some v5 files contain isolated UTF-16 surrogate entries. They cannot
        # identify Unicode characters without their matching half.
        return _fit_v5_glyphs({c: ink for c, ink in glyphs.items() if not 0xD800 <= ord(c) <= 0xDFFF})
    left, top, right, bottom = -reference / 2, -reference, reference / 2, 0
    for strokes in glyphs.values():
        for stroke in strokes:
            for x, y in stroke:
                left, top = min(left, x), min(top, y)
                right, bottom = max(right, x), max(bottom, y)
    em = max(right - left, bottom - top)
    for char, strokes in glyphs.items():
        glyphs[char] = tuple(tuple(((x - left) / em, (y - top) / em) for x, y in stroke) for stroke in strokes)
    return glyphs


def _read_gfont_metadata(source: BinaryIO) -> tuple[int, int, int]:
    strings, = unpack(">I", source.read(4))
    if strings != 4:
        raise ValueError("Invalid .gfont metadata count.")
    for _ in range(strings):
        size, = unpack(">H", source.read(2))
        source.seek(size, 1)
    reference, reserved, glyphs, tail, previews = unpack(">4HI", source.read(12))
    if not reference or not glyphs or reserved or tail or previews > glyphs:
        raise ValueError("Invalid .gfont design reference or record count.")
    return reference, glyphs, previews


def _skip_gfont_previews(source: BinaryIO, previews: int) -> None:
    for _ in range(previews):
        _, coordinates = unpack(">HI", source.read(6))
        if coordinates > 65_534 or coordinates % 2:
            raise ValueError("Invalid .gfont preview coordinates.")
        source.seek(coordinates * 4, 1)
        points, = unpack(">I", source.read(4))
        if points * 2 != coordinates:
            raise ValueError("Invalid .gfont preview point count.")
        source.seek(points, 1)


def _gfont_strokes(name: str, record: bytes, version: int) -> tuple[str, Strokes]:
    codepoint, reserved, coordinates = unpack_from(">3H", record)
    flags_offset = 10 + coordinates * 4
    points, = unpack_from(">I", record, flags_offset - 4)
    flags = record[flags_offset:]
    if (name != str(codepoint) or (version == 3 and 0xD800 <= codepoint <= 0xDFFF) or reserved
            or points * 2 != coordinates or len(flags) != points or (flags and flags[0] != 0)):
        raise ValueError(f"Invalid .gfont glyph record for code point {codepoint}.")

    strokes: list[list[Point]] = []
    coordinates_view = memoryview(record)[6:flags_offset - 4]
    for (x, y), flag in zip(iter_unpack(">ff", coordinates_view), flags):
        if flag > 1 or not (isfinite(x) and isfinite(y)):
            raise ValueError(f"Invalid .gfont point for code point {codepoint}.")
        if flag == 0:
            strokes.append([])
        strokes[-1].append((x, y))
    if version == 3 and any(len(stroke) < 2 for stroke in strokes):
        raise ValueError(f"Incomplete .gfont stroke for code point {codepoint}.")
    return chr(codepoint), tuple(tuple(stroke) for stroke in strokes)


def _fit_v5_glyphs(glyphs: dict[str, Strokes]) -> dict[str, Strokes]:
    """Estimate a shared em from ink because the v5 header has no plaintext em."""
    bounds = {}
    for char, strokes in glyphs.items():
        if strokes:
            xs, ys = zip(*(p for stroke in strokes for p in stroke))
            bounds[char] = (min(xs), min(ys), max(xs), max(ys))
    if not bounds:
        return glyphs
    han = [box for c, box in bounds.items() if 0x4E00 <= ord(c) <= 0x9FFF]
    sample = han if len(han) >= 30 else list(bounds.values())
    # A stray stroke far outside the usual character cell should affect only
    # its own character. Symbols still share the baseline and scale of the Han.
    edges = [sorted(edge) for edge in zip(*sample)]
    trim = len(sample) // 50
    upper = len(sample) - 1 - trim
    left, top, right, bottom = edges[0][trim], edges[1][trim], edges[2][upper], edges[3][upper]
    em = max(right - left, bottom - top) / .92 or 1.
    origin_x, origin_y = (left + right - em) / 2, (top + bottom - em) / 2
    for char, (left, top, right, bottom) in bounds.items():
        scale = max(em, right - left, bottom - top)
        x0 = max(right - scale, min(origin_x, left))
        y0 = max(bottom - scale, min(origin_y, top))
        glyphs[char] = tuple(tuple((min(1., max(0., (x - x0) / scale)),
                                    min(1., max(0., (y - y0) / scale))) for x, y in stroke)
                             for stroke in glyphs[char])
    return glyphs
