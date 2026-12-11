from dataclasses import replace

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.shared import Mm

from wordplotter import word_vectors
from wordplotter.layout import LayoutSettings, Span, document_summary_text, layout_document, read_document
from wordplotter.model import VectorShape, rotate_page
from wordplotter.project import ProjectState, load_project, save_project


def read_word(word, tmp_path):
    path = tmp_path / "table.docx"
    word.save(path)
    return read_document(path)


def glyph(char):
    return (((0., 0.), (1., (ord(char) - ord("A") + 1) / 30)),)


def letters(page):
    result = []
    for (x1, y1), (x2, y2) in page.strokes:
        if x1 != x2 and y1 != y2:
            result.append(chr(round(30 * (y2 - y1) / (x2 - x1)) + ord("A") - 1))
    return "".join(result)


def test_rectangular_merge_preserves_grid_proportions_and_draws_each_edge_once(tmp_path):
    word = Document()
    table = word.add_table(rows=3, cols=3)
    for column, width in zip(table.columns, (20, 40, 40)):
        column.width = Mm(width)
    table.cell(0, 0).merge(table.cell(1, 1)).text = "W" * 24
    table.cell(0, 2).text = "X"
    table.cell(1, 2).text = "Y"
    for cell, char in zip(table.rows[2].cells, "LMN"):
        cell.text = char

    document = read_word(word, tmp_path)
    block, = document.blocks
    assert block.table.row_count == 3
    merged = block.table.cells[0]
    assert (merged.row_span, merged.column_span) == (2, 2)
    assert merged.blocks[0].spans == (Span("W" * 24),)
    settings = LayoutSettings(width_mm=104, height_mm=40, margin_mm=2, body_size_mm=4,
                              line_gap_mm=1, char_spacing_mm=0)
    result = layout_document(document, settings, glyph)
    page, = result.pages
    assert result.warnings == ()
    assert sorted(letters(page)) == sorted("W" * 24 + "XYLMN")

    vertical = sorted((x1, y1, y2) for (x1, y1), (x2, y2) in page.strokes if x1 == x2)
    assert len(vertical) == 4
    for actual, expected in zip(vertical, ((2, 2, 20), (22, 14, 20), (62, 2, 20), (102, 2, 20))):
        assert actual == pytest.approx(expected, abs=0.02)
    horizontal = sorted((y1, x1, x2) for (x1, y1), (x2, y2) in page.strokes if y1 == y2)
    assert len(horizontal) == 4
    for actual, expected in zip(horizontal, ((2, 2, 102), (8, 62, 102), (14, 2, 102), (20, 2, 102))):
        assert actual == pytest.approx(expected, abs=0.02)
    wrapped = [(x1, y1) for (x1, y1), (x2, y2) in page.strokes if x1 < 61 and x1 != x2 and y1 != y2 and y1 < 14]
    assert sorted({y for _, y in wrapped}) == [3, 8]


def test_table_pages_repeat_marked_header_and_follow_body_order(tmp_path):
    word = Document()
    word.add_paragraph("P")
    table = word.add_table(rows=8, cols=2)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    for row, value in zip(table.rows, "ABCDEFGH"):
        row.cells[0].text = value
    word.add_paragraph("Z")

    document = read_word(word, tmp_path)
    assert [block.role for block in document.blocks] == ["body", "table", "body"]
    assert document_summary_text(document).splitlines() == ["P", *(f"{char}\t" for char in "ABCDEFGH"), "Z"]
    settings = LayoutSettings(width_mm=35, height_mm=21, margin_mm=1, body_size_mm=3, line_gap_mm=1)
    result = layout_document(document, settings, glyph)
    assert [letters(page) for page in result.pages] == ["PABC", "ADE", "AFG", "AHZ"]
    assert result.warnings == ()
    rotated = layout_document(document, replace(settings, rotation=90), glyph)
    assert rotated.pages == tuple(rotate_page(page, 90) for page in result.pages)


def test_tall_merge_and_oversized_row_keep_all_text(tmp_path):
    word = Document()
    table = word.add_table(rows=5, cols=2)
    table.cell(0, 0).merge(table.cell(4, 0)).text = "W" * 90
    for row, char in zip(table.rows, "ABCDE"):
        row.cells[1].text = char
    table.add_row().cells[1].text = "X" * 90
    settings = LayoutSettings(width_mm=28, height_mm=18, margin_mm=1, body_size_mm=3, line_gap_mm=1)

    result = layout_document(read_word(word, tmp_path), settings, glyph)
    assert len(result.pages) > 2
    assert sorted("".join(map(letters, result.pages))) == sorted("W" * 90 + "ABCDE" + "X" * 90)
    assert any("merge was continued" in warning for warning in result.warnings)
    assert any("scaled to fit" in warning for warning in result.warnings)
    assert all(1 <= x <= 27 and 1 <= y <= 17 for page in result.pages for stroke in page.strokes for x, y in stroke)


def test_nested_table_is_reported_and_its_text_stays_in_the_parent_cell(tmp_path):
    word = Document()
    cell = word.add_table(rows=1, cols=1).cell(0, 0)
    cell.paragraphs[0].text = "Before"
    nested = cell.add_table(rows=1, cols=2)
    nested.cell(0, 0).text = "Nested left"
    nested.cell(0, 1).text = "Nested right"
    cell.paragraphs[-1].text = "After"

    document = read_word(word, tmp_path)
    assert document_summary_text(document) == "Before Nested left Nested right After"
    assert document.warnings == ("A nested Word table was flattened within its parent cell.",)


def test_cell_content_order_and_project_retention(tmp_path, monkeypatch):
    shape = VectorShape(8, 6, (((0, 0), (8, 6)),))
    calls = []

    def drawing(element, part):
        calls.append((element.tag.rsplit("}", 1)[-1], str(part.partname)))
        return shape, ()

    monkeypatch.setattr(word_vectors, "extract_word_drawing", drawing)
    word = Document()
    word.add_paragraph("Outside before")
    row = word.add_table(rows=1, cols=2).rows[0]
    row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    paragraph = row.cells[0].paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = paragraph.add_run("Before")
    alternate = parse_xml('''<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
        xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
      <mc:Choice Requires="w"><w:drawing/></mc:Choice><mc:Fallback><w:pict/></mc:Fallback>
    </mc:AlternateContent>''')
    run._element.append(alternate)
    run.add_text("After")
    row.cells[1].paragraphs[0]._p.append(parse_xml('''
        <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
          <m:r><m:t>x</m:t></m:r>
        </m:oMath>'''))
    word.add_paragraph("Outside after")

    document = read_word(word, tmp_path)
    cell = document.blocks[1].table.cells[0]
    before, vector, after = cell.blocks
    assert before.spans == (Span("Before"),) and before.alignment == "right"
    assert vector.drawing == shape
    assert after.spans == (Span("After"),) and after.alignment == "right"
    assert calls == [("drawing", "/word/document.xml")]
    assert document_summary_text(document) == "Outside before\nBefore [Vector drawing] After\t$x$\nOutside after"

    settings = LayoutSettings(rotation=270, font_preset="compact")
    state = ProjectState(text="", document=document, drawings=(), drawing_names=(), settings=settings)
    path = tmp_path / "table.paperplot"
    save_project(path, state)
    assert load_project(path) == state
