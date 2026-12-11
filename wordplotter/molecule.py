"""Convert molecular diagrams to single-pen geometry for Tsuki Writer."""

import re
from math import ceil, dist, isfinite
from pathlib import Path
from xml.etree import ElementTree as ET

from .latin import latin_glyph
from .model import Point, VectorShape
from .svg_import import parse_svg


DEFAULT_SIZE_MM = 52.0
DEFAULT_REACTION_SIZE_MM = 106.0
MIN_SIZE_MM = 12.0
MAX_SIZE_MM = 150.0
_MAX_MOL_BYTES = 512 * 1024
_MAX_ATOMS = 150
_POINT = r"([-+\d.]+),([-+\d.]+)"
_WEDGE = re.compile(rf"M\s+{_POINT}\s+L\s+{_POINT}\s+L\s+{_POINT}\s+Z")


def _rdkit():
    try:
        from rdkit import Chem
        from rdkit.Chem import rdDepictor
        from rdkit.Chem.Draw import rdMolDraw2D
    except ImportError as error:
        raise ValueError("化学结构绘制需要 RDKit。安装项目依赖后重新打开月书。") from error
    return Chem, rdDepictor, rdMolDraw2D


def _polyline(root: ET.Element, points: tuple[Point, ...]) -> None:
    ET.SubElement(root, "polyline", points=" ".join(f"{x:.4f},{y:.4f}" for x, y in points))


def _label(root: ET.Element, source: ET.Element, style: dict[str, str]) -> None:
    left, baseline = float(source.attrib["x"]), float(source.attrib["y"])
    size = float(style["font-size"].removesuffix("px"))
    for index, char in enumerate("".join(source.itertext())):
        strokes = latin_glyph(char)
        if strokes is None:
            raise ValueError(f"化学结构图含有无法走笔的符号 {char!r}。")
        for stroke in strokes:
            _polyline(root, tuple((left + (index * .68 + x * .9) * size, baseline + (y - .75) * size)
                                  for x, y in stroke))


def _fill_wedge(root: ET.Element, path: str, mm_per_unit: float) -> None:
    wedge = _WEDGE.fullmatch(path.strip())
    if wedge is None:
        return
    x, y, ax, ay, bx, by = map(float, wedge.groups())
    length = dist((x, y), ((ax + bx) / 2, (ay + by) / 2))
    bands = max(2, ceil(length * mm_per_unit / .3))
    points = []
    for index in range(1, bands):
        t = index / bands
        cross = ((x + t * (ax - x), y + t * (ay - y)), (x + t * (bx - x), y + t * (by - y)))
        points.extend(cross if index % 2 else reversed(cross))
    _polyline(root, tuple(points))


def _scale(shape: VectorShape, factor: float) -> VectorShape:
    return VectorShape(shape.width_mm * factor, shape.height_mm * factor,
                       tuple(tuple((x * factor, y * factor) for x, y in stroke) for stroke in shape.strokes))


def _drawing(svg: str, size_mm: float | None) -> VectorShape:
    depiction = ET.fromstring(svg)
    view_box = depiction.attrib["viewBox"]
    _, _, width, height = map(float, view_box.split())
    mm_per_unit = .35 if size_mm is None else size_mm / max(width, height)
    paper = ET.Element("svg", viewBox=view_box, width=f"{width * mm_per_unit:.6f}mm",
                       height=f"{height * mm_per_unit:.6f}mm")
    for node in depiction:
        tag = node.tag.rsplit("}", 1)[-1]
        style = dict(part.split(":", 1) for part in node.get("style", "").split(";") if ":" in part)
        if tag == "text":
            _label(paper, node, style)
        elif tag == "path" and node.get("class"):
            path = node.attrib["d"]
            ET.SubElement(paper, "path", d=path)
            if node.get("class", "").startswith("bond-") and style.get("fill") == "#000000":
                _fill_wedge(paper, path, mm_per_unit)
        elif tag in {"line", "circle", "ellipse", "polygon", "polyline"}:
            paper.append(node)

    geometry = parse_svg(ET.tostring(paper, encoding="utf-8")).shape
    return geometry if size_mm is None else _scale(geometry, size_mm / max(geometry.width_mm, geometry.height_mm))


def _check_size(size_mm: float) -> None:
    if not isfinite(size_mm) or not MIN_SIZE_MM <= size_mm <= MAX_SIZE_MM:
        raise ValueError(f"结构图尺寸必须在 {MIN_SIZE_MM:g}–{MAX_SIZE_MM:g} mm 之间。")


def _smiles(chem, text: str):
    text = text.strip()
    if not text or len(text) > 4096 or any(char.isspace() for char in text):
        raise ValueError("请填写一行分子的 SMILES，最多 4096 个字符。")
    params = chem.SmilesParserParams()
    params.parseName = False
    params.allowCXSMILES = False
    return chem.MolFromSmiles(text, params)


def _render(molecule, depictor, drawing, size_mm: float | None) -> VectorShape:
    if not molecule.GetNumConformers() or molecule.GetConformer().Is3D():
        depictor.Compute2DCoords(molecule)
    drawer = drawing.MolDraw2DSVG(-1, -1, -1, -1, True)
    options = drawer.drawOptions()
    options.clearBackground = False
    options.useBWAtomPalette()
    drawer.DrawMolecule(molecule)
    drawer.FinishDrawing()
    return _drawing(drawer.GetDrawingText(), size_mm)


def molecule_shape(source: str | Path, size_mm: float = DEFAULT_SIZE_MM) -> VectorShape:
    """Read one SMILES string or one MOL file and build a plot-ready structure."""
    _check_size(size_mm)
    chem, depictor, drawing = _rdkit()
    if isinstance(source, Path):
        with source.open("rb") as stream:
            data = stream.read(_MAX_MOL_BYTES + 1)
        if len(data) > _MAX_MOL_BYTES:
            raise ValueError("MOL 文件超过 512 KiB。")
        if b"$$$$" in data.splitlines():
            raise ValueError("请保存为单分子的 MOL 文件后再导入。")
        molecule = chem.MolFromMolBlock(data.decode("utf-8-sig", errors="replace"), removeHs=False)
    else:
        molecule = _smiles(chem, source)
    if molecule is None or molecule.GetNumAtoms() == 0:
        raise ValueError("无法解析该结构。请检查 SMILES 或使用单分子的 MOL 文件。")
    if molecule.GetNumAtoms() > _MAX_ATOMS:
        raise ValueError(f"每张化学结构图最多支持 {_MAX_ATOMS} 个原子。")
    return _render(molecule, depictor, drawing, size_mm)


def _reaction_arrow(conditions: str, reversible: bool) -> VectorShape:
    size = 3.2
    glyphs = tuple(latin_glyph(char) for char in conditions)
    if any(strokes is None for strokes in glyphs):
        raise ValueError("反应条件可使用拉丁字母、数字和常见符号，例如 H+, Δ。")
    advance = 0.7 * size
    width = max(15.0, len(glyphs) * advance + 3)
    height = 8.0 if glyphs else 4.0
    center = height / 2
    end = center - 0.6 if reversible else center
    strokes = [((0, end), (width, end), (width - 2.2, end - 1.25))]
    if reversible:
        start = center + 0.6
        strokes.append(((width, start), (0, start), (2.2, start + 1.25)))
    else:
        strokes.append(((width, end), (width - 2.2, end + 1.25)))
    left = (width - len(glyphs) * advance) / 2
    for index, glyph in enumerate(glyphs):
        for stroke in glyph:
            strokes.append(tuple((left + index * advance + x * size, y * size) for x, y in stroke))
    return VectorShape(width, height, tuple(strokes))


def reaction_shape(source: str, size_mm: float = DEFAULT_REACTION_SIZE_MM, *,
                   conditions: str = "", reversible: bool = False) -> VectorShape:
    """Lay out supplied reactants and products on a single row at one bond scale."""
    _check_size(size_mm)
    if len(source) > 4096 or len(conditions) > 24 or source.count(">>") != 1:
        raise ValueError("请使用 反应物>>生成物，反应条件最多 24 个字符。")
    sides = [side.split(".") for side in source.split(">>")]
    if sum(map(len, sides)) > 12:
        raise ValueError("一幅反应图最多支持 12 个分子。")
    chem, depictor, drawing = _rdkit()
    molecules = [[_smiles(chem, text) for text in side] for side in sides]
    if any(molecule is None or molecule.GetNumAtoms() == 0 for side in molecules for molecule in side):
        raise ValueError("反应式中有无法解析的分子。")
    if sum(molecule.GetNumAtoms() for side in molecules for molecule in side) > _MAX_ATOMS:
        raise ValueError(f"一幅反应图最多支持 {_MAX_ATOMS} 个原子。")

    plus = VectorShape(3.6, 3.6, (((0, 1.8), (3.6, 1.8)), ((1.8, 0), (1.8, 3.6))))
    parts = []
    for index, side in enumerate(molecules):
        if index:
            parts.append(_reaction_arrow(conditions, reversible))
        for component, molecule in enumerate(side):
            if component:
                parts.append(plus)
            parts.append(_render(molecule, depictor, drawing, None))
    height = max(part.height_mm for part in parts)
    x = 0.0
    strokes = []
    for part in parts:
        y = (height - part.height_mm) / 2
        strokes.extend(tuple((x + dx, y + dy) for dx, dy in stroke) for stroke in part.strokes)
        x += part.width_mm + 2.2
    width = x - 2.2
    return _scale(VectorShape(width, height, tuple(strokes)), size_mm / max(width, height))
