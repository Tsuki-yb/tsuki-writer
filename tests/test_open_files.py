from pathlib import Path

import pytest
from docx import Document
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from rdkit import Chem

from wordplotter import __main__
from wordplotter.app import Workbench
from wordplotter.font import glyph
from wordplotter.layout import LayoutSettings
from wordplotter.project import ProjectState, save_project
from wordplotter.stroke_fonts import make_font, save_font
from wordplotter.update_dialog import UpdateMonitor


def wait_for_idle(window):
    for _ in range(250):
        if window.document_job is None and window.result is not None and not window.preview_dirty:
            return
        QTest.qWait(20)
    pytest.fail("The opened file did not finish laying out")


@pytest.fixture
def workbench(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    monkeypatch.setattr("wordplotter.app.list_ports", lambda: [])
    window = Workbench(fonts_path=tmp_path / "字体")
    try:
        yield window
    finally:
        window.pool.waitForDone(5000)
        app.processEvents()
        window._mark_saved()
        window.close()
        app.processEvents()


@pytest.mark.parametrize("extension", [".txt", ".MD", ".docx"])
def test_open_document_as_startup_file(workbench, tmp_path, extension):
    path = tmp_path / f"我的 试写{extension}"
    if extension == ".docx":
        document = Document()
        document.add_paragraph("青山绿水")
        document.save(path)
    else:
        path.write_text("青山绿水", encoding="utf-8")
    workbench.open_path(path, startup=True)
    wait_for_idle(workbench)
    assert workbench.document is not None
    assert workbench.source_name.text() == path.name
    assert "青山绿水" in workbench.editor.toPlainText()
    assert workbench.result.pages[0].strokes


@pytest.mark.parametrize("extension", [".svg", ".mol"])
def test_open_drawing_starts_with_empty_document(workbench, tmp_path, extension):
    path = tmp_path / f"我的 图形{extension}"
    if extension == ".svg":
        path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
                        '<path d="M 2 2 L 18 18" fill="none" stroke="black"/></svg>', encoding="utf-8")
    else:
        path.write_text(Chem.MolToMolBlock(Chem.MolFromSmiles("CCO")), encoding="utf-8")
    workbench.open_path(path, startup=True)
    wait_for_idle(workbench)
    assert workbench.editor.toPlainText() == ""
    assert workbench.drawing_names == [path.stem]
    assert workbench.drawings[0].strokes


def test_open_font_selects_imported_font(workbench, tmp_path):
    path = tmp_path / "个人 字库.twfont"
    font = make_font("参考字库", {"月": glyph("月")})
    save_font(path, font)
    workbench.open_path(path, startup=True)
    wait_for_idle(workbench)
    assert workbench._font_reference() == font.ref
    assert workbench.font_library.load(font.ref).glyphs == font.glyphs


def test_open_windows_restores_separate_projects(monkeypatch, tmp_path, workbench):
    paths = []
    for text, height in (("第一份", 183), ("第二份", 210)):
        path = tmp_path / f"{text} 月书.paperplot"
        save_project(path, ProjectState(text=text, document=None, drawings=(), drawing_names=(),
                                       settings=LayoutSettings(height_mm=height)))
        paths.append(str(path))
    monkeypatch.setattr(__main__, "Workbench", lambda: Workbench(fonts_path=tmp_path / "fonts"))
    monitor = UpdateMonitor()
    windows = __main__.open_windows(paths, monitor)
    try:
        for window, path, height in zip(windows, paths, (183, 210)):
            wait_for_idle(window)
            assert window.project_path == Path(path)
            assert window.paper_height.value() == height
            assert not window.project_dirty and window.result.pages[0].strokes
        assert windows[0].editor.toPlainText() != windows[1].editor.toPlainText()
    finally:
        for window in windows:
            window._mark_saved()
            window.close()
        QApplication.processEvents()


def test_invalid_path_preserves_current_project(workbench, tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    original = workbench.editor.toPlainText()
    bad = tmp_path / "损坏纸迹.paperplot"
    bad.write_text("invalid", encoding="utf-8")
    workbench.open_path(bad, startup=True)
    workbench.open_path(tmp_path / "不存在.paperplot", startup=True)
    assert workbench.editor.toPlainText() == original
    assert len(warnings) == 2
