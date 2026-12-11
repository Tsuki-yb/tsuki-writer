from unittest import TestCase

from wordplotter.grbl import GrblConfig, GrblError, build_gcode
from wordplotter.layout import LayoutSettings, layout_document, parse_text
from wordplotter.model import Page, PageTravel, page_travel, rotate_page


class OrientationTests(TestCase):
    def setUp(self):
        self.page = Page(150, 183, (((8, 10), (28, 15)),))

    def test_right_bottom_starts_left_and_away(self):
        page = rotate_page(self.page, 180)
        self.assertEqual(page.origin_mm, (150, 183))
        self.assertEqual(page.strokes, (((142, 173), (122, 168)),))
        self.assertEqual(page_travel(page), PageTravel(28, 0, 15, 0))
        code = build_gcode(page, GrblConfig(), (10, -20))
        self.assertIn("G0 X2.000Y-10.000F4000", code)
        self.assertIn("G1 X-18.000Y-5.000F4000", code)
        self.assertEqual(code[-2:], ("G90G0 X10.000Y-20.000", "G1G90 Z0.0F10000"))

    def test_quarter_turn_changes_paper_dimensions_and_origin(self):
        page = rotate_page(self.page, 90)
        self.assertEqual((page.width_mm, page.height_mm), (183, 150))
        self.assertEqual(page.origin_mm, (183, 0))
        self.assertEqual(page.strokes, (((173, 8), (168, 28)),))
        self.assertEqual(rotate_page(page, 270), self.page)
        self.assertEqual(rotate_page(self.page, 270).origin_mm, (0, 150))

    def test_negative_axis_extent_is_checked_against_configured_travel(self):
        page = rotate_page(self.page, 180)
        with self.assertRaises(GrblError):
            build_gcode(page, GrblConfig(travel_x_mm=27))
        with self.assertRaises(GrblError):
            build_gcode(Page(150, 183, self.page.strokes, (5, 10)), GrblConfig())

    def test_right_bottom_origin_keeps_upright_strokes_and_rebases_gcode(self):
        document = parse_text("A")
        glyph = lambda _char: (((0, 0), (1, 1)),)
        upright, = layout_document(document, LayoutSettings(), glyph).pages
        anchored, = layout_document(document, LayoutSettings(start_corner="bottom_right"), glyph).pages
        self.assertEqual(anchored.strokes, upright.strokes)
        self.assertEqual(anchored.items, upright.items)
        self.assertEqual(anchored.origin_mm, (150, 183))
        self.assertEqual(page_travel(anchored), PageTravel(141, 0, 174, 0))
        program = build_gcode(anchored, GrblConfig(), (10, -20))
        self.assertIn("G0 X-131.000Y154.000F4000", program)
        self.assertIn("G1 X-126.600Y149.600F4000", program)
        self.assertEqual(program[-2], "G90G0 X10.000Y-20.000")

    def test_explicit_corner_uses_the_physical_dimensions_after_rotation(self):
        document = parse_text("A")
        glyph = lambda _char: (((0, 0), (1, 1)),)
        page, = layout_document(document, LayoutSettings(rotation=90, start_corner="bottom_right"), glyph).pages
        self.assertEqual((page.width_mm, page.height_mm), (183, 150))
        self.assertEqual(page.origin_mm, (183, 150))
