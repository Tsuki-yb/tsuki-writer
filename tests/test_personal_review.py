from time import monotonic, sleep

import pytest
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel

from wordplotter.app import Workbench
from wordplotter.font_dialog import FontPreviewDialog, HandwritingDialog
from wordplotter.handwriting_sampling import document_practice_plan
from wordplotter.stroke_fonts import FontLibrary, compose_legacy_ink_font, learn_personal_font, make_font


INK = (((.11, .18), (.33, .21), (.36, .51)),)
LEFT = Qt.MouseButton.LeftButton


@pytest.fixture
def app():
    application = QApplication.instance() or QApplication(["personal-review", "-platform", "offscreen"])
    assert application.platformName() == "offscreen"
    return application


@pytest.fixture
def source():
    raw = make_font("试写", {char: INK for char in "日月木"})
    return compose_legacy_ink_font(raw, characters="明林")


def write_sample(dialog):
    canvas = dialog.review_canvas
    frame = canvas._frame()
    points = [(frame.topLeft() + QPointF(x * frame.width(), y * frame.height())).toPoint()
              for x, y in ((.18, .65), (.34, .67), (.29, .78), (.40, .73))]
    QTest.mousePress(canvas, LEFT, pos=points[0])
    QTest.mouseMove(canvas, points[1])
    QTest.mouseRelease(canvas, LEFT, pos=points[2])
    QTest.mouseClick(canvas, LEFT, pos=points[3])
    expected = tuple(tuple(canvas._normal_point(QPointF(p)) for p in path)
                     for path in (points[:3], points[3:]))
    assert tuple(map(tuple, canvas.strokes)) == expected
    return expected


def test_blind_cancel_and_keep_return_to_same_selection(app, source, tmp_path):
    library = FontLibrary(tmp_path)
    ref = library.add(source)
    file, = tmp_path.glob("*.twfont")
    saved = file.read_bytes()
    dialog = FontPreviewDialog(None, library.load(ref), "日明 火")
    dialog.show()
    app.processEvents()
    try:
        dialog.preview.setCurrentRow(1)
        dialog.compare.click()
        for key_cancel in (True, False):
            QTest.mouseClick(dialog.review, LEFT)
            assert not any(widget.isVisible() for widget in (dialog.standard_preview, dialog.preview, dialog.donors))
            assert dialog.review_canvas.isVisible() and not dialog.review_canvas.strokes
            assert dialog.review_selector.currentText() == "明"
            assert not dialog.finish_review.isEnabled()
            written = write_sample(dialog)
            assert not dialog.review_selector.isEnabled()
            if key_cancel:
                QTest.keyClick(dialog.review_canvas, Qt.Key.Key_Escape)
            else:
                QTest.mouseClick(dialog.finish_review, LEFT)
                app.processEvents()
                pair = dialog.comparison
                assert pair.isVisible() and pair.written == written and pair.composed == source.glyphs["明"]
                assert source.layout_glyph("明") != pair.composed
                captions = [label.text() for label in dialog.findChildren(QLabel) if label.isVisible()]
                assert "「明」本次亲写 · 2 笔" in captions
                assert "「明」部件组字 · 2 笔" in captions
                assert "重组所用原始字样：日、月" in captions
                # Verify actual painted ink at both cells' capture coordinates after resizing.
                dialog.resize(860, 470)
                app.processEvents()
                pixmap = pair.grab()
                image = pixmap.toImage()
                half = pair.width() / 2
                side = min(half, pair.height()) - 16
                for column, ink in enumerate((written, source.glyphs["明"])):
                    for path in ink:
                        for x, y in path:
                            px = (column * half + (half - side) / 2 + x * side) * pixmap.devicePixelRatio()
                            py = ((pair.height() - side) / 2 + y * side) * pixmap.devicePixelRatio()
                            pixel = image.pixelColor(round(px), round(py))
                            assert pixel.green() > pixel.red() + 30
                QTest.mouseClick(dialog.keep_font, LEFT)
            assert dialog.preview.isVisible() and dialog.standard_preview.isVisible() and dialog.donors.isVisible()
            assert dialog.preview.currentRow() == 1 and dialog.rewrite_char == ""
            assert library.entries() == (ref,) and file.read_bytes() == saved
    finally:
        dialog.close()


def test_choose_a_composed_glyph_without_previewing_it(app, source):
    dialog = FontPreviewDialog(None, source, "日")
    dialog.show()
    app.processEvents()
    try:
        assert dialog.preview.count() == 1 and dialog.preview.currentItem().text() == "日"
        QTest.mouseClick(dialog.review, LEFT)
        picker = dialog.review_selector
        assert [picker.itemText(i) for i in range(picker.count())] == ["明", "林"]
        picker.setCurrentText("林")
        written = write_sample(dialog)
        QTest.mouseClick(dialog.finish_review, LEFT)
        assert dialog.comparison.composed == source.glyphs["林"]
        assert dialog.comparison.written == written
        QTest.mouseClick(dialog.keep_font, LEFT)
        assert dialog.preview.currentItem().text() == "日"
    finally:
        dialog.close()

    originals = FontPreviewDialog(None, make_font("原样", {"日": INK}), "日")
    assert not originals.review.isEnabled()
    originals.close()


def drive_modal(monkeypatch, cls, interact):
    """Run the real dialog event loop and propagate failures from the timer callback."""
    def run(dialog):
        failures = []

        def drive():
            try:
                interact(dialog)
            except Exception as error:
                failures.append(error)
            finally:
                if dialog.isVisible():
                    dialog.done(QDialog.DialogCode.Rejected)

        QTimer.singleShot(0, drive)
        result = QDialog.exec(dialog)
        if failures:
            raise failures[0]
        return result

    monkeypatch.setattr(cls, "exec", run)


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize("version", [5, 6])
def test_workbench_adoption_uses_normal_capture_save(app, source, tmp_path, monkeypatch, save, version):
    monkeypatch.setattr("wordplotter.app.list_ports", lambda: [])
    directory = tmp_path / "fonts"
    if version == 6:
        source = learn_personal_font(source, characters="日")
        assert "明" not in source.glyphs
    reference = FontLibrary(directory).add(source)
    file, = directory.glob("*.twfont")
    saved = file.read_bytes()
    window = Workbench(fonts_path=directory)
    captured = []

    def preview(dialog):
        dialog.text.setText("明" if version == 6 else "日")
        QTest.mouseClick(dialog.review, LEFT)
        dialog.review_selector.setCurrentText("明")
        captured.append(write_sample(dialog))
        QTest.mouseClick(dialog.finish_review, LEFT)
        assert dialog.comparison.composed == source.resolve("明")[0]
        if version == 6:
            assert dialog.use_written.text() == "补充训练参考，重新学习"
            assert any("原参考字格" in label.text() for label in dialog.pages.currentWidget().findChildren(QLabel))
        else:
            assert dialog.use_written.text() == "作为训练参考，另存 v6"
        QTest.mouseClick(dialog.use_written, LEFT)

    def capture(dialog):
        assert dialog.generate.text() == "重新学习并另存 v6"
        assert dialog.char == "明" and dialog._current_strokes() == captured[0]
        assert dialog.samples == source.sample_glyphs
        if save:
            QTest.mouseClick(dialog.generate, LEFT)
        else:
            QTest.keyClick(dialog, Qt.Key.Key_Escape)

    drive_modal(monkeypatch, FontPreviewDialog, preview)
    drive_modal(monkeypatch, HandwritingDialog, capture)
    try:
        window._select_font(reference)
        window._preview_font()
        deadline = monotonic() + 15
        while window.document_job is not None and monotonic() < deadline:
            app.processEvents()
            sleep(.01)
        assert window.document_job is None
        current = window._font_reference()
        assert (current != reference) == save
        assert len(window.font_library.entries()) == 1 + save
        if save:
            updated = window.font_library.load(current)
            expected = tuple(tuple((round(x, 6), round(y, 6)) for x, y in path) for path in captured[0])
            assert updated.style_revision == 6
            strokes, origin = updated.resolve("明")
            assert origin == "styled" and strokes and strokes != expected
            assert updated.resolve("雪")[1] == "styled"
            assert updated.sample_glyphs == source.sample_glyphs | {"明": expected}
        assert file.read_bytes() == saved
        if version == 5:
            assert window.font_library.load(reference).resolve("明") == (source.glyphs["明"], "generated")
        else:
            assert window.font_library.load(reference).resolve("明") == source.resolve("明")
    finally:
        window.pool.waitForDone(5000)
        app.processEvents()
        window._mark_saved()
        window.close()


def test_document_priorities_count_only_directly_unlockable_parts():
    samples = dict.fromkeys("又者日月", INK)
    counts = dict.fromkeys("阳阴都邓", 2)
    assert document_practice_plan(samples, counts) == tuple(counts)
    assert "阝" in document_practice_plan(samples, counts | {"阝": 2})
    counts = {"晴": 2, "清": 3}
    assert document_practice_plan({}, counts) == ("清", "晴")
    samples = dict.fromkeys("日氵", INK)
    assert document_practice_plan(samples, counts) == ("青", "清", "晴")
    assert document_practice_plan(samples | {"青": INK}, counts) == ()
