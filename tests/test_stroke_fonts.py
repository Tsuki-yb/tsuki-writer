import json

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from wordplotter.app import Workbench
from wordplotter.font import glyph
from wordplotter.font_dialog import HandwritingDialog
from wordplotter.project import load_project, save_project
from wordplotter.stroke_fonts import FontLibrary, import_font, make_font, save_font


def test_penplot_import_preserves_advance_and_source_notice(tmp_path):
    path = tmp_path / "线条.psf"
    path.write_text("""#psf 1
# A deliberately small stroke-font fixture.
name 线条
family lines
author Tsuki Writer tests
size 100
type 0
glyph 0x0020 adv=20
glyph 0x0041 A adv=70
m 3 -4
l 28 -87
l 56 -4
m 18 -40
l 39 -40
""", encoding="utf-8")
    font = import_font(path)
    assert set(font.glyphs) == {"A"}
    assert "Tsuki Writer tests" in font.notice
    assert font.layout_glyph("A").advance_em == .7
    assert font.resolve("日")[1] == "fallback"


def test_personal_font_keeps_samples_and_learns_new_glyphs(tmp_path):
    samples = {char: tuple(tuple((.08 + .6 * x + .08 * y, .09 + .75 * y) for x, y in stroke)
                           for stroke in glyph(char)) for char in "日月木"}
    samples["𠀀"] = (((.2, .45), (.8, .45)),)
    font = make_font("我的笔迹", samples, personal=True)
    assert font.resolve("日") == (font.glyphs["日"], "sample")
    assert font.resolve("𠀀") == (samples["𠀀"], "sample")
    generated, method = font.resolve("国")
    assert method == "learned" and generated != glyph("国")
    assert tuple(map(len, generated)) == tuple(map(len, glyph("国")))
    assert font.resolve("A")[1] == "fallback"
    path = tmp_path / "hand.twfont"
    save_font(path, font)
    restored = import_font(path)
    assert restored.ref == font.ref
    assert restored.resolve("国") == (generated, "learned")


def test_personal_font_from_020_keeps_its_fingerprint_and_learned_strokes(tmp_path):
    samples = {char: tuple(tuple((.10 + .68 * x, .10 + .75 * y) for x, y in stroke)
                           for stroke in glyph(char)) for char in "日月木"}
    original = tmp_path / "first-personal-font.twfont"
    original.write_text(json.dumps({"format": "tsuki-strokes", "version": 1, "name": "旧字库验证", "personal": True,
                                    "glyphs": samples, "advances": {}}), encoding="utf-8")
    old = import_font(original)
    assert old.ref.key == "ac353c7ca498db0bc832d3811e4860dc0a51e7a691b72f5b26c3b08a465aa70c"
    strokes, origin = old.resolve("国")
    assert origin == "learned" and len(strokes) == 8
    assert strokes[0][0] == pytest.approx((.2542545556384319, .21792012349849854))
    renewed = make_font(old.name, old.glyphs, personal=True)
    assert renewed.ref.key != old.ref.key
    exported = tmp_path / "updated.twfont"
    save_font(exported, renewed)
    assert json.loads(exported.read_bytes())["version"] == 2
    assert import_font(exported).resolve("国") == renewed.resolve("国")


def test_relink_can_use_renamed_copy_when_original_copy_is_damaged(tmp_path):
    library = FontLibrary(tmp_path)
    glyphs = {"月": (((.1, .2), (.6, .8)),)}
    original = library.add(make_font("项目原字库", glyphs))
    original_file, = tmp_path.glob("*.twfont")
    original_file.write_text("damaged", encoding="utf-8")
    relinked = library.add(make_font("重命名的原字体", glyphs))
    assert relinked.key == original.key
    assert library.load(original).ref == relinked


def wait_until(predicate):
    for _ in range(350):
        if predicate():
            return
        QTest.qWait(10)
    raise AssertionError("Waiting for the font or preview timed out")


def test_handwriting_dialog_can_capture_create_and_reopen_samples():
    application = QApplication.instance() or QApplication([])
    dialog = HandwritingDialog(None)
    dialog.show()
    application.processEvents()
    chars = []
    for index in range(3):
        chars.append(dialog.char)
        start = QPoint(dialog.canvas.width() // 2 - 35 + index * 5, 70)
        finish = QPoint(dialog.canvas.width() // 2 + 24, 167)
        QTest.mousePress(dialog.canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseRelease(dialog.canvas, Qt.MouseButton.LeftButton, pos=finish)
        if index < 2:
            dialog.next_char.click()
    assert dialog.generate.isEnabled()
    dialog.generate.click()
    assert set(dialog.font.glyphs) == set(chars)
    assert dialog.font.personal
    reopened = HandwritingDialog(None, dialog.font)
    reopened.character.setText(chars[0])
    reopened.use_char.click()
    assert reopened.canvas.strokes == [list(stroke) for stroke in dialog.font.glyphs[chars[0]]]
    reopened.close()


def test_imported_font_reopens_projects_and_missing_font_blocks_plot(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr("wordplotter.app.list_ports", lambda: [])
    font = make_font("矩形体", {"月": (((.1, .2), (.2, .8), (.6, .8), (.6, .2), (.1, .2)),)})
    imported = tmp_path / "source.twfont"
    save_font(imported, font)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: ([str(imported)], ""))
    library_path = tmp_path / "library"
    first = Workbench(fonts_path=library_path)
    second = Workbench(fonts_path=tmp_path / "empty-library")
    try:
        first.editor.setPlainText("月")
        first._import_font()
        wait_until(lambda: first.result and not first.preview_dirty and first._font_reference() == font.ref)
        original = first._page()
        assert len(original.strokes) == 1
        project = tmp_path / "月份.paperplot"
        save_project(project, first._current_project())
        state = load_project(project)
        assert state.font_ref == font.ref
        second._restore_project(state, project)
        wait_until(lambda: "缺少字库" in second.footer.text())
        assert not second.run_button.isEnabled() and not second.export_button.isEnabled()
        another = tmp_path / "other.twfont"
        save_font(another, make_font("同名文件试验", {"月": (((.1, .2), (.8, .8)),)}))
        warnings = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(another), ""))
        second._relink_font()
        wait_until(lambda: warnings)
        assert "笔画版本不同" in warnings[0]
        assert second._font_reference() == state.font_ref
        assert not second.run_button.isEnabled()
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(imported), ""))
        second._relink_font()
        wait_until(lambda: second.result and not second.preview_dirty)
        assert not second.project_dirty
        assert second._page().strokes == original.strokes
        saved = FontLibrary(library_path).load(state.font_ref)
        assert saved.strokes("月") == font.strokes("月")
    finally:
        for window in (first, second):
            window._mark_saved()
            window.close()
        application.processEvents()


def test_font_batch_import_keeps_other_fonts_when_one_file_fails(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr("wordplotter.app.list_ports", lambda: [])
    first, second = (make_font(name, {"月": (((.1, .2), (x, .8)),)})
                     for name, x in (("第一套", .3), ("第二套", .6)))
    left, bad, right = (tmp_path / file for file in ("first.twfont", "invalid.twfont", "second.twfont"))
    save_font(left, first)
    save_font(right, second)
    bad.write_text("invalid JSON", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: ([str(left), str(bad), str(right)], ""))
    details = []
    monkeypatch.setattr(QMessageBox, "exec", lambda dialog: details.append(dialog.detailedText()))
    window = Workbench(fonts_path=tmp_path / "library")
    try:
        window._import_font()
        wait_until(lambda: window.result and not window.preview_dirty and bool(details))
        assert "invalid.twfont" in details[0]
        assert window._font_reference() == first.ref
        assert set(window.font_library.entries()) == {first.ref, second.ref}
    finally:
        window._mark_saved()
        window.close()
        application.processEvents()
