import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from math import dist
from types import ModuleType

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.shared import Mm

from wordplotter.layout import (
    Block,
    DocumentInput,
    LayoutSettings,
    Span,
    layout_document,
    parse_text,
    read_document,
)
from wordplotter.model import VectorShape


DIAGONAL = (((0.0, 0.0), (1.0, 1.0)),)


def fake_glyph(_char):
    return DIAGONAL


def assert_inside_margins(pages, settings):
    for page in pages:
        assert page.width_mm == settings.width_mm
        assert page.height_mm == settings.height_mm
        for stroke in page.strokes:
            for x, y in stroke:
                assert settings.margin_mm <= x <= page.width_mm - settings.margin_mm
                assert settings.margin_mm <= y <= page.height_mm - settings.margin_mm


def test_parse_text_with_headings_math_escapes_and_form_feed():
    document = parse_text(
        "## Heading ##\r\n\r\nCost \\$5 and $x^2$.\r\n"
        "$$\r\n\\frac{a}{b}\r\n$$\r\n"
        "An unmatched $ sign.\fNext page"
    )
    assert document == DocumentInput((
        Block((Span("Heading"),), "heading"),
        Block(),
        Block((Span("Cost $5 and "), Span("x^2", formula=True), Span("."))),
        Block((Span(r"\frac{a}{b}", formula=True),), "display"),
        Block((Span("An unmatched $ sign."),)),
        Block(role="page_break"),
        Block((Span("Next page"),)),
    ))
    assert parse_text("# $x$##").blocks == (
        Block((Span("x", formula=True), Span("##")), "heading"),
    )
    assert parse_text("Cost $5 or $10. Use $x$ here.").blocks == (
        Block((Span("Cost $5 or $10. Use "), Span("x", formula=True), Span(" here."))),
    )


@pytest.mark.parametrize("suffix", [".txt", ".MD"])
def test_read_utf8_text(tmp_path, suffix):
    source = tmp_path / f"text{suffix}"
    source.write_text("# 标题\n$x$", encoding="utf-8-sig")
    assert read_document(source) == parse_text("# 标题\n$x$")


def test_reject_unsupported_file_extension(tmp_path):
    with pytest.raises(ValueError, match="Unsupported document extension"):
        read_document(tmp_path / "old.doc")


def test_word_empty_paragraph_overflow_does_not_add_blank_pages(tmp_path):
    word = Document()
    first = word.add_paragraph("A")
    first.paragraph_format.page_break_before = True
    for _ in range(5):
        word.add_paragraph()
    second = word.add_paragraph("BC")
    second.paragraph_format.page_break_before = True
    word.add_page_break()
    word.add_paragraph()
    source = tmp_path / "spaced-sections.docx"
    word.save(source)

    settings = LayoutSettings(width_mm=64, height_mm=26, margin_mm=5, body_size_mm=6, line_gap_mm=0)
    result = layout_document(read_document(source), settings, fake_glyph)

    assert [len(page.strokes) for page in result.pages] == [1, 2]
    assert_inside_margins(result.pages, settings)
    assert len(layout_document(parse_text("\n\n\f"), settings, fake_glyph).pages) == 1


def test_read_docx_paragraphs_sizes_and_native_math(tmp_path):
    word = Document()
    word.styles["Heading 1"].font.size = Mm(7)
    word.add_heading("Heading", level=1)
    body = word.add_paragraph()
    sized = body.add_run("Sized\n")
    sized.font.size = Mm(8)
    math_ns = "http://schemas.openxmlformats.org/officeDocument/2006/math"
    body._p.append(parse_xml(f"""
        <m:oMath xmlns:m="{math_ns}">
          <m:f>
            <m:num><m:sSubSup>
              <m:e><m:r><m:t>β</m:t></m:r></m:e>
              <m:sub><m:r><m:t>1</m:t></m:r></m:sub>
              <m:sup><m:r><m:t>2</m:t></m:r></m:sup>
            </m:sSubSup></m:num>
            <m:den><m:rad>
              <m:radPr><m:degHide m:val="1"/></m:radPr>
              <m:deg/>
              <m:e><m:r><m:t>x+1</m:t></m:r></m:e>
            </m:rad></m:den>
          </m:f>
        </m:oMath>
    """))
    body.add_run(" after")
    word.add_paragraph()._p.append(parse_xml(f"""
        <m:oMathPara xmlns:m="{math_ns}">
          <m:oMath>
            <m:r><m:t>γ≤</m:t></m:r>
            <m:rad>
              <m:deg><m:r><m:t>3</m:t></m:r></m:deg>
              <m:e><m:r><m:t>y</m:t></m:r></m:e>
            </m:rad>
          </m:oMath>
        </m:oMathPara>
    """))
    word.add_paragraph()._p.append(parse_xml(f'<m:oMath xmlns:m="{math_ns}"><m:m/></m:oMath>'))
    path = tmp_path / "native.docx"
    word.save(path)

    document = read_document(path)
    heading, body, display, unsupported = document.blocks
    assert heading.role == "heading"
    assert heading.spans == (Span("Heading", pytest.approx(7, abs=0.18)),)
    assert body.spans == (
        Span("Sized\n", pytest.approx(8, abs=0.18)),
        Span(r"\frac{{β}_{1}^{2}}{\sqrt{x+1}}", formula=True),
        Span(" after"),
    )
    assert display == Block((Span(r"γ≤\sqrt[3]{y}", formula=True),), "display")
    assert unsupported == Block()
    assert len(document.warnings) == 1
    assert "paragraph 4" in document.warnings[0]
    assert "unsupported OMML" in document.warnings[0]


def test_heading_and_optional_run_sizes_affect_layout():
    document = DocumentInput((
        Block((Span("A"),), "heading"),
        Block((Span("B", size_mm=9), Span("C"))),
    ))
    settings = LayoutSettings(body_size_mm=4, heading_size_mm=6)

    def heights(options):
        result = layout_document(document, options, fake_glyph)
        return [stroke[-1][1] - stroke[0][1] for stroke in result.pages[0].strokes]

    assert heights(settings) == pytest.approx([6, 4, 4])
    assert heights(replace(settings, respect_docx_sizes=True)) == pytest.approx([6, 9, 4])


def test_reflow_prefers_word_break_and_wraps_long_runs():
    settings = LayoutSettings(
        width_mm=19, height_mm=40, margin_mm=1, body_size_mm=4, line_gap_mm=2, char_spacing_mm=0.5
    )
    result = layout_document(parse_text("ab cd\nABCDEF"), settings, fake_glyph)
    strokes = result.pages[0].strokes
    assert [stroke[0] for stroke in strokes] == [
        (1, 1), (5.5, 1), (1, 7), (5.5, 7),
        (1, 13), (5.5, 13), (10, 13), (1, 19), (5.5, 19), (10, 19),
    ]
    assert result.warnings == ()
    assert_inside_margins(result.pages, settings)


@pytest.mark.parametrize(("runs", "line_counts"), [
    (("甲乙丙", "，丁。"), [2, 2, 2]),
    (("甲乙（", "丙）丁"), [2, 3, 1]),
    (("甲乙丙\n，丁",), [3, 2]),
])
def test_cjk_line_break_keeps_punctuation_with_adjacent_text(runs, line_counts):
    settings = LayoutSettings(width_mm=13, height_mm=42, margin_mm=0, body_size_mm=4, char_spacing_mm=.5)
    document = DocumentInput((Block(tuple(Span(run) for run in runs)),))
    page, = layout_document(document, settings, fake_glyph).pages
    assert [item.stop - item.start for item in page.items] == line_counts
    assert_inside_margins((page,), settings)


def test_long_text_paginates_without_losing_glyphs_and_respects_form_feed():
    settings = LayoutSettings(
        width_mm=15, height_mm=13, margin_mm=1, body_size_mm=3, line_gap_mm=1, char_spacing_mm=0.5
    )
    result = layout_document(parse_text("长" * 41 + "\fEnd"), settings, fake_glyph)
    assert [len(page.strokes) for page in result.pages] == [9, 9, 9, 9, 5, 3]
    assert result.pages[-1].strokes[0][0] == (1, 1)
    assert result.warnings == ()
    assert_inside_margins(result.pages, settings)


def fake_formula_module(monkeypatch, renderer):
    vectors = ModuleType("wordplotter.vectors")
    vectors.formula_paths = renderer
    monkeypatch.setitem(sys.modules, "wordplotter.vectors", vectors)


def test_inline_and_display_formulas_share_the_page_geometry(monkeypatch):
    calls = []

    def render(latex, size):
        calls.append((latex, size))
        if latex == "wide":
            return VectorShape(90, 45, (((0, 0), (90, 45)),))
        return VectorShape(8, 6, (((0, 0), (8, 6)),))

    fake_formula_module(monkeypatch, render)
    settings = LayoutSettings(
        width_mm=26, height_mm=25, margin_mm=1, body_size_mm=4, line_gap_mm=1, char_spacing_mm=0.5
    )
    result = layout_document(parse_text("A$x$B\n$$wide$$\n$$x$$"), settings, fake_glyph)
    assert calls == [("x", 4), ("wide", 4), ("x", 4)]
    assert len(result.pages) == 2
    assert result.pages[0].strokes == (
        ((1, 3), (5, 7)), ((5.5, 1), (13.5, 7)), ((14, 3), (18, 7)),
        ((1, 8), (25, 20)),
    )
    assert result.pages[1].strokes == (((9, 1), (17, 7)),)
    assert result.warnings == ()
    assert_inside_margins(result.pages, settings)


def test_missing_glyphs_and_failed_formulas_have_visible_placeholders(monkeypatch):
    def render(_latex, _size):
        raise ValueError("unsupported command")

    fake_formula_module(monkeypatch, render)
    document = replace(parse_text("A☃☃$bad$"), warnings=("Import warning.",))
    result = layout_document(document, LayoutSettings(), lambda char: DIAGONAL if char == "A" else None)
    assert len(result.pages[0].strokes) == 1 + 3 * 3
    assert result.pages[0].strokes[1][0] == result.pages[0].strokes[1][-1]
    assert result.warnings[0] == "Import warning."
    assert len(result.warnings) == 3
    assert "U+2603" in result.warnings[1]
    assert "'bad'" in result.warnings[2] and "unsupported command" in result.warnings[2]


def test_formula_module_can_be_absent(monkeypatch):
    monkeypatch.setitem(sys.modules, "wordplotter.vectors", None)
    result = layout_document(parse_text("$x$"), LayoutSettings(), fake_glyph)
    assert len(result.pages[0].strokes) == 3
    assert len(result.warnings) == 1
    assert "Could not render formula 'x'" in result.warnings[0]


def test_large_drawing_moves_to_next_page_and_scales_uniformly():
    drawing = VectorShape(60, 90, (((0, 0), (60, 90)),))
    document = DocumentInput((Block((Span("A"),)), Block(drawing=drawing), Block((Span("B"),))))
    settings = LayoutSettings(width_mm=18, height_mm=22, margin_mm=2, body_size_mm=4)
    result = layout_document(document, settings, fake_glyph)
    assert len(result.pages) == 3
    (x1, y1), (x2, y2) = result.pages[1].strokes[0]
    assert y1 == 2
    assert y2 == 20
    assert x2 - x1 == pytest.approx((y2 - y1) * 60 / 90)
    assert (x1 + x2) / 2 == pytest.approx(9)
    assert result.warnings == ()
    assert_inside_margins(result.pages, settings)


def test_horizontal_drawing_reserves_line_gap():
    drawing = VectorShape(4, 0, (((0, 0), (4, 0)),))
    document = DocumentInput((Block(drawing=drawing), Block((Span("A"),))))
    settings = LayoutSettings(width_mm=10, height_mm=10, margin_mm=1, body_size_mm=4, line_gap_mm=1)
    page, = layout_document(document, settings, fake_glyph).pages
    assert page.strokes == (((3, 1), (7, 1)), ((1, 2), (5, 6)))


def test_naturalness_is_parallel_safe_rigid_and_bounded():
    glyph = (((0, 0), (1, 0), (1, 1), (0, 1), (0, 0)), ((0, 0), (1, 1)))
    document = parse_text("笔" * 11)
    settings = LayoutSettings(
        width_mm=12, height_mm=12, margin_mm=1, body_size_mm=5, line_gap_mm=0, char_spacing_mm=0
    )

    def run(options):
        return layout_document(document, options, lambda _char: glyph)

    clean = run(settings)
    assert clean == run(replace(settings, seed=100))
    natural = replace(settings, naturalness=1)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(run, [natural] * 8))
    assert all(result == results[0] for result in results)
    assert results[0] != clean
    assert results[0] != run(replace(natural, seed=100))
    for page in results[0].pages:
        for square, diagonal in zip(page.strokes[::2], page.strokes[1::2], strict=True):
            side = dist(square[0], square[1])
            assert side == pytest.approx(dist(square[1], square[2]))
            assert dist(*diagonal) == pytest.approx(2 ** 0.5 * side)
            assert diagonal == (square[0], square[2])
    assert_inside_margins(results[0].pages, settings)


def test_large_glyphs_fit_tiny_pages_without_clipping():
    settings = LayoutSettings(width_mm=0.4, height_mm=0.3, margin_mm=0, body_size_mm=9)
    result = layout_document(parse_text("巨型"), settings, fake_glyph)
    assert len(result.pages) == 2
    assert result.pages[0].strokes[0][1] == pytest.approx((0.3, 0.3))
    assert_inside_margins(result.pages, settings)
