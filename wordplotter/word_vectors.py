"""Extract local pen geometry from a WordprocessingML drawing."""

import math
import re
from xml.parsers import expat

from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.part import Part
from lxml.etree import _Element, iterwalk

from . import svg_import as svg
from .model import Point, VectorShape

__all__ = ["extract_word_drawing"]

_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/"
_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/"
_WORD_2010 = "http://schemas.microsoft.com/office/word/2010/"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{" + _DRAWING + "main}"
_WP = "{" + _DRAWING + "wordprocessingDrawing}"
_PIC = "{" + _DRAWING + "picture}"
_R = "{" + _OFFICE + "relationships}"
_WPS = "{" + _WORD_2010 + "wordprocessingShape}"
_WPG = "{" + _WORD_2010 + "wordprocessingGroup}"
_SVG_BLIP = "{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip"
_VML = "{urn:schemas-microsoft-com:vml}"
_GROUPS = {_WPG + "wgp", _WPG + "grpSp"}
_GROUP_PROPERTIES = {_WPG + "cNvPr", _WPG + "cNvGrpSpPr", _WPG + "grpSpPr", _A + "grpSpPr", _WPG + "extLst"}
_COMMAND_ARITY = {_A + "moveTo": 1, _A + "lnTo": 1, _A + "quadBezTo": 2,
                  _A + "cubicBezTo": 3, _A + "close": 0}
_FORMATS = {
    _DRAWING + "chart": "charts",
    "http://schemas.microsoft.com/office/drawing/2014/chartex": "charts",
    _DRAWING + "diagram": "SmartArt",
    "http://schemas.microsoft.com/office/drawing/2008/diagram": "SmartArt",
    "urn:schemas-microsoft-com:vml": "VML",
}

_EMU_PER_MM = 36_000
_MAX_XML_CHARS = 4 * 1024 * 1024
_MAX_ELEMENTS = 20_000
_MAX_DEPTH = 64
_MAX_POINTS = 200_000
_MAX_MM = 10_000
_MAX_INTEGER = 10 ** 12
_INTEGER = re.compile(r"[+-]?[0-9]{1,13}")


class _Limit(ValueError):
    """Abort the drawing when its shared extraction budget is exhausted."""


class _DrawingPen(svg._Pen):
    def check_budget(self, count: int):
        if self.point_count + count > _MAX_POINTS:
            raise _Limit(f"Word drawing exceeds the {_MAX_POINTS:,}-point geometry limit.")

    def add_mm(self, point: Point):
        if any(not math.isfinite(value) or abs(value) > _MAX_MM for value in point):
            raise _Limit(f"Word drawing exceeds the {_MAX_MM:,} mm coordinate limit.")
        super().add_mm(point)


def _check_xml(element: _Element):
    # Walk the existing tree without serializing it or materializing its children.
    depth = count = characters = 0
    for event, node in iterwalk(element, events=("start", "end", "comment", "pi")):
        if event == "end":
            depth -= 1
            continue
        if event == "start":
            depth += 1
        count += 1
        tag_size = len(node.tag) if isinstance(node.tag, str) else 0
        characters += tag_size * 2 + len(node.text or "") + len(node.tail or "")
        characters += sum(len(key) + len(value) for key, value in node.attrib.items())
        if count > _MAX_ELEMENTS or characters > _MAX_XML_CHARS or depth > _MAX_DEPTH:
            raise _Limit("Word drawing exceeds the XML size, element count or nesting depth limit.")


def _integer(value: str | None) -> int:
    if value is None or not _INTEGER.fullmatch(value):
        raise ValueError("Expected a bounded integer coordinate or angle")
    number = int(value)
    if abs(number) > _MAX_INTEGER:
        raise _Limit("Word drawing exceeds the source coordinate limit.")
    return number


def _pair(node: _Element | None, keys: tuple[str, str]) -> Point | None:
    if node is None:
        return None
    return _integer(node.get(keys[0])) / _EMU_PER_MM, _integer(node.get(keys[1])) / _EMU_PER_MM


def _extent(node: _Element | None) -> Point | None:
    size = _pair(node, ("cx", "cy"))
    if size is not None and min(size) < 0:
        raise ValueError("Negative DrawingML extent")
    if size is not None and max(size) > _MAX_MM:
        raise _Limit(f"Word drawing exceeds the {_MAX_MM:,} mm extent limit.")
    return size


def _scale(x: float, y: float) -> svg._Affine:
    return svg._Affine(a=x, d=y)


def _translate(x: float, y: float) -> svg._Affine:
    return svg._Affine(e=x, f=y)


def _frame(xfrm: _Element | None, fallback: Point | None) -> tuple[svg._Affine, Point | None]:
    if xfrm is None:
        return svg._Affine(), fallback
    size = _extent(xfrm.find(_A + "ext")) or fallback
    x, y = _pair(xfrm.find(_A + "off"), ("x", "y")) or (0, 0)
    rotation = _integer(xfrm.get("rot", "0")) % 21_600_000
    flips = tuple(-1 if xfrm.get(key) in {"1", "true"} else 1 for key in ("flipH", "flipV"))
    if rotation == 0 and flips == (1, 1):
        return _translate(x, y), size
    if size is None:
        raise ValueError("Missing extent for transformed DrawingML object")
    cx, cy = (value / 2 for value in size)
    if rotation % 5_400_000 == 0:
        cosine, sine = ((1, 0), (0, 1), (-1, 0), (0, -1))[rotation // 5_400_000]
    else:
        angle = math.radians(rotation / 60_000)
        cosine, sine = math.cos(angle), math.sin(angle)
    turn = svg._Affine(cosine, sine, -sine, cosine)
    return _translate(x + cx, y + cy) @ turn @ _scale(*flips) @ _translate(-cx, -cy), size


def _group_frame(xfrm: _Element | None, fallback: Point | None) -> svg._Affine:
    transform, size = _frame(xfrm, fallback)
    if xfrm is None:
        return transform
    child_offset = _pair(xfrm.find(_A + "chOff"), ("x", "y")) or (0, 0)
    child_extent = _extent(xfrm.find(_A + "chExt"))
    # Map child coordinates to the group's unrotated box before flipping and rotating it.
    if size is not None and child_extent is not None:
        scales = []
        for outer, inner in zip(size, child_extent):
            if inner == 0 and outer != 0:
                raise ValueError("Zero DrawingML group child extent on a nonzero axis")
            scales.append(outer / inner if inner else 1)
        transform = transform @ _scale(*scales)
    return transform @ _translate(*(-value for value in child_offset))


def _preset(pen: _DrawingPen, geometry: _Element, size: Point):
    width, height = size
    name = geometry.get("prst")
    if name == "rect" and min(size) > 0:
        svg._rect(pen, 0, 0, width, height, 0, 0)
    elif name in {"line", "lineInv", "straightConnector1"}:
        pen.line((0, height if name == "lineInv" else 0))
        pen.line((width, 0 if name == "lineInv" else height))
    elif name == "ellipse" and min(size) > 0:
        rx, ry = width / 2, height / 2
        pen.line((width, ry))
        pen.ellipse_arc((rx, ry), (rx, 0), (0, ry), 0, math.tau, (width, ry))
    elif name in {"triangle", "rtTriangle"} and min(size) > 0:
        tip = 0 if name == "rtTriangle" else width / 2
        for guide in geometry.iterfind(_A + "avLst/" + _A + "gd"):
            if name == "triangle" and guide.get("name") == "adj":
                operator, _, value = guide.get("fmla", "").partition(" ")
                if operator != "val":
                    raise ValueError("Unsupported DrawingML triangle adjustment")
                tip = width * min(100_000, max(0, _integer(value.strip()))) / 100_000
        for point in ((tip, 0), (width, height), (0, height), (tip, 0)):
            pen.line(point)
    else:
        raise ValueError(f"Unsupported or degenerate DrawingML preset {str(name)[:60]!r}")
    pen.finish()


def _path_point(node: _Element) -> Point:
    x, y = node.get("x"), node.get("y")
    if any(value and not _INTEGER.fullmatch(value) for value in (x, y)):
        raise ValueError("Unsupported DrawingML custom path coordinate or guide reference")
    return _integer(x), _integer(y)


def _custom_path(pen: _DrawingPen, path: _Element, size: Point, transform: svg._Affine):
    scales = []
    for key, extent in zip(("w", "h"), size):
        basis = _integer(path.get(key, "0"))
        if basis < 0:
            raise ValueError("Negative DrawingML custom path extent")
        scales.append(extent / basis if basis else 1 / _EMU_PER_MM)
    pen.transform = transform @ _scale(*scales)
    current = start = None
    for command in path.iterchildren(tag="*"):
        arity = _COMMAND_ARITY.get(command.tag)
        if arity is None:
            raise ValueError(f"Unsupported DrawingML custom path command {command.tag.rsplit('}', 1)[-1][:60]!r}")
        points = list(command.iterchildren(tag="*"))
        if len(points) != arity or any(point.tag != _A + "pt" for point in points):
            raise ValueError("Malformed DrawingML custom path command")
        coordinates = tuple(map(_path_point, points))
        if command.tag == _A + "moveTo":
            pen.finish()
            current = start = coordinates[0]
            pen.line(current)
            continue
        if current is None:
            raise ValueError("DrawingML custom path must start with moveTo")
        if command.tag == _A + "close":
            pen.line(start)
            pen.finish()
            current = start
            continue
        if not pen.points:
            pen.line(current)
        if arity == 1:
            pen.line(coordinates[0])
        else:
            pen.bezier(current, *coordinates)
        current = coordinates[-1]
    pen.finish()


def _svg_viewport(attrs: dict[str, str]) -> Point:
    # Match the intrinsic viewport inference in svg_import._view_box. With no
    # intrinsic size or viewBox, use the SVG default replaced-element size.
    sizes = []
    for key in ("width", "height"):
        try:
            sizes.append(svg._length(attrs[key]) if key in attrs else None)
        except svg._UnsupportedValue:
            sizes.append(None)
    width, height = sizes
    if "viewBox" in attrs:
        numbers = svg._Numbers(attrs["viewBox"])
        _, _, box_width, box_height = (numbers.number(comma=index > 0) for index in range(4))
        if width is None and height is None:
            return box_width, box_height
        if width is None:
            width = box_width * height / box_height
        if height is None:
            height = box_height * width / box_width
    return width if width is not None else 300, height if height is not None else 150


class _EmbeddedSvgReader(svg._SvgReader):
    def __init__(self, pen: _DrawingPen, transform: svg._Affine, size: Point | None):
        super().__init__()
        self.pen = pen
        self.transform = transform
        self.size = size

    def start(self, name: str, attrs: dict[str, str]):
        is_root = not self.stack
        super().start(name, attrs)
        if is_root and self.stack[-1] is not None:
            transform = self.transform
            if self.size is not None:
                svg_width, svg_height = (value * svg._MM_PER_PX for value in _svg_viewport(attrs))
                if any(not math.isfinite(value) or value <= 0 for value in (svg_width, svg_height)):
                    raise ValueError("Embedded SVG viewport is out of range")
                width, height = self.size
                transform = transform @ _scale(width / svg_width, height / svg_height)
            self.stack[-1] = transform @ self.stack[-1]

    def parse(self, data: bytes):
        # Use the same XML guards and geometry reader as the standalone SVG importer.
        parser = expat.ParserCreate(namespace_separator=svg._NS_SEPARATOR)
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        parser.StartNamespaceDeclHandler = svg._check_namespace
        parser.StartDoctypeDeclHandler = svg._reject_xml_construct
        parser.EntityDeclHandler = svg._reject_xml_construct
        parser.ExternalEntityRefHandler = svg._reject_xml_construct
        parser.ProcessingInstructionHandler = svg._reject_xml_construct
        try:
            parser.Parse(data, True)
        except (expat.ExpatError, LookupError) as error:
            raise ValueError(f"Invalid SVG XML ({error})") from error


class _DrawingReader:
    def __init__(self, part: Part):
        self.part = part
        self.pen = _DrawingPen()
        self.warnings: dict[str, None] = {}
        self.svg_bytes = 0

    def warn(self, message: str):
        self.warnings.setdefault(message, None)

    def skip_geometry(self, first_stroke: int, message: str):
        del self.pen.strokes[first_stroke:]
        self.pen.points.clear()
        self.warn(message)

    def svg_picture(self, node: _Element, transform: svg._Affine, size: Point | None):
        rid = node.get(_R + "embed")
        if node.get(_R + "link") is not None:
            self.warn("External Word SVG links were skipped.")
        if not rid:
            if node.get(_R + "link") is None:
                self.warn("Word SVG is missing its embedded relationship.")
            return
        rel = self.part.rels.get(rid)
        if rel is None:
            self.warn("Word SVG embedded relationship is missing from the package.")
            return
        if rel.is_external:
            self.warn("External Word SVG relationships were skipped.")
            return
        if rel.reltype != RT.IMAGE:
            self.warn("Word SVG relationship does not target an image part.")
            return
        data = rel.target_part.blob
        if not isinstance(data, bytes):
            raise ValueError("Missing embedded SVG bytes")
        self.svg_bytes += len(data)
        if self.svg_bytes > svg._MAX_BYTES:
            raise _Limit("Embedded Word SVGs exceed the 4 MiB size limit for a drawing.")
        if size is not None and min(size) <= 0:
            raise ValueError("Embedded Word SVG has a nonpositive picture extent")
        reader = _EmbeddedSvgReader(self.pen, transform, size)
        first_stroke = len(self.pen.strokes)
        reader.parse(data)
        for warning in reader.warnings:
            self.warn(warning)
        if len(self.pen.strokes) == first_stroke:
            self.warn("Embedded Word SVG contains no plottable geometry.")

    def image_format(self, node: _Element) -> str:
        """Classify a package image without reading its blob or an external target."""
        rid = node.get(_R + "embed") or node.get(_R + "id")
        rel = self.part.rels.get(rid)
        if node.get(_R + "link") is not None or (rel is not None and rel.is_external):
            return "external images"
        if rel is not None and rel.reltype == RT.IMAGE:
            target = rel.target_part
            suffix = str(target.partname).rsplit(".", 1)[-1].lower()
            subtype = target.content_type.lower().rsplit("/", 1)[-1].removeprefix("x-")
            if suffix in {"emf", "wmf"} or subtype in {"emf", "wmf"}:
                return "EMF/WMF images"
        return "raster or unrecognized images"

    def picture(self, node: _Element, parent: svg._Affine, fallback: Point | None):
        fill = node.find(_PIC + "blipFill")
        blip = fill.find(_A + "blip") if fill is not None else None
        if blip is None:
            raise ValueError("Missing DrawingML picture image reference")
        svg_blip = blip.find(f"{_A}extLst/{_A}ext/{_SVG_BLIP}")
        if svg_blip is None:
            self.warn(f"Unsupported Word drawing format ({self.image_format(blip)}) was skipped.")
            return
        crop = fill.find(_A + "srcRect")
        if crop is not None and any(_integer(crop.get(edge, "0")) for edge in ("l", "t", "r", "b")):
            self.warn("Cropped Word SVG pictures are unsupported and were skipped.")
            return
        transform, size = _frame(node.find(f"{_PIC}spPr/{_A}xfrm"), fallback)
        self.svg_picture(svg_blip, parent @ transform, size)

    def shape(self, node: _Element, parent: svg._Affine, fallback: Point | None):
        if node.find(_WPS + "txbx") is not None or node.find(_WPS + "linkedTxbx") is not None:
            self.warn("Text inside a Word drawing was skipped.")
        properties = node.find(_WPS + "spPr")
        if properties is None:
            properties = node.find(_A + "spPr")
        if properties is None:
            raise ValueError("Missing DrawingML shape properties")
        transform, size = _frame(properties.find(_A + "xfrm"), fallback)
        if size is None:
            raise ValueError("Missing DrawingML shape extent")
        transform = parent @ transform
        custom = properties.find(_A + "custGeom")
        preset = properties.find(_A + "prstGeom")
        if custom is not None:
            for path in custom.iterfind(f"{_A}pathLst/{_A}path"):
                first_stroke = len(self.pen.strokes)
                try:
                    _custom_path(self.pen, path, size, transform)
                except _Limit:
                    raise
                except ValueError as error:
                    self.skip_geometry(first_stroke, f"Word custom path was skipped ({error}).")
        elif preset is not None:
            self.pen.transform = transform
            _preset(self.pen, preset, size)
        else:
            raise ValueError("Missing DrawingML preset or custom geometry")

    def graphic(self, node: _Element, parent: svg._Affine, fallback: Point | None):
        first_stroke = len(self.pen.strokes)
        try:
            self._graphic(node, parent, fallback)
        except _Limit:
            raise
        except ValueError as error:
            self.skip_geometry(first_stroke, f"Word drawing object was skipped ({error}).")

    def _graphic(self, node: _Element, parent: svg._Affine, fallback: Point | None):
        tag = node.tag
        if tag in {_WP + "inline", _WP + "anchor"}:
            container = node.find(f"{_A}graphic/{_A}graphicData")
            if container is None:
                raise ValueError("Missing Word DrawingML graphic data")
            self.graphic(container, parent, _extent(node.find(_WP + "extent")))
        elif tag == _A + "graphicData":
            name = _FORMATS.get(node.get("uri"))
            if name:
                self.warn(f"Unsupported Word drawing format ({name}) was skipped.")
                return
            for child in node.iterchildren(tag="*"):
                self.graphic(child, parent, fallback)
        elif tag in _GROUPS:
            properties = node.find(_WPG + "grpSpPr")
            if properties is None:
                properties = node.find(_A + "grpSpPr")
            xfrm = properties.find(_A + "xfrm") if properties is not None else None
            transform = parent @ _group_frame(xfrm, fallback)
            for child in node.iterchildren(tag="*"):
                if child.tag not in _GROUP_PROPERTIES:
                    self.graphic(child, transform, None)
        elif tag == _WPS + "wsp":
            self.shape(node, parent, fallback)
        elif tag == _PIC + "pic":
            self.picture(node, parent, fallback)
        elif tag == _SVG_BLIP:
            self.svg_picture(node, parent, fallback)
        elif tag == _WPG + "graphicFrame":
            data = node.find(f"{_A}graphic/{_A}graphicData")
            uri = data.get("uri") if data is not None else None
            name = _FORMATS.get(uri, "grouped graphic frame")
            self.warn(f"Unsupported Word drawing format ({name}) was skipped.")
        else:
            namespace = tag.partition("}")[0].lstrip("{")
            name = _FORMATS.get(namespace, "unrecognized DrawingML object")
            self.warn(f"Unsupported Word drawing format ({name}) was skipped.")


def extract_word_drawing(element: _Element, part: Part) -> tuple[VectorShape | None, tuple[str, ...]]:
    """Read one w:drawing or w:pict using the owning python-docx part's relationships.

    The returned shape uses y-down millimetres with tight, zero-origin stroke
    bounds. Group offsets, rotation and flips are local. Word page anchors and
    text flow are left to the caller. Unsupported members can produce warnings
    alongside a valid shape. A fatal limit or a drawing with no strokes returns
    None and warnings. The reader only accesses internal SVG image bytes.

    DrawingML is treated as pen outlines. Paint, effects and embedded text are
    omitted. The custom path subset accepts numeric coordinates and straight or
    quadratic/cubic Bézier segments. An unsupported path is skipped as a unit.
    Cropped SVG pictures are skipped because plot strokes would need clipping.
    """
    if element.tag not in {_W + "drawing", _W + "pict"}:
        return None, ("Expected a Word w:drawing or w:pict element.",)
    reader = _DrawingReader(part)
    try:
        _check_xml(element)
        if element.tag == _W + "pict":
            reader.warn("Unsupported Word drawing format (legacy VML) was skipped.")
            for image in element.iter(_VML + "imagedata"):
                if reader.image_format(image) == "EMF/WMF images":
                    reader.warn("Unsupported Word drawing format (EMF/WMF images) was skipped.")
        else:
            for child in element.iterchildren(tag="*"):
                reader.graphic(child, svg._Affine(), None)
    except _Limit as error:
        reader.warn(str(error))
        return None, tuple(reader.warnings)
    if not reader.pen.strokes:
        if not reader.warnings:
            reader.warn("Word drawing contains no plottable geometry.")
        return None, tuple(reader.warnings)
    return reader.pen.shape(), tuple(reader.warnings)
