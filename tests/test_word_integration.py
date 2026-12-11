from base64 import b64decode
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.shared import Mm
from lxml import etree

from wordplotter.font import FONT_PRESETS, glyph
from wordplotter.grbl import GrblConfig, build_gcode
from wordplotter.layout import LayoutSettings, document_summary_text, layout_document, read_document
from wordplotter.model import Page, page_travel
from wordplotter.molecule import molecule_shape, reaction_shape
from wordplotter.project import ProjectState, load_project, save_project
from wordplotter.widgets import export_svg


_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
_RELATIONSHIP = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_SVG_EXTENSION = "http://schemas.microsoft.com/office/drawing/2016/SVG/main"
_PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/mFsAAAAASUVORK5CYII=")


def word_fixture(path: Path):
    document = Document()
    document.add_heading("本子左页测试", 1)
    document.add_paragraph("这是一段 Word 正文。下面是合并单元格和两种矢量图。")
    table = document.add_table(rows=3, cols=3)
    table.style = "Table Grid"
    table.cell(0, 0).merge(table.cell(0, 2)).text = "合并表头"
    for row, contents in enumerate((("时间", "项目", "备注"), ("上午", "样例", "保持可书写的边框")), 1):
        for column, text in enumerate(contents):
            table.cell(row, column).text = text
    document.add_paragraph("嵌入的单线 SVG")
    picture = document.add_picture(BytesIO(_PNG), width=Mm(42), height=Mm(18))
    svg_bytes = (b'<svg xmlns="http://www.w3.org/2000/svg" width="42mm" height="18mm" viewBox="0 0 42 18">'
                 b'<path d="M1 14 L14 2 L25 10 L40 3" fill="none" stroke="black"/>'
                 b'<circle cx="34" cy="11" r="3" fill="none" stroke="black"/></svg>')
    svg_part = Part(PackURI("/word/media/plotter-shape.svg"), "image/svg+xml", svg_bytes, document.part.package)
    relation = document.part.relate_to(svg_part, RELATIONSHIP_TYPE.IMAGE)
    blip = picture._inline.xpath(".//a:blip")[0]
    extensions = etree.SubElement(blip, f"{{{_DRAWING}}}extLst")
    extension = etree.SubElement(extensions, f"{{{_DRAWING}}}ext", uri="{96DAC541-7B7A-43D3-8B79-37D633B846F1}")
    etree.SubElement(extension, f"{{{_SVG_EXTENSION}}}svgBlip", {f"{{{_RELATIONSHIP}}}embed": relation})
    document.add_paragraph("原生 Word 椭圆形")
    run = document.add_paragraph().add_run()
    native = etree.fromstring(b'''<w:drawing xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
      xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
      xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
      xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">
      <wp:inline><wp:extent cx="1080000" cy="432000"/><wp:docPr id="2" name="Ellipse"/>
        <a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">
          <wps:wsp><wps:cNvSpPr/><wps:spPr>
            <a:xfrm><a:off x="0" y="0"/><a:ext cx="1080000" cy="432000"/></a:xfrm>
            <a:prstGeom prst="ellipse"><a:avLst/></a:prstGeom><a:noFill/>
            <a:ln><a:solidFill><a:srgbClr val="000000"/></a:solidFill></a:ln>
          </wps:spPr><wps:bodyPr/></wps:wsp>
        </a:graphicData></a:graphic>
      </wp:inline></w:drawing>''')
    run._element.append(native)
    document.save(path)


class WordIntegrationTests(TestCase):
    def test_chemistry_in_word_body_and_table_keeps_order_and_alignments(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "chemistry.docx"
            doc = Document()
            doc.add_heading("结构式", 1)
            paragraph = doc.add_paragraph()
            paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            paragraph.add_run("{{chem:")
            paragraph.add_run("CC(=O)O").bold = True
            paragraph.add_run("|34}}")
            doc.add_paragraph("反应式")
            doc.add_paragraph("{{rxn:CC(=O)O.CCO>>CC(=O)OCC.O|106|H+, Δ|eq}}")
            table = doc.add_table(rows=1, cols=2)
            table.cell(0, 0).text = "芳香环"
            table.cell(0, 1).text = "{{chem:c1ccccc1|24}}"
            doc.save(path)

            imported = read_document(path)
            title, acid, heading, reaction, grid = imported.blocks
            self.assertEqual(title.spans[0].text, "结构式")
            self.assertEqual(acid.alignment, "right")
            self.assertEqual(acid.drawing, molecule_shape("CC(=O)O", 34))
            self.assertEqual(heading.spans[0].text, "反应式")
            self.assertEqual(reaction.drawing, reaction_shape("CC(=O)O.CCO>>CC(=O)OCC.O", 106,
                                                              conditions="H+, Δ", reversible=True))
            self.assertEqual(grid.table.cells[1].blocks[0].drawing, molecule_shape("c1ccccc1", 24))
            self.assertEqual(document_summary_text(imported).count("[化学结构图]"), 3)
            self.assertFalse(imported.warnings)
            state = ProjectState("", imported, (), (), LayoutSettings())
            project_file = Path(temporary) / "chemistry.paperplot"
            save_project(project_file, state)
            self.assertEqual(load_project(project_file), state)

        result = layout_document(imported, state.settings, glyph)
        self.assertFalse(result.warnings)
        self.assertTrue(all(page.strokes for page in result.pages))

    def test_bad_chemistry_marker_produces_warning_and_retains_source(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "bad-chemistry.docx"
            doc = Document()
            bad = ("{{rxn:CCO>>CC=O|80|条件|bad}}", "如下 {{chem:CCO}}", "{{chem:CCO|500}}")
            for marker in bad:
                doc.add_paragraph(marker)
            doc.save(path)
            imported = read_document(path)
        self.assertEqual(tuple(block.spans[0].text for block in imported.blocks), bad)
        self.assertEqual(len(imported.warnings), 3)

    def test_exported_molecule_svg_embeds_in_word_with_its_plot_paths(self):
        with TemporaryDirectory() as temporary:
            source = Path(temporary) / "benzene.svg"
            figure = molecule_shape("c1ccccc1", 36)
            export_svg(Page(figure.width_mm, figure.height_mm, figure.strokes), source)
            doc = Document()
            picture = doc.add_picture(BytesIO(_PNG), width=Mm(30), height=Mm(26))
            part = Part(PackURI("/word/media/benzene.svg"), "image/svg+xml", source.read_bytes(), doc.part.package)
            rel = doc.part.relate_to(part, RELATIONSHIP_TYPE.IMAGE)
            blip = picture._inline.xpath(".//a:blip")[0]
            ext_list = etree.SubElement(blip, f"{{{_DRAWING}}}extLst")
            ext = etree.SubElement(ext_list, f"{{{_DRAWING}}}ext", uri="{96DAC541-7B7A-43D3-8B79-37D633B846F1}")
            etree.SubElement(ext, f"{{{_SVG_EXTENSION}}}svgBlip", {f"{{{_RELATIONSHIP}}}embed": rel})
            target = source.with_suffix(".docx")
            doc.save(target)
            imported = read_document(target)
        block, = imported.blocks
        self.assertEqual(len(block.drawing.strokes), len(figure.strokes))
        self.assertAlmostEqual(block.drawing.width_mm, 30, places=3)

    def test_table_and_both_vector_formats_survive_project_and_rotated_export(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "with-tables-and-vectors.docx"
            word_fixture(fixture)
            imported = read_document(fixture)
            self.assertEqual(sum(block.table is not None for block in imported.blocks), 1)
            self.assertEqual(sum(block.drawing is not None for block in imported.blocks), 2, imported.warnings)
            settings = LayoutSettings(rotation=180, font_preset=FONT_PRESETS[-1][0])
            state = ProjectState(text="", document=imported, drawings=(), drawing_names=(), settings=settings)
            project_file = root / "left.paperplot"
            save_project(project_file, state)
            restored = load_project(project_file)
            self.assertEqual(restored, state)

        result = layout_document(restored.document, restored.settings, lambda char: glyph(char, restored.settings.font_preset))
        page, = result.pages
        self.assertEqual(page.origin_mm, (150, 183))
        self.assertGreater(len(page.strokes), 100)
        self.assertEqual(page_travel(page).right, 0)
        self.assertEqual(page_travel(page).toward, 0)
        lines = build_gcode(page, GrblConfig())
        self.assertTrue(lines[5].startswith("G0 X-"), lines[5])
        self.assertNotIn("Y-", lines[5])
        self.assertEqual(lines[-2:], ("G90G0 X0.000Y0.000", "G1G90 Z0.0F10000"))
