"""Read a bounded subset of SVG geometry as millimetre pen strokes."""

import math
import re
from dataclasses import dataclass
from pathlib import Path
from xml.parsers import expat

from .model import Point, Stroke, VectorShape

__all__ = ["SvgImportResult", "import_svg"]

_MAX_BYTES = 4 * 1024 * 1024
_MAX_ELEMENTS = 20_000
_MAX_DEPTH = 64
_MAX_POINTS = 200_000
_MAX_MAGNITUDE = 1e9
_TOLERANCE_MM = 0.05
_SVG_NS = "http://www.w3.org/2000/svg"
_NS_SEPARATOR = "\x1f"
_MM_PER_PX = 25.4 / 96
_UNIT_PX = {"": 1, "px": 1, "mm": 1 / _MM_PER_PX, "cm": 10 / _MM_PER_PX,
            "in": 96, "pt": 96 / 72, "pc": 16}
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
_LENGTH = re.compile(rf"({_NUMBER.pattern})([a-zA-Z%]*)")
_TRANSFORM_NAME = re.compile(r"[A-Za-z]+\s*\(")
_WHITESPACE = " \t\r\n"
_GEOMETRY = {
    "line": "x1 y1 x2 y2", "rect": "x y width height rx ry", "circle": "cx cy r",
    "ellipse": "cx cy rx ry", "polyline": "points", "polygon": "points", "path": "d",
}
_ROOT_ATTRIBUTES = "width height viewBox preserveAspectRatio"
_METADATA = {"title", "desc", "metadata"}
_OMITTED = {
    "defs": "SVG definitions were skipped.",
    "image": "SVG bitmap/image elements were skipped.",
    "text": "SVG text elements were skipped.",
    "use": "SVG use references were skipped.",
}
_REFERENCE_ATTRIBUTES = {"href", "src", "base"}
_PLAIN_PRESENTATION = {
    "fill": re.compile(r"none"),
    "stroke": re.compile(r"[a-zA-Z]+|\#[0-9a-fA-F]{3,8}|(?:rgba?|hsla?)\([0-9eE+.,%/\s-]+\)"),
    "stroke-width": re.compile(_NUMBER.pattern + r"(?:mm|cm|in|pt|pc|px|%)?"),
    "stroke-linecap": re.compile(r"butt|round|square"),
    "stroke-linejoin": re.compile(r"arcs|bevel|miter|miter-clip|round"),
    "display": re.compile(r"inline|block"),
    "visibility": re.compile(r"visible"),
}
_PATH_ARITY = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7}


@dataclass(frozen=True)
class SvgImportResult:
    shape: VectorShape
    warnings: tuple[str, ...]


class _UnsupportedValue(ValueError):
    pass


def _bounded(value: float) -> float:
    if not math.isfinite(value) or abs(value) > _MAX_MAGNITUDE:
        raise ValueError("SVG numeric value or transformed coordinate is out of range")
    return value


class _Numbers:
    """Read SVG numbers without losing the individual flags in a compact arc."""

    def __init__(self, source: str):
        self.source = source
        self.position = 0

    def peek(self) -> str:
        while self.position < len(self.source) and self.source[self.position] in _WHITESPACE:
            self.position += 1
        return self.source[self.position:self.position + 1]

    def field(self, comma: bool) -> str:
        char = self.peek()
        if comma and char == ",":
            self.position += 1
            char = self.peek()
        return char

    def number(self, comma: bool = True) -> float:
        self.field(comma)
        match = _NUMBER.match(self.source, self.position)
        if not match:
            raise ValueError(f"Expected an SVG number at character {self.position + 1}")
        self.position = match.end()
        return _bounded(float(match[0]))

    def flag(self) -> bool:
        char = self.field(True)
        if char not in ("0", "1"):
            raise ValueError(f"Expected an SVG arc flag at character {self.position + 1}")
        self.position += 1
        return char == "1"


def _length(source: str) -> float:
    match = _LENGTH.fullmatch(source.strip())
    if not match:
        raise ValueError("Invalid SVG length")
    number, unit = match.groups()
    if unit not in _UNIT_PX:
        raise _UnsupportedValue("Unsupported SVG length unit")
    return _bounded(_bounded(float(number)) * _UNIT_PX[unit])


@dataclass(frozen=True)
class _Affine:
    a: float = 1
    b: float = 0
    c: float = 0
    d: float = 1
    e: float = 0
    f: float = 0

    def __matmul__(self, inner: "_Affine") -> "_Affine":
        return _Affine(*map(_bounded, (
            self.a * inner.a + self.c * inner.b, self.b * inner.a + self.d * inner.b,
            self.a * inner.c + self.c * inner.d, self.b * inner.c + self.d * inner.d,
            self.a * inner.e + self.c * inner.f + self.e, self.b * inner.e + self.d * inner.f + self.f,
        )))

    def vector(self, point: Point) -> Point:
        x, y = point
        return self.a * x + self.c * y, self.b * x + self.d * y

    def point(self, point: Point) -> Point:
        x, y = self.vector(point)
        return _bounded(x + self.e), _bounded(y + self.f)


def _transform(source: str) -> _Affine:
    numbers = _Numbers(source)
    result = _Affine()
    count = 0
    while numbers.peek():
        if count and numbers.peek() == ",":
            numbers.position += 1
            numbers.peek()
        match = _TRANSFORM_NAME.match(source, numbers.position)
        if not match:
            raise ValueError("Invalid SVG transform list")
        name = match[0][:-1].strip()
        numbers.position = match.end()
        values = []
        while numbers.peek() != ")":
            if len(values) == 6:
                raise ValueError("Too many SVG transform arguments")
            values.append(numbers.number(comma=bool(values)))
        numbers.position += 1
        result = result @ _transform_function(name, values)
        count += 1
        if count > 256:
            raise ValueError("SVG transform list exceeds 256 functions")
    return result


def _transform_function(name: str, values: list[float]) -> _Affine:
    if name == "matrix" and len(values) == 6:
        return _Affine(*values)
    if name == "translate" and len(values) in (1, 2):
        return _Affine(e=values[0], f=values[1] if len(values) == 2 else 0)
    if name == "scale" and len(values) in (1, 2):
        return _Affine(a=values[0], d=values[-1])
    if name == "rotate" and len(values) in (1, 3):
        angle = math.radians(values[0] % 360)
        cosine, sine = math.cos(angle), math.sin(angle)
        rotation = _Affine(cosine, sine, -sine, cosine)
        if len(values) == 1:
            return rotation
        _, x, y = values
        return _Affine(e=x, f=y) @ rotation @ _Affine(e=-x, f=-y)
    if name in ("skewX", "skewY") and len(values) == 1:
        tangent = _bounded(math.tan(math.radians(values[0] % 180)))
        return _Affine(c=tangent) if name == "skewX" else _Affine(b=tangent)
    if name in {"matrix", "translate", "scale", "rotate", "skewX", "skewY"}:
        raise ValueError("Invalid SVG transform arguments")
    raise _UnsupportedValue("Unsupported SVG transform function")


def _view_box(attrs: dict[str, str], warn) -> _Affine:
    sizes = []
    for key in ("width", "height"):
        try:
            size = _length(attrs[key]) if key in attrs else None
        except _UnsupportedValue:
            warn("Unsupported SVG viewport length units were ignored.")
            size = None
        if size is not None and size <= 0:
            raise ValueError("SVG viewport dimensions must be positive")
        sizes.append(size)

    if "viewBox" not in attrs:
        return _Affine()
    numbers = _Numbers(attrs["viewBox"])
    x, y, width, height = (numbers.number(comma=index > 0) for index in range(4))
    if width <= 0 or height <= 0 or numbers.peek():
        raise ValueError("Invalid SVG viewBox")
    viewport_width, viewport_height = sizes
    if viewport_width is None and viewport_height is None:
        viewport_width, viewport_height = width, height
    elif viewport_width is None:
        viewport_width = width * (viewport_height / height)
    elif viewport_height is None:
        viewport_height = height * (viewport_width / width)
    scale_x = _bounded(viewport_width / width)
    scale_y = _bounded(viewport_height / height)
    aspect = attrs.get("preserveAspectRatio", "xMidYMid meet").split()
    if aspect[:1] == ["defer"]:
        aspect = aspect[1:]
    if not aspect or len(aspect) > 2 or (len(aspect) == 2 and aspect[1] not in ("meet", "slice")):
        raise ValueError("Invalid SVG preserveAspectRatio")
    if aspect[0] == "none":
        return _Affine(a=scale_x, d=scale_y, e=-x * scale_x, f=-y * scale_y)
    align = re.fullmatch(r"x(Min|Mid|Max)Y(Min|Mid|Max)", aspect[0])
    if align is None:
        raise ValueError("Invalid SVG preserveAspectRatio alignment")
    scale = max(scale_x, scale_y) if aspect[1:] == ["slice"] else min(scale_x, scale_y)
    alignment = {"Min": 0, "Mid": 0.5, "Max": 1}
    offset_x = (viewport_width - width * scale) * alignment[align[1]]
    offset_y = (viewport_height - height * scale) * alignment[align[2]]
    return _Affine(a=scale, d=scale, e=offset_x - x * scale, f=offset_y - y * scale)


def _chord_distance(point: Point, start: Point, end: Point) -> float:
    dx, dy = end[0] - start[0], end[1] - start[1]
    px, py = point[0] - start[0], point[1] - start[1]
    length = math.hypot(dx, dy)
    if not length:
        return math.hypot(px, py)
    ux, uy = dx / length, dy / length
    projection = min(length, max(0, px * ux + py * uy))
    return math.hypot(px - projection * ux, py - projection * uy)


class _Pen:
    def __init__(self):
        self.transform = _Affine()
        self.strokes: list[Stroke] = []
        self.points: list[Point] = []
        self.point_count = 0

    def finish(self):
        if len(self.points) >= 2:
            self.strokes.append(tuple(self.points))
        self.points.clear()

    def check_budget(self, count: int):
        if self.point_count + count > _MAX_POINTS:
            raise ValueError(f"SVG geometry exceeds the {_MAX_POINTS:,}-point limit")

    def add_mm(self, point: Point):
        self.check_budget(1)
        self.point_count += 1
        if not self.points or self.points[-1] != point:
            self.points.append(point)

    def line(self, point: Point):
        self.add_mm(self.transform.point(point))

    def bezier(self, *points: Point):
        pending = [(tuple(map(self.transform.point, points)), 0)]
        while pending:
            controls, depth = pending.pop()
            first, last = controls[0], controls[-1]
            if all(_chord_distance(point, first, last) <= _TOLERANCE_MM for point in controls[1:-1]):
                self.add_mm(last)
                continue
            if depth == 24:
                raise ValueError("SVG curve exceeds the flattening subdivision limit")
            left, right = [first], [last]
            while len(controls) > 1:
                controls = tuple(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                                 for a, b in zip(controls, controls[1:]))
                left.append(controls[0])
                right.append(controls[-1])
            pending.append((tuple(reversed(right)), depth + 1))
            pending.append((tuple(left), depth + 1))

    def ellipse_arc(self, center: Point, u: Point, v: Point, start: float, sweep: float, end: Point):
        cx, cy = self.transform.point(center)
        ux, uy = self.transform.vector(u)
        vx, vy = self.transform.vector(v)
        # Bound the second derivative in mm to bound the linear interpolation error.
        radius_bound = _bounded(math.hypot(ux, uy, vx, vy))
        by_angle = math.ceil(abs(sweep) / (math.pi / 4))
        by_error = math.ceil(abs(sweep) * math.sqrt(radius_bound / (8 * _TOLERANCE_MM)))
        segments = max(1, by_angle, by_error)
        if abs(sweep) == math.tau:
            segments = (segments + 3) // 4 * 4
        self.check_budget(segments)
        for index in range(1, segments):
            angle = start + sweep * index / segments
            cosine, sine = math.cos(angle), math.sin(angle)
            self.add_mm((_bounded(cx + ux * cosine + vx * sine), _bounded(cy + uy * cosine + vy * sine)))
        self.line(end)

    def arc(self, first: Point, rx: float, ry: float, rotation: float,
            large: bool, forward: bool, end: Point):
        rx, ry = abs(rx), abs(ry)
        if first == end or not rx or not ry:
            self.line(end)
            return
        # Convert endpoint parameterization to the centre and axes of the ellipse.
        angle = math.radians(rotation % 360)
        cosine, sine = math.cos(angle), math.sin(angle)
        dx, dy = (first[0] - end[0]) / 2, (first[1] - end[1]) / 2
        x, y = cosine * dx + sine * dy, -sine * dx + cosine * dy
        scale = math.hypot(x / rx, y / ry)
        if scale > 1:
            rx, ry = _bounded(rx * scale), _bounded(ry * scale)
        nx, ny = x / rx, y / ry
        distance = math.hypot(nx, ny)
        if not distance:
            self.line(end)
            return
        side = -1 if large == forward else 1
        offset = side * math.sqrt(max(0, (1 - distance) * (1 + distance)))
        ox, oy = offset * (ny / distance), -offset * (nx / distance)
        cx, cy = rx * ox, ry * oy
        center = (cosine * cx - sine * cy + (first[0] + end[0]) / 2,
                  sine * cx + cosine * cy + (first[1] + end[1]) / 2)
        start_angle = math.atan2(ny - oy, nx - ox)
        end_angle = math.atan2(-ny - oy, -nx - ox)
        sweep = (end_angle - start_angle) % math.tau if forward else -((start_angle - end_angle) % math.tau)
        if not sweep and large:
            sweep = math.tau if forward else -math.tau
        self.ellipse_arc(center, (rx * cosine, rx * sine), (-ry * sine, ry * cosine), start_angle, sweep, end)

    def shape(self) -> VectorShape:
        if not self.strokes:
            raise ValueError("SVG contains no plottable geometry")
        left = min(x for stroke in self.strokes for x, _ in stroke)
        top = min(y for stroke in self.strokes for _, y in stroke)
        right = max(x for stroke in self.strokes for x, _ in stroke)
        bottom = max(y for stroke in self.strokes for _, y in stroke)
        strokes = tuple(tuple((x - left, y - top) for x, y in stroke) for stroke in self.strokes)
        return VectorShape(right - left, bottom - top, strokes)


def _path(pen: _Pen, source: str):
    numbers = _Numbers(source)
    current = start = (0.0, 0.0)
    command = previous = ""
    last_control = None
    while char := numbers.peek():
        explicit = char.isalpha()
        if explicit:
            command = char
            numbers.position += 1
        verb = command.upper()
        if not previous and verb != "M":
            raise ValueError("SVG path must start with a move")
        if verb == "Z" and explicit:
            if pen.points:
                pen.line(start)
                pen.finish()
            current = start
            command = ""
        elif verb in _PATH_ARITY:
            values = [numbers.flag() if verb == "A" and index in (3, 4)
                      else numbers.number(comma=not explicit or index > 0)
                      for index in range(_PATH_ARITY[verb])]
            origin = current if command.islower() else (0.0, 0.0)
            endpoint = _path_endpoint(verb, values, current, origin)
            if verb == "M":
                pen.finish()
                pen.line(endpoint)
                start = endpoint
                command = "l" if command.islower() else "L"
            else:
                if not pen.points:
                    pen.line(current)
                if verb in ("C", "S", "Q", "T"):
                    last_control = _path_curve(pen, verb, previous, values, current, endpoint, origin, last_control)
                elif verb == "A":
                    pen.arc(current, *values[:5], endpoint)
                else:
                    pen.line(endpoint)
            current = endpoint
        else:
            raise ValueError(f"Invalid SVG path command at character {numbers.position + 1 - explicit}")
        previous = verb


def _path_endpoint(verb: str, values: list[float], current: Point, origin: Point) -> Point:
    if verb == "H":
        return values[0] + origin[0], current[1]
    if verb == "V":
        return current[0], values[0] + origin[1]
    return values[-2] + origin[0], values[-1] + origin[1]


def _path_curve(pen: _Pen, verb: str, previous: str, values: list[float], current: Point,
                endpoint: Point, origin: Point, last_control: Point | None) -> Point:
    controls = [(values[index] + origin[0], values[index + 1] + origin[1])
                for index in range(0, len(values) - 2, 2)]
    if verb in ("S", "T"):
        compatible = ("C", "S") if verb == "S" else ("Q", "T")
        reflected = current
        if last_control is not None and previous in compatible:
            reflected = 2 * current[0] - last_control[0], 2 * current[1] - last_control[1]
        controls.insert(0, reflected)
    pen.bezier(current, *controls, endpoint)
    return controls[-1]


def _rect(pen: _Pen, x: float, y: float, width: float, height: float, rx: float, ry: float):
    if width <= 0 or height <= 0:
        return
    right, bottom = x + width, y + height
    rx, ry = min(rx, width / 2), min(ry, height / 2)
    if rx <= 0 or ry <= 0:
        for point in ((x, y), (right, y), (right, bottom), (x, bottom), (x, y)):
            pen.line(point)
        return
    pen.line((x + rx, y))
    corners = (
        ((right - rx, y), (right - rx, y + ry), -math.pi / 2, (right, y + ry)),
        ((right, bottom - ry), (right - rx, bottom - ry), 0, (right - rx, bottom)),
        ((x + rx, bottom), (x + rx, bottom - ry), math.pi / 2, (x, bottom - ry)),
        ((x, y + ry), (x + rx, y + ry), math.pi, (x + rx, y)),
    )
    for start, center, angle, end in corners:
        pen.line(start)
        pen.ellipse_arc(center, (rx, 0), (0, ry), angle, math.pi / 2, end)


def _geometry(pen: _Pen, tag: str, attrs: dict[str, str]):
    if tag == "path":
        _path(pen, attrs.get("d", ""))
    elif tag in ("polygon", "polyline"):
        numbers = _Numbers(attrs.get("points", ""))
        first = None
        while numbers.peek():
            point = numbers.number(comma=first is not None), numbers.number()
            if first is None:
                first = point
            pen.line(point)
        if tag == "polygon" and first is not None:
            pen.line(first)
    else:
        lengths = {name: _length(attrs[name]) for name in _GEOMETRY[tag].split() if name in attrs}
        if any(lengths.get(name, 0) < 0 for name in ("width", "height", "r", "rx", "ry")):
            raise ValueError("SVG shape dimensions and radii must be nonnegative")
        if tag == "line":
            pen.line((lengths.get("x1", 0), lengths.get("y1", 0)))
            pen.line((lengths.get("x2", 0), lengths.get("y2", 0)))
        elif tag == "rect":
            rx = lengths.get("rx", lengths.get("ry", 0))
            ry = lengths.get("ry", rx)
            _rect(pen, lengths.get("x", 0), lengths.get("y", 0), lengths.get("width", 0),
                  lengths.get("height", 0), rx, ry)
        else:
            cx, cy = lengths.get("cx", 0), lengths.get("cy", 0)
            rx = lengths.get("r", 0) if tag == "circle" else lengths.get("rx", lengths.get("ry", 0))
            ry = rx if tag == "circle" else lengths.get("ry", rx)
            if rx > 0 and ry > 0:
                endpoint = (cx + rx, cy)
                pen.line(endpoint)
                pen.ellipse_arc((cx, cy), (rx, 0), (0, ry), 0, math.tau, endpoint)
    pen.finish()


def _local(name: str) -> str:
    return name.rsplit(_NS_SEPARATOR, 1)[-1]


def _ignored_attribute(name: str, value: str, allowed: set[str]) -> bool:
    if name in allowed or _local(name).casefold() in _REFERENCE_ATTRIBUTES:
        return False
    presentation = _PLAIN_PRESENTATION.get(name)
    return presentation is None or presentation.fullmatch(value.strip()) is None


class _SvgReader:
    def __init__(self):
        self.pen = _Pen()
        self.warnings: dict[str, None] = {}
        self.elements = 0
        self.stack: list[_Affine | None] = []

    def warn(self, message: str):
        self.warnings.setdefault(message)

    def start(self, name: str, attrs: dict[str, str]):
        self.elements += 1
        if self.elements > _MAX_ELEMENTS or len(self.stack) >= _MAX_DEPTH:
            raise ValueError("SVG exceeds the element count or nesting depth limit")
        tag = _local(name)
        if tag.casefold() == "script" or any(_local(key).casefold().startswith("on") for key in attrs):
            raise ValueError("SVG scripts and event handlers are prohibited")
        if any(_local(key).casefold() in _REFERENCE_ATTRIBUTES for key in attrs):
            self.warn("SVG reference attributes were skipped.")

        namespace = name.rpartition(_NS_SEPARATOR)[0]
        root = not self.stack
        parent = _Affine(a=_MM_PER_PX, d=_MM_PER_PX) if root else self.stack[-1]
        if root and (tag != "svg" or namespace not in ("", _SVG_NS)):
            raise ValueError("Expected an SVG root element")
        self.stack.append(None)
        if (parent is None or attrs.get("display", "").strip() == "none"
                or attrs.get("visibility", "").strip() in {"hidden", "collapse"}):
            return
        if namespace not in ("", _SVG_NS) or (not root and tag != "g" and tag not in _GEOMETRY):
            if tag not in _METADATA or namespace not in ("", _SVG_NS):
                self.warn(_OMITTED.get(tag, "Unsupported SVG elements were skipped."))
            return

        allowed = set((_ROOT_ATTRIBUTES if root else _GEOMETRY.get(tag, "")).split())
        allowed.update(("id", "transform"))
        if any(_ignored_attribute(key, value, allowed) for key, value in attrs.items()):
            self.warn("Unsupported SVG attributes, including styling and effects, were ignored.")
        try:
            transform = parent @ _transform(attrs["transform"]) if "transform" in attrs else parent
            if root:
                self.stack[-1] = transform @ _view_box(attrs, self.warn)
            elif tag == "g":
                self.stack[-1] = transform
            else:
                self.pen.transform = transform
                _geometry(self.pen, tag, attrs)
        except _UnsupportedValue:
            self.warn("SVG geometry with an unsupported length unit or transform was skipped.")

    def end(self, _name: str):
        self.stack.pop()


def _reject_xml_construct(*_args):
    raise ValueError("SVG DTDs, entity declarations and processing instructions are prohibited")


def _check_namespace(prefix: str | None, uri: str | None):
    if len(prefix or "") > 256 or len(uri or "") > 256:
        raise ValueError("SVG namespace declaration is too long")


def import_svg(path: Path | str) -> SvgImportResult:
    """Import SVG geometry in y-down mm, normalized to the plotted strokes' bounds.

    CSS pixels are 1/96 inch. A missing viewport size is inferred from the viewBox
    aspect ratio, or the viewBox dimensions in CSS pixels if both sizes are absent.
    Viewport clipping, fill, paint, CSS, reuse and nested viewports are omitted.
    Explicitly hidden elements and their subtrees are skipped. Curves are flattened
    in transformed mm. Single-point paths are discarded.
    Invalid, prohibited, over-limit or empty SVGs raise ValueError. File I/O can
    raise OSError. Only the supplied file is read, with no resource resolution.
    """
    with Path(path).open("rb") as source:
        data = source.read(_MAX_BYTES + 1)
    return parse_svg(data)


def parse_svg(data: bytes) -> SvgImportResult:
    """Convert in-memory SVG to the same bounded strokes as a file import."""
    if len(data) > _MAX_BYTES:
        raise ValueError("SVG file exceeds the 4 MiB size limit")

    reader = _SvgReader()
    parser = expat.ParserCreate(namespace_separator=_NS_SEPARATOR)
    parser.StartElementHandler = reader.start
    parser.EndElementHandler = reader.end
    parser.StartNamespaceDeclHandler = _check_namespace
    parser.StartDoctypeDeclHandler = _reject_xml_construct
    parser.EntityDeclHandler = _reject_xml_construct
    parser.ExternalEntityRefHandler = _reject_xml_construct
    parser.ProcessingInstructionHandler = _reject_xml_construct
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, LookupError) as error:
        raise ValueError(f"Invalid SVG XML: {error}") from error
    return SvgImportResult(reader.pen.shape(), tuple(reader.warnings))
