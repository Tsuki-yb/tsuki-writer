from dataclasses import replace
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH

from wordplotter import layout
from wordplotter.font import glyph
from wordplotter.layout import Block, DocumentInput, LayoutSettings, Span, layout_document, parse_text, read_document
from wordplotter.vectors import formula_paths


def diagonal_glyph(_char):
    return (((0, 0), (1, 1)),)


def assert_same_geometry(placed, original):
    dx = placed[0][0][0] - original[0][0][0]
    dy = placed[0][0][1] - original[0][0][1]
    for moved, source in zip(placed, original, strict=True):
        for actual, (x, y) in zip(moved, source, strict=True):
            assert actual == pytest.approx((x + dx, y + dy))


def test_notebook_fits_25_line_boxes_and_retains_glyph_padding():
    settings = LayoutSettings(lines_per_page=25, line_gap_mm=13)

    def inset_glyph(_char):
        return (((0, 0.2), (1, 0.8)),)

    result = layout_document(parse_text("\n".join(["A"] * 26)), settings, inset_glyph)

    assert settings.line_pitch_mm == pytest.approx(6.6)
    assert result.warnings == ()
    assert [len(page.strokes) for page in result.pages] == [25, 1]
    for page in result.pages:
        assert (page.width_mm, page.height_mm) == (150, 183)
        for line, (start, end) in enumerate(page.strokes, 1):
            line_bottom = 9 + line * 6.6
            assert start == pytest.approx((9, line_bottom - 4.4 * 0.8))
            assert end == pytest.approx((13.4, line_bottom - 4.4 * 0.2))


def test_descenders_on_one_line_do_not_shift_its_other_glyphs():
    settings = LayoutSettings(lines_per_page=25)
    page, = layout_document(parse_text("A\nAg"), settings, glyph).pages
    a_stroke_count = len(glyph("A"))
    first_a, second_a = page.strokes[:a_stroke_count], page.strokes[a_stroke_count:2 * a_stroke_count]

    assert len(page.strokes) == 2 * a_stroke_count + len(glyph("g"))
    for first, second in zip(first_a, second_a, strict=True):
        for (x, y), point in zip(first, second, strict=True):
            assert point == pytest.approx((x, y + 6.6))


def test_manual_mode_preserves_mm_spacing_and_wraps_at_the_independent_right_margin():
    settings = LayoutSettings(width_mm=20, height_mm=22, margin_mm=3, margin_left_mm=0,
                              margin_right_mm=8, margin_bottom_mm=0, body_size_mm=4,
                              line_gap_mm=2, char_spacing_mm=0, lines_per_page=0)
    page, = layout_document(parse_text("AAAA\nB"), settings, diagonal_glyph).pages

    assert settings.margins_mm == (0, 3, 8, 0)
    assert settings.line_pitch_mm is None
    assert page.strokes == (
        ((0, 3), (4, 7)), ((4, 3), (8, 7)), ((8, 3), (12, 7)),
        ((0, 9), (4, 13)), ((0, 15), (4, 19)),
    )


@pytest.mark.parametrize(("rotation", "size", "origin", "svg_paths", "gcode_moves"), [
    (90, (183, 150), (183, 0),
     ("M 170.200 7.000 L 165.800 11.400", "M 164.000 132.600 L 159.600 137.000"),
     ("G0 X-12.800Y-7.000", "G1 X-17.200Y-11.400", "G0 X-19.000Y-132.600", "G1 X-23.400Y-137.000")),
    (180, (150, 183), (150, 183),
     ("M 143.000 170.200 L 138.600 165.800", "M 17.400 164.000 L 13.000 159.600"),
     ("G0 X-7.000Y12.800", "G1 X-11.400Y17.200", "G0 X-132.600Y19.000", "G1 X-137.000Y23.400")),
])
def test_rotated_asymmetric_margins_reach_both_exports_without_guide_strokes(
    tmp_path, rotation, size, origin, svg_paths, gcode_moves,
):
    from wordplotter.project import export_pages

    settings = LayoutSettings(margin_left_mm=7, margin_top_mm=11, margin_right_mm=13,
                              margin_bottom_mm=17, lines_per_page=25, rotation=rotation)
    document = DocumentInput((Block((Span("A"),)), Block((Span("B"),), alignment="right")))
    page, = layout_document(document, settings, diagonal_glyph).pages

    assert settings.margins_mm == (7, 11, 13, 17)
    assert settings.line_pitch_mm == pytest.approx(6.2)
    assert (page.width_mm, page.height_mm) == size
    assert page.origin_mm == origin
    assert len(page.strokes) == 2

    svg_file, = export_pages((page,), tmp_path, "svg")
    svg = ET.parse(svg_file).getroot()
    assert (svg.get("width"), svg.get("height")) == tuple(f"{side}mm" for side in size)
    assert tuple(path.get("d") for path in svg.findall(".//{*}path")) == svg_paths
    assert not svg.findall(".//{*}line")

    gcode_file, = export_pages((page,), tmp_path, "gcode")
    program = gcode_file.read_text(encoding="ascii").splitlines()
    assert tuple(line.split("F", 1)[0] for line in program if line.startswith(("G0 X", "G1 X"))) == gcode_moves
    assert program[-2:] == ["G90G0 X0.000Y0.000", "G1G90 Z0.0F10000"]


@pytest.mark.parametrize("inline", [False, True], ids=["display", "inline"])
def test_tall_formula_moves_as_a_unit_and_reserves_two_slots(inline):
    latex = r"\frac{\frac{1}{2}}{\frac{3}{4}}"
    source = f"A\nB\nA${latex}$\nZ" if inline else f"A\nB\n$${latex}$$\nZ"
    settings = LayoutSettings(width_mm=60, height_mm=29, margin_mm=3, margin_bottom_mm=5,
                              line_gap_mm=0, lines_per_page=3)
    formula = formula_paths(latex, settings.body_size_mm)
    assert 7 < formula.height_mm < 14

    result = layout_document(parse_text(source), settings, diagonal_glyph)

    first, second = result.pages
    assert result.warnings == ()
    assert len(first.strokes) == 2
    assert len(second.strokes) == len(formula.strokes) + 1 + int(inline)
    placed = second.strokes[int(inline):-1]
    assert_same_geometry(placed, formula.strokes)
    assert max(y for stroke in placed for _, y in stroke) <= 17 + 1e-8
    assert second.strokes[-1][-1] == pytest.approx((7.4, 24))


def test_word_table_fragment_uses_multiple_slots_and_leaves_the_last_for_body(tmp_path):
    word = Document()
    word.add_paragraph("A\nB")
    table = word.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "C\nD\nE"
    word.add_paragraph("Z")
    path = tmp_path / "table.docx"
    word.save(path)
    settings = LayoutSettings(width_mm=40, height_mm=38, margin_mm=3, margin_bottom_mm=5,
                              body_size_mm=4, line_gap_mm=0, lines_per_page=3)

    result = layout_document(read_document(path), settings, diagonal_glyph)

    first, second = result.pages
    assert result.warnings == ()
    assert len(first.strokes) == 2
    assert len(second.strokes) == 8  # Three cell glyphs, four real borders, and one body glyph.
    assert all(3 <= x <= 37 and 3 <= y <= 23 + 1e-8 for stroke in second.strokes[:-1] for x, y in stroke)
    assert second.strokes[-1][-1] == pytest.approx((7, 33))


def test_word_chemical_drawing_keeps_its_size_and_right_alignment_across_a_page_break(tmp_path):
    word = Document()
    word.add_paragraph("A\nB")
    chemical = word.add_paragraph("{{chem:CC(=O)O|34}}")
    chemical.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    word.add_paragraph("Z")
    path = tmp_path / "chemistry.docx"
    word.save(path)
    document = read_document(path)
    drawing = document.blocks[1].drawing
    assert drawing is not None and 24 < drawing.height_mm < 32
    settings = LayoutSettings(width_mm=67, height_mm=50, margin_mm=3, margin_left_mm=4,
                              margin_right_mm=9, margin_bottom_mm=7, line_gap_mm=0, lines_per_page=5)

    result = layout_document(document, settings, diagonal_glyph)

    first, second = result.pages
    assert result.warnings == ()
    assert len(first.strokes) == 2
    placed = second.strokes[:-1]
    assert_same_geometry(placed, drawing.strokes)
    assert max(x for stroke in placed for x, _ in stroke) == pytest.approx(58)
    assert all(3 <= y <= 35 + 1e-8 for stroke in placed for _, y in stroke)
    assert second.strokes[-1][-1] == pytest.approx((8.4, 43))


def test_maximum_grid_still_reserves_enough_slots_for_full_height_body_text():
    assert layout.MAX_LINES_PER_PAGE == 200
    settings = LayoutSettings(lines_per_page=layout.MAX_LINES_PER_PAGE)
    result = layout_document(parse_text("\n".join(["A"] * 34)), settings, diagonal_glyph)

    assert settings.line_pitch_mm == pytest.approx(0.825)
    assert [len(page.strokes) for page in result.pages] == [33, 1]
    for page in result.pages:
        for index, (start, end) in enumerate(page.strokes, 1):
            assert end[1] == pytest.approx(9 + index * 6 * 0.825)
            assert end[1] - start[1] == pytest.approx(4.4)


@pytest.mark.parametrize("invalid", [-1, 201, 25.5, True])
def test_layout_rejects_line_counts_outside_the_shared_integer_range(invalid):
    settings = replace(LayoutSettings(), lines_per_page=invalid)
    with pytest.raises(ValueError):
        layout_document(parse_text("A"), settings, diagonal_glyph)


@pytest.fixture
def offscreen_workbench(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from wordplotter import app

    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "list_ports", lambda: [])
    inspect = Mock(side_effect=AssertionError("Preview must not inspect the plotter"))
    stream = Mock(side_effect=AssertionError("Preview must not stream to the plotter"))
    monkeypatch.setattr(app, "query_controller", inspect)
    monkeypatch.setattr(app, "stream_page", stream)
    monkeypatch.setattr(app, "glyph", lambda char, _preset: diagonal_glyph(char))
    window = app.Workbench()
    try:
        yield window
    finally:
        window.pool.waitForDone(5000)
        application.processEvents()
        window._mark_saved()
        window.close()
        application.processEvents()
        inspect.assert_not_called()
        stream.assert_not_called()


def test_paper_presets_select_grid_or_manual_mode_and_share_the_row_limit(offscreen_workbench):
    window = offscreen_workbench
    window.line_gap.setValue(5.5)
    assert window.lines_per_page.maximum() == layout.MAX_LINES_PER_PAGE

    choices = {window.paper_preset.itemData(index): index for index in range(window.paper_preset.count())}
    for width, height, rows in ((150, 183, 25), (148, 210, 0), (210, 297, 0)):
        preset = choices[width, height, rows]
        window.paper_preset.setCurrentIndex(preset)
        window.paper_preset.activated.emit(preset)
        settings = window._layout_settings()
        assert (settings.width_mm, settings.height_mm, settings.lines_per_page) == (width, height, rows)
        assert settings.line_gap_mm == pytest.approx(5.5)


def test_preview_guides_rotate_and_toggle_without_changing_paper_strokes(tmp_path, offscreen_workbench):
    from PySide6.QtCore import QRectF
    from PySide6.QtTest import QTest

    from wordplotter.project import ProjectState

    window = offscreen_workbench
    settings = LayoutSettings(margin_left_mm=7, margin_top_mm=11, margin_right_mm=13,
                              margin_bottom_mm=17, lines_per_page=25, rotation=90)
    state = ProjectState(text="A", document=None, drawings=(), drawing_names=(), settings=settings)
    window._restore_project(state, tmp_path / "preview.paperplot")
    for _ in range(250):
        if window.result is not None and not window.preview_dirty:
            break
        QTest.qWait(20)
    assert window.result is not None and not window.preview_dirty
    assert window._current_project().settings == settings
    page = window._page()
    assert page is not None and len(page.strokes) == 1

    scene = window.view.scene()
    first_slot = QRectF(165.6, 96, 0.4, 8)  # 183 - (11 + 6.2), after a clockwise turn.
    between_slots = QRectF(162.5, 96, 0.4, 8)
    outside_margin = QRectF(165.6, 1, 0.4, 4)
    samples = (first_slot, between_slots, outside_margin)
    assert window.line_grid.isEnabled()
    window.line_grid.setChecked(False)
    without = tuple(len(scene.items(area)) for area in samples)
    window.line_grid.setChecked(True)
    with_guides = tuple(len(scene.items(area)) for area in samples)

    assert with_guides == (without[0] + 1, *without[1:])
    assert window._page() == page
