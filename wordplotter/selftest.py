"""Check an installed build without showing a window or opening a serial port."""

import json
import os
import traceback
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QEventLoop, QLibraryInfo, QPluginLoader, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication
from docx import Document

from . import __version__
from .app import ASSETS, PROJECT_DIR, Workbench
from .font import glyph
from .grbl import GrblConfig, GrblError
from .plot_worker import stream_page
from .layout import LayoutSettings, layout_document, read_document
from .molecule import molecule_shape
from .project import export_pages, load_project
from .paper_dialog import PaperSampleDialog
from .paper_samples import sheet_svg
from .stroke_fonts import FontLibrary, import_font, learn_personal_font, make_font, save_font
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
        if (not window.result or len(window.result.pages) != 1 or not window.result.pages[0].strokes
                or window.result.warnings or "作者 Tsuki" not in window.editor.toPlainText().splitlines()):
            raise RuntimeError("The startup feature guide must render with its byline on one page")
        if window.brand_icon.pixmap(32, 32).isNull() or QPixmap(str(ASSETS / "moon-paper.webp")).isNull():
            raise RuntimeError("The SVG icon or WebP artwork could not be decoded")
        if os.name == "nt":
            plugins = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath))
            windows = QPluginLoader(str(plugins / "platforms" / "qwindows.dll"))
            if not windows.load():
                raise RuntimeError(f"The Windows Qt platform plugin could not load: {windows.errorString()}")
        if not glyph("月") or not glyph("書"):
            raise RuntimeError("The bundled Chinese stroke data is missing")
        # Exercise frozen multiprocessing including the error return path. An
        # empty port is rejected at preflight, before creating a serial handle.
        context = get_context("spawn")
        try:
            stream_page(window.result.pages[0], GrblConfig(port=""), confirmed=True,
                        cancel=context.Event(), pause=context.Event(),
                        on_phase=lambda _: None, on_progress=lambda *_: None)
        except GrblError as error:
            if "A serial port and positive baud rate are required" not in str(error):
                raise
        else:
            raise RuntimeError("The serial worker accepted an empty port")
        if (PROJECT_DIR / "examples" / "纸面采样-P1.svg").read_text(encoding="utf-8") != sheet_svg():
            raise RuntimeError("The printable paper form and the input layout differ")
        paper = PaperSampleDialog(window)
        if paper.confirm.isEnabled():
            raise RuntimeError("The paper importer accepted an empty reference sheet")
        paper.close()

        sample_path = PROJECT_DIR / "examples" / "左页_表格与矢量图.paperplot"
        sample = load_project(sample_path)
        if not sample.document or not sample.document.blocks:
            raise RuntimeError("The bundled project example is empty")
        window.open_path(sample_path, startup=True)
        poll.start(50)
        QTimer.singleShot(10_000, loop.quit)
        loop.exec()
        poll.stop()
        if (window.project_path != sample_path or window.document != sample.document
                or window.project_dirty or not window.result or not window.result.pages[0].strokes):
            raise RuntimeError("The project startup entry point did not restore the example")
        shape = import_svg(PROJECT_DIR / "examples" / "矢量测试图.svg").shape
        if not shape.strokes or not molecule_shape("Cn1c(=O)c2c(ncn2C)n(C)c1=O").strokes:
            raise RuntimeError("An SVG or RDKit stroke generator returned no paths")

        with TemporaryDirectory(dir=report.parent, prefix="tw-self-test-") as temporary:
            root = Path(temporary)
            samples = {char: tuple(tuple((.10 + .68 * x, .10 + .75 * y) for x, y in stroke)
                                   for stroke in glyph(char)) for char in "日月木"}
            samples["日"] = (((.18, .22), (.72, .21), (.74, .75), (.19, .75),
                              (.18, .22), (.19, .46), (.71, .46)),)
            personal = learn_personal_font(make_font("测试笔迹", samples, personal=True), characters="国明林")
            font_path = root / "personal.twfont"
            save_font(font_path, personal)
            library = FontLibrary(root / "fonts")
            restored = library.load(library.add(import_font(font_path)))
            if (restored.ref != personal.ref or restored.style_revision != 6
                    or restored.sample_glyphs != personal.sample_glyphs
                    or any(restored.resolve(c)[1] != "styled" for c in "日明湖")
                    or restored.strokes("日") == restored.sample_glyphs["日"]):
                raise RuntimeError("The portable personal stroke font did not round-trip")
            medians = root / "graphics.jsonl"
            medians.write_text(json.dumps({"character": "中", "medians": [[[512, 800], [512, 80]]]}) + "\n",
                               encoding="utf-8")
            if import_font(medians).resolve("中")[1] != "font":
                raise RuntimeError("The median stroke font could not be imported")
            path = root / "试写.docx"
            docx = Document()
            docx.add_heading("日月", level=1)
            docx.add_paragraph("林明木" * 12)
            docx.add_paragraph("{{chem:CC(=O)O|28}}")
            table = docx.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "林"
            table.cell(1, 1).text = "木"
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
                      personal_font_samples=len(samples), project_open=True)
    except Exception:
        result["error"] = traceback.format_exc()
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if result["ok"] else 1
