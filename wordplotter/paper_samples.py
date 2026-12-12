"""Register one fixed A4 form and measure handwriting as undirected geometry."""

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from .model import Strokes


# Geometry is in millimetres. Keep the footer registration key and layout
# version together if the sheet's labels or coordinates ever change.
CHARACTERS = "永月日木中文国书心大小年山水人AaHof一二十口田明林好河清"
MARKS = ((12, 12), (198, 12), (198, 285), (12, 285))
_VERSION_KEY = (1, 0, 1, 1, 0, 0, 1, 0)
_KEY_X, _KEY_Y, _KEY_PITCH = 84, 282, 6
_SCALE = 6
_BOX = 27
_INSET = 2


def _cell_origin(index):
    row, column = divmod(index, 5)
    return 21 + 35 * column, 52 + 38 * row


def sheet_svg() -> str:
    """Printable P1 form. Registration uses the centres of four black squares."""
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="210mm" height="297mm" viewBox="0 0 210 297">',
        '<title>月书 · 纸面参考采样 P1</title>',
        '<rect width="210" height="297" fill="white"/>',
        '<g font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" fill="#202020">',
        '<text x="21" y="19" font-size="6.5">纸面笔迹采样表</text>',
        '<text x="188" y="19" text-anchor="end" font-size="3.6">月书　P1 / A4</text>',
        '<text x="21" y="29" font-size="3.6">按格上方题签书写，每格一字。可跳格，请将未写的格子留空。</text>',
        '<text x="21" y="36" font-size="3.6">用深色笔，距框线至少 3 mm。拍摄时展平纸张，保留四角黑块和底部校验条。</text>',
    ]
    for x, y in MARKS:
        parts.append(f'<rect x="{x-2}" y="{y-2}" width="4" height="4" fill="black"/>')
    for i, char in enumerate(CHARACTERS):
        x, y = _cell_origin(i)
        parts.extend((
            f'<text x="{x}" y="{y-2.3}" font-size="4.7">{i+1:02d}　{char}</text>',
            f'<rect x="{x}" y="{y}" width="{_BOX}" height="{_BOX}" fill="none" stroke="#aab3b6" stroke-width=".24"/>',
        ))
    for i, bit in enumerate(_VERSION_KEY):
        if bit:
            x = _KEY_X + i * _KEY_PITCH
            parts.append(f'<rect x="{x-2}" y="{_KEY_Y-2}" width="4" height="4" fill="black"/>')
    parts.extend((
        '<text x="21" y="283" font-size="3.2">P1　校验条</text>',
        '</g></svg>',
    ))
    return "\n".join(parts) + "\n"


def load_photo(path: str | Path) -> Image.Image:
    """One display/extraction coordinate system, including EXIF rotation."""
    with Image.open(path) as src:
        if src.width * src.height > 60_000_000:
            raise ValueError("照片超过 6000 万像素，请缩小后再导入。")
        src.draft("RGB", (3600, 3600))
        upright = ImageOps.exif_transpose(src)
        upright.thumbnail((3600, 3600), Image.Resampling.LANCZOS)
        return upright.convert("RGB")


def rectify(image: Image.Image, corners) -> Image.Image:
    """Corners in input pixels, printed TL, TR, BR, BL marker centres."""
    points = np.asarray(corners, dtype=float)
    if (points.shape != (4, 2) or not np.isfinite(points).all()
            or (points < 0).any() or (points >= image.size).any()):
        raise ValueError("请在照片内依次标出四个黑块中心。")
    edges = np.roll(points, -1, axis=0) - points
    following = np.roll(edges, -1, axis=0)
    cross = edges[:, 0] * following[:, 1] - edges[:, 1] * following[:, 0]
    if (cross <= 0).any() or np.linalg.norm(edges, axis=1).min() < 300:
        raise ValueError("请按表格左上、右上、右下、左下顺序点击。短边标记间距需达到 300 像素。")
    # Pillow maps each *output* position to the corresponding source point.
    rows = []
    for (x, y), (u, v) in zip(np.asarray(MARKS) * _SCALE, points):
        rows.extend(((x, y, 1, 0, 0, 0, -u*x, -u*y),
                     (0, 0, 0, x, y, 1, -v*x, -v*y)))
    coefficients = np.linalg.solve(rows, points.ravel())
    page = image.convert("L").transform(
        (210 * _SCALE, 297 * _SCALE), Image.Transform.PERSPECTIVE, coefficients,
        Image.Resampling.BICUBIC, fillcolor=255,
    )
    gray = np.asarray(page)
    for mx, my in MARKS:
        x, y = mx * _SCALE, my * _SCALE
        patch = gray[y-19:y+20, x-19:x+20]
        paper = np.median(np.concatenate((patch[0], patch[-1], patch[:, 0], patch[:, -1])))
        ink = np.median(patch[16:23, 16:23])
        yy, xx = np.nonzero(patch < (paper + ink) / 2)
        if (paper - ink < 50 or not len(xx) or
                max(abs(xx.mean()-19), abs(yy.mean()-19)) > _SCALE):
            raise ValueError("定位点偏离黑块中心。可用滚轮放大照片，再重选四角。")
    scores = []
    y = _KEY_Y * _SCALE
    for i in range(len(_VERSION_KEY)):
        x = (_KEY_X + _KEY_PITCH * i) * _SCALE
        scores.append(np.median(gray[y-5:y+6, x-5:x+6]))
    light = min(v for v, bit in zip(scores, _VERSION_KEY) if not bit)
    dark = max(v for v, bit in zip(scores, _VERSION_KEY) if bit)
    if light - dark < 55:
        raise ValueError("未能识别 P1 校验条。请核对表格版本、方向和四个黑块中心，避免阴影遮住校验条。")
    return page


def _skeleton(mask):
    """Zhang–Suen thinning. The padded rim keeps each subiteration bounded."""
    pixels = np.pad(mask.astype(np.uint8), 1)
    middle = pixels[1:-1, 1:-1]
    ns = (pixels[:-2, 1:-1], pixels[:-2, 2:], pixels[1:-1, 2:], pixels[2:, 2:],
          pixels[2:, 1:-1], pixels[2:, :-2], pixels[1:-1, :-2], pixels[:-2, :-2])
    n, _, e, _, s, _, w, _ = ns
    while True:
        changed = False
        for second in (False, True):
            count = sum(ns)
            rises = sum((a == 0) & (b == 1) for a, b in zip(ns, ns[1:] + ns[:1]))
            guard = ((n*e*w == 0) & (n*s*w == 0) if second
                     else (n*e*s == 0) & (e*s*w == 0))
            remove = (middle == 1) & (count >= 2) & (count <= 6) & (rises == 1) & guard
            if remove.any():
                middle[remove] = 0
                changed = True
        if not changed:
            return middle


def _components(mask):
    """Discard isolated sensor specks before thinning, preserving ink dots."""
    pixels = set(zip(*np.nonzero(mask)))
    clean = np.zeros_like(mask)
    while pixels:
        blob = [pixels.pop()]
        for y, x in blob:
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    other = y + dy, x + dx
                    if other in pixels:
                        pixels.remove(other)
                        blob.append(other)
        if len(blob) >= 5:
            yy, xx = zip(*blob)
            clean[yy, xx] = True
    return clean


def _fragments(skeleton) -> Strokes:
    # Use an undirected edge exactly once. Ignore a diagonal shortcut when
    # its two pixels already meet through a cardinal neighbour.
    pixels = {(int(x), int(y)) for y, x in zip(*np.nonzero(skeleton))}
    graph = {p: set() for p in pixels}
    for x, y in pixels:
        for dx, dy in ((1, 0), (0, 1), (1, 1), (-1, 1)):
            q = x + dx, y + dy
            if q not in pixels or (dx and dy and ((x+dx, y) in pixels or (x, y+dy) in pixels)):
                continue
            graph[x, y].add(q)
            graph[q].add((x, y))
    junctions = sorted(p for p in pixels if len(graph[p]) != 2)
    ends = set(junctions)
    lines = [[p] for p in junctions if not graph[p]]
    # Visit junctions first, then any unattached closed loops.
    for start in junctions + sorted(pixels - ends):
        while graph[start]:
            p = start
            line = [p]
            while graph[p]:
                q = min(graph[p])
                graph[p].remove(q)
                graph[q].remove(p)
                line.append(q)
                p = q
                if p in ends or p == start:
                    break
            lines.append(line)
    inset = _INSET * _SCALE + .5
    size = _BOX * _SCALE
    return tuple(tuple(((x+inset)/size, (y+inset)/size) for x, y in line) for line in lines)


@dataclass(frozen=True)
class PaperCell:
    number: int
    char: str
    labeled_crop: Image.Image
    fragments: Strokes
    near_edge: bool


def extract_cells(image: Image.Image, corners) -> list[PaperCell]:
    """Return *all* numbered rows for human review; blanks have no fragments."""
    page = rectify(image, corners)
    cells = []
    for i, char in enumerate(CHARACTERS):
        x, y = _cell_origin(i)
        crop = page.crop(tuple(k * _SCALE for k in (x-1, y-9, x+_BOX+1, y+_BOX+1)))
        inner = page.crop(tuple(k * _SCALE for k in
                                (x+_INSET, y+_INSET, x+_BOX-_INSET, y+_BOX-_INSET)))
        gray = np.asarray(inner, dtype=np.int16)
        background = np.asarray(inner.filter(ImageFilter.BoxBlur(10)), dtype=np.int16)
        mask = _components((background - gray > 18) & (gray < .86 * np.percentile(gray, 85)))
        edge = bool(mask[:2].any() or mask[-2:].any() or mask[:, :2].any() or mask[:, -2:].any())
        fragments = _fragments(_skeleton(mask)) if mask.any() else ()
        cells.append(PaperCell(i+1, char, crop, fragments, edge))
    return cells


def reviewed_references(cells: list[PaperCell], numbers) -> dict[str, Strokes]:
    """Select by printed slot number, preserving blanks and rejected-slot gaps."""
    selected = set(numbers)
    return {cell.char: cell.fragments for cell in cells if cell.number in selected and cell.fragments}
