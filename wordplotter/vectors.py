"""Centerline geometry for formulas and basic drawings."""

import math
import re
from dataclasses import dataclass

from .latin import latin_glyph
from .model import Strokes, VectorShape


__all__ = ["formula_paths", "shape_paths", "latin_glyph"]

_BASELINE = 0.75
_MATH_AXIS = -1 / 3
_MAX_NESTING = 48

_GREEK_NAMES = (
    "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
    "omicron pi rho sigma tau upsilon phi chi psi omega"
).split()
_SYMBOLS = dict(zip(_GREEK_NAMES, "αβγδεζηθικλμνξοπρστυφχψω"))
_SYMBOLS.update({name.capitalize(): symbol.upper() for name, symbol in _SYMBOLS.items()})
_SYMBOLS.update({
    "varepsilon": "ϵ", "vartheta": "ϑ", "varkappa": "ϰ", "varpi": "ϖ", "varrho": "ϱ",
    "varsigma": "ς", "varphi": "ϕ",
    "times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "approx": "≈", "sim": "∼", "simeq": "≃", "equiv": "≡", "propto": "∝",
    "infty": "∞", "partial": "∂", "nabla": "∇", "sum": "∑", "prod": "∏",
    "int": "∫", "oint": "∮", "in": "∈", "notin": "∉", "subset": "⊂", "subseteq": "⊆",
    "supset": "⊃", "supseteq": "⊇", "cup": "∪", "cap": "∩", "emptyset": "∅", "varnothing": "∅",
    "forall": "∀", "exists": "∃", "neg": "¬", "land": "∧", "lor": "∨",
    "leftarrow": "←", "to": "→", "rightarrow": "→", "leftrightarrow": "↔",
    "Leftarrow": "⇐", "Rightarrow": "⇒", "Leftrightarrow": "⇔", "mapsto": "↦",
    "dots": "…", "ldots": "…", "cdots": "⋯", "degree": "°", "prime": "′",
    "langle": "⟨", "rangle": "⟩", "lbrace": "{", "rbrace": "}", "vert": "|", "mid": "∣",
    "Vert": "‖", "parallel": "∥", "|": "‖", "backslash": "\\",
    "{": "{", "}": "}", "_": "_", "%": "%", "#": "#", "&": "&", "$": "$",
})
_FUNCTIONS = frozenset("sin cos tan cot sec csc sinh cosh tanh log ln exp min max lim det gcd".split())
_SPACES = {",": 1 / 6, ":": 2 / 9, ";": 5 / 18, " ": 1 / 3, "quad": 1.0, "qquad": 2.0}
_RELATIONS = frozenset("=<>≤≥≠≈∼≃≡∝∈∉⊂⊆⊃⊇←→↔⇐⇒⇔↦∣∥")
_OPERATORS = frozenset("+-−×·÷±∓∧∨∪∩")
_DELIMITERS = frozenset("()[]{}⟨⟩|‖/\\")
_TOKEN_PATTERN = re.compile(r"\\(?:[a-zA-Z]+|.)|\S")


@dataclass(frozen=True)
class _Box:
    """A formula fragment in em with the origin on the baseline."""

    width: float
    strokes: Strokes = ()
    ascent: float = 0.0
    descent: float = 0.0

    def at(self, x: float, y: float, scale: float = 1.0) -> Strokes:
        return tuple(tuple((x + px * scale, y + py * scale) for px, py in stroke) for stroke in self.strokes)

    def scaled(self, scale: float) -> "_Box":
        return _Box(self.width * scale, self.at(0.0, 0.0, scale), self.ascent * scale, self.descent * scale)


def _ink_box(width: float, strokes: Strokes) -> _Box:
    top = bottom = 0.0
    for stroke in strokes:
        for _, y in stroke:
            top = min(top, y)
            bottom = max(bottom, y)
    return _Box(width, strokes, -top, bottom)


def _row(boxes: list[_Box]) -> _Box:
    width = ascent = descent = 0.0
    strokes = []
    for box in boxes:
        strokes.extend(box.at(width, 0.0))
        width += box.width
        ascent = max(ascent, box.ascent)
        descent = max(descent, box.descent)
    return _Box(width, tuple(strokes), ascent, descent)


def _glyph_box(char: str, strokes: Strokes | None = None) -> _Box:
    if strokes is None:
        strokes = latin_glyph(char)
    assert strokes
    xs = [x for stroke in strokes for x, _ in stroke]
    side = 0.16 if char in _RELATIONS else 0.11 if char in _OPERATORS else 0.06
    left = min(xs)
    width = max(xs) - left + 2 * side
    return _ink_box(width, tuple(
        tuple((x - left + side, y - _BASELINE) for x, y in stroke)
        for stroke in strokes
    ))


def _fraction(numerator: _Box, denominator: _Box) -> _Box:
    numerator = numerator.scaled(0.78)
    denominator = denominator.scaled(0.78)
    width = max(numerator.width, denominator.width) + 0.24
    numerator_y = _MATH_AXIS - 0.12 - numerator.descent
    denominator_y = _MATH_AXIS + 0.12 + denominator.ascent
    rule = ((0.0, _MATH_AXIS), (width, _MATH_AXIS))
    top = numerator.at((width - numerator.width) / 2, numerator_y)
    bottom = denominator.at((width - denominator.width) / 2, denominator_y)
    return _ink_box(width, top + (rule,) + bottom)


def _radical(radicand: _Box, index: _Box | None) -> _Box:
    lead = 0.49
    top = -max(radicand.ascent, 0.48) - 0.12
    bottom = max(radicand.descent, 0.06)
    x = 0.0
    index_strokes = ()
    if index is not None:
        index = index.scaled(0.57)
        x = max(0.0, index.width - 0.22)
        index_strokes = index.at(0.0, min(top + 0.22, bottom - 0.43) - index.descent)
    width = x + lead + radicand.width + 0.06
    hook = ((x, bottom - 0.26), (x + 0.13, bottom - 0.31), (x + 0.24, bottom),
            (x + lead - 0.06, top), (width, top))
    return _ink_box(width, index_strokes + (hook,) + radicand.at(x + lead, 0.0))


def _with_scripts(base: _Box, superscript: _Box | None, subscript: _Box | None) -> _Box:
    x = base.width + 0.04
    width = 0.0
    strokes = base.strokes
    if superscript is not None:
        script = superscript.scaled(0.64)
        y = min(-0.42, -base.ascent + 0.21) - script.descent
        strokes += script.at(x, y)
        width = script.width
    if subscript is not None:
        script = subscript.scaled(0.64)
        y = max(-0.08, base.descent - 0.23) + script.ascent
        strokes += script.at(x, y)
        width = max(width, script.width)
    return _ink_box(x + width, strokes)


def _sized_delimiter(char: str, body: _Box) -> _Box:
    if char == ".":
        return _Box(0.0)
    box = _glyph_box(char)
    points = [point for stroke in box.strokes for point in stroke]
    ink_top = min(y for _, y in points)
    ink_height = max(y for _, y in points) - ink_top
    top = -max(0.72, body.ascent + 0.08)
    bottom = max(0.09, body.descent + 0.08)
    return _ink_box(box.width, tuple(
        tuple((x, top + (y - ink_top) / ink_height * (bottom - top)) for x, y in stroke)
        for stroke in box.strokes
    ))


class _FormulaParser:
    def __init__(self, source: str, offset: int):
        self.tokens = [(match[0], offset + match.start()) for match in _TOKEN_PATTERN.finditer(source)]
        self.tokens.append(("", offset + len(source)))
        self.index = 0

    @property
    def token(self) -> str:
        return self.tokens[self.index][0]

    def error(self, message: str, index: int | None = None) -> ValueError:
        _, position = self.tokens[self.index if index is None else index]
        return ValueError(f"{message} at character {position + 1}")

    def take(self) -> str:
        token = self.token
        self.index += 1
        return token

    def sequence(self, depth: int = 0, end: str = "", opener: int = 0) -> _Box:
        boxes = []
        while self.token != end:
            if not self.token:
                raise self.error(f"Missing {end!r} for {self.tokens[opener][0]!r}", opener)
            base = self.atom(depth)
            scripts = {}
            while self.token in ("^", "_"):
                marker_index = self.index
                marker = self.take()
                if marker in scripts:
                    raise self.error(f"Duplicate {marker!r} script", marker_index)
                scripts[marker] = self.argument(marker, depth + 1)
            boxes.append(_with_scripts(base, scripts.get("^"), scripts.get("_")) if scripts else base)
        return _row(boxes)

    def argument(self, command: str, depth: int) -> _Box:
        start = self.index
        if self.token in ("", "}", "^", "_", r"\right"):
            raise self.error(f"Expected an argument for {command!r}")
        box = self.atom(depth)
        if not box.strokes:
            raise self.error(f"Expected a visible expression for {command!r}", start)
        return box

    def delimiter(self, command: str) -> str:
        token = self.token
        char = _SYMBOLS.get(token[1:]) if token.startswith("\\") else token
        if char != "." and char not in _DELIMITERS:
            raise self.error(f"Expected a delimiter after {command!r}, found {token!r}")
        self.take()
        return char

    def atom(self, depth: int) -> _Box:
        if depth > _MAX_NESTING:
            raise self.error(f"Formula nesting exceeds {_MAX_NESTING} levels")
        start = self.index
        token = self.take()
        if token == "{":
            box = self.sequence(depth + 1, "}", start)
            self.take()
            return box
        if token == "}":
            raise self.error("Unexpected closing brace", start)
        if token in ("^", "_"):
            raise self.error(f"Script {token!r} needs a base", start)
        if token in (r"\frac", r"\dfrac", r"\tfrac"):
            numerator = self.argument(token, depth + 1)
            denominator = self.argument(token, depth + 1)
            return _fraction(numerator, denominator)
        if token == r"\sqrt":
            index = None
            if self.token == "[":
                bracket = self.index
                self.take()
                index = self.sequence(depth + 1, "]", bracket)
                self.take()
                if not index.strokes:
                    raise self.error("Expected a visible root index", bracket)
            return _radical(self.argument(token, depth + 1), index)
        if token == r"\left":
            left = self.delimiter(token)
            body = self.sequence(depth + 1, r"\right", start)
            self.take()
            right = self.delimiter(r"\right")
            return _row([_sized_delimiter(left, body), body, _sized_delimiter(right, body)])
        if token == r"\right":
            raise self.error(r"Unexpected \right without a matching \left", start)
        if token.startswith("\\"):
            return self.command(token, start)
        if token in ("$", "&", "#", "%", "~"):
            raise self.error(f"Unsupported LaTeX syntax {token!r}", start)
        strokes = latin_glyph(token)
        if not strokes:
            raise self.error(f"Unsupported symbol {token!r}", start)
        return _glyph_box(token, strokes)

    def command(self, token: str, start: int) -> _Box:
        name = token[1:]
        if name in _SPACES:
            return _Box(_SPACES[name])
        if name in _FUNCTIONS:
            return _row([_Box(0.08), *(_glyph_box(char) for char in name), _Box(0.12)])
        if name in _SYMBOLS:
            return _glyph_box(_SYMBOLS[name])
        raise self.error(f"Unsupported LaTeX command {token!r}", start)


def formula_paths(latex: str, size_mm: float) -> VectorShape:
    r"""Plot a LaTeX math subset from a body or matching math delimiters.

    One em is size_mm. The subset includes groups, fractions, indexed roots,
    scripts, Greek and other math symbols, and \left/\right delimiters.
    Unsupported or malformed input raises ValueError with a character position.
    """
    if not math.isfinite(size_mm) or size_mm <= 0:
        raise ValueError("size_mm must be finite and positive")
    source = latex.lstrip()
    offset = len(latex) - len(source)
    wrapped = source.rstrip()
    for opening, closing in (("$$", "$$"), ("$", "$"), (r"\(", r"\)"), (r"\[", r"\]")):
        if wrapped.startswith(opening):
            if len(wrapped) < len(opening) + len(closing) or not wrapped.endswith(closing):
                raise ValueError(f"Missing math delimiter {closing!r} for {opening!r} at character {offset + 1}")
            source = wrapped[len(opening):-len(closing)]
            offset += len(opening)
            break
    box = _FormulaParser(source, offset).sequence()
    if not box.strokes:
        raise ValueError(f"Formula has no visible expression at character {offset + 1}")
    ascent = max(_BASELINE, box.ascent)
    height = ascent + max(1 - _BASELINE, box.descent)
    width_mm = box.width * size_mm
    height_mm = height * size_mm
    if not math.isfinite(width_mm) or not math.isfinite(height_mm):
        raise ValueError("Formula dimensions are too large for size_mm")
    # Clamp rounding at box edges before scaling to millimeters.
    strokes = tuple(tuple(
        (min(max(x, 0.0), box.width) * size_mm, min(max(y + ascent, 0.0), height) * size_mm)
        for x, y in stroke
    ) for stroke in box.strokes)
    return VectorShape(width_mm, height_mm, strokes)


def shape_paths(kind: str, width_mm: float, height_mm: float) -> VectorShape:
    """Plot a top-left to bottom-right line or a closed rectangle, ellipse or triangle.

    The coordinate origin is the bounding box's top left. A line may have one
    zero extent for horizontal or vertical drawing. Closed shapes need both extents.
    """
    if kind not in ("line", "rectangle", "ellipse", "triangle"):
        raise ValueError(f"Unknown shape {kind!r}. Use line, rectangle, ellipse, or triangle.")
    if not math.isfinite(width_mm) or not math.isfinite(height_mm) or min(width_mm, height_mm) < 0:
        raise ValueError("Shape width_mm and height_mm must be finite and nonnegative")
    if (kind == "line" and max(width_mm, height_mm) == 0) or (kind != "line" and min(width_mm, height_mm) == 0):
        raise ValueError(f"Shape {kind!r} needs positive {'width_mm or height_mm' if kind == 'line' else 'width_mm and height_mm'}")

    if kind == "line":
        stroke = ((0.0, 0.0), (width_mm, height_mm))
    elif kind == "rectangle":
        stroke = ((0.0, 0.0), (width_mm, 0.0), (width_mm, height_mm), (0.0, height_mm), (0.0, 0.0))
    elif kind == "triangle":
        tip = (width_mm / 2, 0.0)
        stroke = (tip, (width_mm, height_mm), (0.0, height_mm), tip)
    else:
        angles = (math.tau * index / 64 for index in range(64))
        stroke = tuple(((1 + math.cos(angle)) / 2 * width_mm, (1 + math.sin(angle)) / 2 * height_mm) for angle in angles)
        stroke += (stroke[0],)
    return VectorShape(width_mm, height_mm, (stroke,))
