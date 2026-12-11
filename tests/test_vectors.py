import math
import string
import sys
import unittest

from wordplotter.model import VectorShape
from wordplotter.vectors import formula_paths, latin_glyph, shape_paths


class VectorTestCase(unittest.TestCase):
    def assert_bounded(self, shape):
        self.assertIsInstance(shape, VectorShape)
        self.assertIsInstance(shape.strokes, tuple)
        self.assertTrue(shape.strokes)
        self.assertTrue(math.isfinite(shape.width_mm))
        self.assertTrue(math.isfinite(shape.height_mm))
        for stroke in shape.strokes:
            self.assertIsInstance(stroke, tuple)
            self.assertGreaterEqual(len(stroke), 2)
            for point in stroke:
                self.assertIsInstance(point, tuple)
                x, y = point
                self.assertTrue(math.isfinite(x) and math.isfinite(y))
                self.assertTrue(0 <= x <= shape.width_mm, (x, shape.width_mm))
                self.assertTrue(0 <= y <= shape.height_mm, (y, shape.height_mm))


class FormulaTests(VectorTestCase):
    def test_nested_formula_and_math_delimiters(self):
        body = r"\left(\frac{1+\alpha_i^2}{\sqrt{\beta-\frac12}}\right)\leq\infty"
        expected = formula_paths(body, 5)
        self.assert_bounded(expected)
        for start, end in [("$", "$"), ("$$", "$$"), (r"\(", r"\)"), (r"\[", r"\]")]:
            with self.subTest(start=start):
                self.assertEqual(formula_paths(f" {start} {body} {end}\n", 5), expected)

    def test_fraction_rule_separates_and_centers_both_expressions(self):
        *numerator, rule, denominator = formula_paths(r"\frac{1}{2}", 10).strokes
        left, right = rule
        self.assertEqual(left[1], right[1])
        for strokes in numerator, [denominator]:
            xs = [x for stroke in strokes for x, _ in stroke]
            self.assertAlmostEqual(min(xs) + max(xs), left[0] + right[0])
        self.assertLess(max(y for stroke in numerator for _, y in stroke), left[1])
        self.assertGreater(min(y for _, y in denominator), left[1])

    def test_radical_bar_clears_the_radicand(self):
        hook, *radicand = formula_paths(r"\sqrt{\frac{x}{y}}", 10).strokes
        start, end = hook[-2:]
        self.assertEqual(start[1], end[1])
        for stroke in radicand:
            for x, y in stroke:
                self.assertLess(start[0], x)
                self.assertGreater(end[0], x)
                self.assertLess(start[1], y)

    def test_indexed_root_places_degree_above_the_hook(self):
        shape = formula_paths(r"\sqrt[3]{x}", 7)
        self.assert_bounded(shape)
        index, hook, *_ = shape.strokes
        self.assertLess(max(x for x, _ in index), hook[2][0])
        self.assertLess(max(y for _, y in index), hook[0][1])
        self.assert_bounded(formula_paths(r"\sqrt[{n+1}]{\frac{a}{b}}", 7))

    def test_super_and_subscript_share_a_column(self):
        shape = formula_paths("x^2_2", 10)
        self.assertEqual(shape, formula_paths("x_2^2", 10))
        *base, sup, sub = shape.strokes
        self.assertEqual(tuple(x for x, _ in sup), tuple(x for x, _ in sub))
        self.assertGreater(min(x for x, _ in sup), max(x for stroke in base for x, _ in stroke))
        self.assertLess(max(y for _, y in sup), min(y for _, y in sub))
        self.assertLess(shape.width_mm, formula_paths("x22", 10).width_mm)

    def test_sized_delimiters_extend_past_fraction(self):
        left, *body, right = formula_paths(r"\left\langle\frac{a}{b}\right\rangle", 6).strokes
        for delimiter in left, right:
            self.assertLess(min(y for _, y in delimiter), min(y for stroke in body for _, y in stroke))
            self.assertGreater(max(y for _, y in delimiter), max(y for stroke in body for _, y in stroke))
        self.assert_bounded(formula_paths(r"\left.\frac{x}{y}\right|_{x=1}", 6))

    def test_symbols_functions_and_spacing(self):
        self.assertEqual(formula_paths(r"\Theta\times\varphi\geq\pi", 6), formula_paths("Θ×ϕ≥π", 6))
        self.assert_bounded(formula_paths(r"\sin(x)\to\log_2(x)\qquad 20\%", 6))
        self.assertEqual(formula_paths("x y", 6), formula_paths("xy", 6))
        self.assertAlmostEqual(formula_paths("x\\ ", 6).width_mm, formula_paths("x", 6).width_mm + 2)

    def test_size_scales_the_entire_formula(self):
        source = r"y_i=\sqrt{x^2}+\frac{\Delta x}{\pi}"
        small = formula_paths(source, 4)
        large = formula_paths(source, 8)
        self.assert_bounded(small)
        self.assertEqual(large, VectorShape(
            2 * small.width_mm, 2 * small.height_mm,
            tuple(tuple((2 * x, 2 * y) for x, y in stroke) for stroke in small.strokes),
        ))

    def test_errors_include_position_and_reason(self):
        cases = [
            (r"  $x+\input{example}$", r"Unsupported LaTeX command.*input.*character 6"),
            ("{x", r"Missing '\}'.*character 1"),
            ("x}", r"closing brace.*character 2"),
            ("^2", r"needs a base.*character 1"),
            ("x^2^3", r"Duplicate.*script.*character 4"),
            ("x_", r"Expected an argument.*character 3"),
            (r"\frac{x}", r"Expected an argument.*frac.*character 9"),
            (r"\sqrt{}", r"Expected a visible expression.*sqrt.*character 6"),
            (r"\sqrt[3{x}", r"Missing '\]'.*character 6"),
            (r"\sqrt[]{x}", r"Expected a visible root index.*character 6"),
            (r"\left(x", r"Missing.*right.*character 1"),
            (r"\left(x\right", r"Expected a delimiter.*right"),
            (r"\right)", r"Unexpected.*right.*character 1"),
            ("$x", r"Missing math delimiter.*character 1"),
            ("{}", r"no visible expression.*character 1"),
            ("x漢", r"Unsupported symbol.*character 2"),
        ]
        for source, pattern in cases:
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, pattern):
                formula_paths(source, 5)
        with self.assertRaisesRegex(ValueError, r"nesting exceeds.*character"):
            formula_paths("{" * 200 + "x" + "}" * 200, 5)

    def test_rejects_invalid_size_and_overflow(self):
        for size in (0, -1, math.inf, -math.inf, math.nan):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "size_mm"):
                formula_paths("x", size)
        with self.assertRaisesRegex(ValueError, "dimensions are too large"):
            formula_paths("xyz", sys.float_info.max)


class ShapeTests(VectorTestCase):
    def test_line_and_polygon_vertices(self):
        for width, height in ((9.0, 4.0), (9.0, 0.0), (0.0, 4.0)):
            with self.subTest(width=width, height=height):
                line = shape_paths("line", width, height)
                self.assert_bounded(line)
                self.assertEqual(line, VectorShape(width, height, (((0.0, 0.0), (width, height)),)))
        for kind, vertices in (
            ("rectangle", ((0, 0), (9, 0), (9, 4), (0, 4), (0, 0))),
            ("triangle", ((4.5, 0), (9, 4), (0, 4), (4.5, 0))),
        ):
            with self.subTest(kind=kind):
                shape = shape_paths(kind, 9.0, 4.0)
                self.assert_bounded(shape)
                self.assertEqual(shape, VectorShape(9, 4, (vertices,)))

    def test_ellipse_is_closed_and_inscribed(self):
        shape = shape_paths("ellipse", 10.0, 4.0)
        self.assert_bounded(shape)
        stroke, = shape.strokes
        self.assertEqual(stroke[0], stroke[-1])
        self.assertGreaterEqual(len(stroke), 17)
        for x, y in stroke:
            self.assertAlmostEqual(((x - 5) / 5) ** 2 + ((y - 2) / 2) ** 2, 1)
        self.assertEqual((min(x for x, _ in stroke), max(x for x, _ in stroke)), (0, 10))
        self.assertEqual((min(y for _, y in stroke), max(y for _, y in stroke)), (0, 4))
        self.assert_bounded(shape_paths("ellipse", sys.float_info.max, sys.float_info.max))

    def test_shape_validation(self):
        with self.assertRaisesRegex(ValueError, "Unknown shape"):
            shape_paths("hexagon", 9, 4)
        for width, height in ((-1, 4), (9, -1), (math.nan, 4), (9, math.inf), (math.inf, 4), (9, -math.inf)):
            with self.subTest(width=width, height=height), self.assertRaisesRegex(ValueError, "finite and nonnegative"):
                shape_paths("ellipse", width, height)
        for kind in ("rectangle", "ellipse", "triangle"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "positive"):
                shape_paths(kind, 0, 4)
        with self.assertRaisesRegex(ValueError, "positive"):
            shape_paths("line", 0, 0)


class GlyphTests(VectorTestCase):
    def test_printable_ascii_and_math_glyphs_are_normalized(self):
        for char in string.ascii_letters + string.digits + string.punctuation + "αβΓΩπ×÷≤≠∫∞‖":
            with self.subTest(char=char):
                strokes = latin_glyph(char)
                self.assert_bounded(VectorShape(1, 1, strokes))
                for stroke in strokes:
                    self.assertTrue(all(a != b for a, b in zip(stroke, stroke[1:])))

    def test_case_space_and_unknown_glyph(self):
        self.assertNotEqual(latin_glyph("A"), latin_glyph("a"))
        self.assertEqual(latin_glyph(" "), ())
        for unknown in ("漢", "", "AB"):
            self.assertIsNone(latin_glyph(unknown))
