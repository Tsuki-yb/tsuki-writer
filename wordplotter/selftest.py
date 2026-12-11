"""Check an installed build without showing a window or opening a serial port."""

import json
import os
import traceback
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QEventLoop, QLibraryInfo, QPluginLoader, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication
from docx import Document

from . import __version__
from .app import ASSETS, PROJECT_DIR, Workbench
from .font import glyph
from .layout import LayoutSettings, layout_document, read_document
from .molecule import molecule_shape
from .project import export_pages, load_project
from .stroke_fonts import FontLibrary, import_font, make_font, save_font
from .svg_import import import_svg


def run(report: Path) -> int:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    result = {"version": __version__, "ok": False}
    try:
        app = QApplication(["TsukiWriter"])
        window = Workbench()
        window.show()
        loop = QEventLoop()
        poll = QTimer()
        poll.timeout.connect(lambda: loop.quit() if window.result is not None else None)
        poll.start(50)
        QTimer.singleShot(10_000, loop.quit)
        loop.exec()
        poll.stop()
        if not window.result or not window.result.pages or not window.result.pages[0].strokes:
            raise RuntimeError("The startup example did not render")
        if window.brand_icon.pixmap(32, 32).isNull() or QPixmap(str(ASSETS / "moon-paper.webp")).isNull():
            raise RuntimeError("The SVG icon or WebP artwork could not be decoded")
        if os.name == "nt":
            plugins = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath))
            windows = QPluginLoader(str(plugins / "platforms" / "qwindows.dll"))
            if not windows.load():
                raise RuntimeError(f"The Windows Qt platform plugin could not load: {windows.errorString()}")
        if not glyph("月") or not glyph("書"):
            raise RuntimeError("The bundled Chinese stroke data is missing")

        sample = load_project(PROJECT_DIR / "examples" / "左页_表格与矢量图.paperplot")
        if not sample.document or not sample.document.blocks:
            raise RuntimeError("The bundled project example is empty")
        shape = import_svg(PROJECT_DIR / "examples" / "矢量测试图.svg").shape
        if not shape.strokes or not molecule_shape("Cn1c(=O)c2c(ncn2C)n(C)c1=O").strokes:
            raise RuntimeError("An SVG or RDKit stroke generator returned no paths")

        with TemporaryDirectory(dir=report.parent, prefix="tw-self-test-") as temporary:
            root = Path(temporary)
            samples = {char: tuple(tuple((.10 + .68 * x, .10 + .75 * y) for x, y in stroke)
                                   for stroke in glyph(char)) for char in "日月木"}
            personal = make_font("测试笔迹", samples, personal=True)
            font_path = root / "personal.twfont"
            save_font(font_path, personal)
            library = FontLibrary(root / "fonts")
            restored = library.load(library.add(import_font(font_path)))
            if restored.ref != personal.ref or restored.style_revision != 2 or restored.resolve("国")[1] != "learned":
                raise RuntimeError("The portable personal stroke font did not round-trip")
            medians = root / "graphics.jsonl"
            medians.write_text(json.dumps({"character": "中", "medians": [[[512, 800], [512, 80]]]}) + "\n",
                               encoding="utf-8")
            if import_font(medians).resolve("中")[1] != "font":
                raise RuntimeError("The median stroke font could not be imported")
            path = root / "试写.docx"
            docx = Document()
            docx.add_heading("月书测试", level=1)
            docx.add_paragraph("正文换行与化学结构。" * 6)
            docx.add_paragraph("{{chem:CC(=O)O|28}}")
            table = docx.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "表格"
            table.cell(1, 1).text = "乙酸"
            docx.save(path)
            document = read_document(path)
            layout = layout_document(document, LayoutSettings(), restored.layout_glyph)
            if not layout.pages or layout.warnings:
                raise RuntimeError(f"Word layout failed: {layout.warnings}")
            svg, *_ = export_pages(layout.pages, root / "svg", "svg")
            gcode, *_ = export_pages(layout.pages, root / "gcode", "gcode")
            if "<path" not in svg.read_text(encoding="utf-8") or "G1" not in gcode.read_text(encoding="ascii"):
                raise RuntimeError("The layout did not export drawing commands")
        window.close()
        app.processEvents()
        result.update(ok=True, pages=len(layout.pages), strokes=sum(len(page.strokes) for page in layout.pages),
                      personal_font_samples=len(samples))
    except Exception:
        result["error"] = traceback.format_exc()
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if result["ok"] else 1
