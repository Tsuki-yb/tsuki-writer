import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QInputDevice, QPointingDevice, QTabletEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from wordplotter.font import glyph
from wordplotter.font_dialog import FontPreviewDialog, HandwritingDialog
from wordplotter.model import FontGlyph
from wordplotter.stroke_fonts import GLYPH_SAMPLES, MIN_SAMPLES, learn_personal_font, make_font


@pytest.fixture
def show_dialog():
    application = QApplication.instance() or QApplication([])
    dialogs = []

    def show(dialog):
        dialogs.append(dialog)
        dialog.show()
        application.processEvents()
        return dialog

    yield show
    for dialog in dialogs:
        dialog.close()
    application.processEvents()


def test_navigation_keeps_current_sample_and_can_replace_an_existing_one(show_dialog):
    dialog = show_dialog(HandwritingDialog(None))
    seek = dialog.character
    start = dialog.char
    center = dialog.canvas._frame().center().toPoint()
    QTest.mouseClick(dialog.canvas, Qt.MouseButton.LeftButton, pos=center)
    assert "已采样 1 个字" in dialog.status.text() and dialog.generate.isEnabled()
    assert dialog.sampled.count() == 0

    seek.setText("两个")
    QTest.keyClick(seek, Qt.Key.Key_Return)
    assert dialog.char == start and dialog.character_error.text()
    seek.setText("𠀀")
    QTest.keyClick(seek, Qt.Key.Key_Return)
    assert dialog.char == "𠀀"
    assert dialog.canvas.hasFocus()
    original = dialog.samples[start]
    assert dialog.sampled.count() == 1

    QTest.mouseClick(dialog.canvas, Qt.MouseButton.LeftButton, pos=center)
    QTest.keyClick(dialog.canvas, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert dialog.char == GLYPH_SAMPLES[1]
    assert "𠀀" in dialog.samples and dialog.isVisible()

    saved_item = dialog.sampled_items[start]
    QTest.mouseClick(dialog.sampled.viewport(), Qt.MouseButton.LeftButton,
                     pos=dialog.sampled.visualItemRect(saved_item).center())
    assert dialog.char == start and dialog.canvas.strokes == [list(stroke) for stroke in original]
    dialog.clear.click()
    assert not dialog.canvas.strokes and dialog.restore.isEnabled()
    dialog.restore.click()
    assert dialog.canvas.strokes == [list(stroke) for stroke in original]
    QTest.keyClick(dialog.canvas, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert not dialog.canvas.strokes and "已采样 2 个字" in dialog.status.text()
    QTest.mousePress(dialog.canvas, Qt.MouseButton.LeftButton, pos=center)
    QTest.mouseRelease(dialog.canvas, Qt.MouseButton.LeftButton, pos=center + QPoint(35, 25))

    dialog.recommended.setFocus()
    QTest.keyClick(dialog.recommended, Qt.Key.Key_Right)
    assert dialog.char == start
    QTest.keyClick(dialog.recommended, Qt.Key.Key_Return)
    assert dialog.char == GLYPH_SAMPLES[1]
    assert dialog.samples[start] != original and len(dialog.samples[start][0]) == 2
    QTest.mouseClick(dialog.canvas, Qt.MouseButton.LeftButton, pos=center)
    assert f"已采样 {MIN_SAMPLES} 个字" in dialog.status.text()
    assert dialog.generate.isEnabled()
    QTest.keyClick(dialog.canvas, Qt.Key.Key_Return)
    dialog.name.setFocus()
    QTest.keyClick(dialog.name, Qt.Key.Key_Return)
    assert dialog.isVisible() and dialog.font is None
    dialog.generate.setFocus()
    QTest.keyClick(dialog.generate, Qt.Key.Key_Return)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert set(dialog.font.glyphs) == {start, "𠀀", GLYPH_SAMPLES[1]}


def test_empty_edit_keeps_the_original_and_reopen_preserves_metadata(show_dialog):
    original = make_font("原字库", {char: glyph(char) for char in "日月木"}, personal=True,
                         notice="采样备注", advances={"月": .8})
    dialog = show_dialog(HandwritingDialog(None, original))
    dialog.character.setText("月")
    dialog.use_char.click()
    dialog.clear.click()
    dialog.next_char.click()
    dialog.generate.click()
    assert dialog.font.glyphs == original.glyphs
    assert dialog.font.notice == original.notice
    assert dialog.font.advances == original.advances


def test_mouse_and_tablet_events_record_separate_strokes(show_dialog):
    dialog = show_dialog(HandwritingDialog(None))
    canvas = dialog.canvas
    frame = canvas._frame()
    first = (frame.topLeft() + QPointF(45, 50)).toPoint()
    middle = frame.center().toPoint()
    last = (frame.bottomRight() - QPointF(54, 62)).toPoint()
    device = QPointingDevice("Synthetic tablet", 42, QInputDevice.DeviceType.Stylus,
                             QPointingDevice.PointerType.Pen, QInputDevice.Capability.Position, 1, 3)
    left = Qt.MouseButton.LeftButton
    right = Qt.MouseButton.RightButton
    no_button = Qt.MouseButton.NoButton

    def tablet(kind, position, button=no_button, buttons=no_button):
        event = QTabletEvent(kind, device, QPointF(position), QPointF(canvas.mapToGlobal(position)),
                             .5 if buttons & left else 0, 0, 0, 0, 0, 0,
                             Qt.KeyboardModifier.NoModifier, button, buttons)
        event.ignore()
        QApplication.sendEvent(canvas, event)
        assert event.isAccepted()

    tablet(QEvent.Type.TabletMove, first)
    QTest.mousePress(canvas, left, pos=first)
    tablet(QEvent.Type.TabletPress, last, left, left)
    tablet(QEvent.Type.TabletRelease, last, left)
    QTest.mouseRelease(canvas, left, pos=middle)
    assert canvas.strokes == [[canvas._normal_point(first), canvas._normal_point(middle)]]

    tablet(QEvent.Type.TabletPress, last, left, left)
    QTest.mouseClick(canvas, left, pos=first)
    tablet(QEvent.Type.TabletMove, middle, buttons=left)
    tablet(QEvent.Type.TabletPress, middle, right, left | right)
    tablet(QEvent.Type.TabletRelease, middle, right, left)
    tablet(QEvent.Type.TabletRelease, first, left)
    assert canvas.strokes[-1] == [canvas._normal_point(point) for point in (last, middle, first)]
    assert len(canvas.strokes) == 2

    tablet(QEvent.Type.TabletPress, first, left, left)
    tablet(QEvent.Type.TabletRelease, first, left)
    QTest.mouseClick(canvas, left, pos=last)
    assert [len(stroke) for stroke in canvas.strokes] == [2, 3, 1, 1]

    QTest.mouseDClick(canvas, left, pos=last)
    QTest.mouseRelease(canvas, left, pos=last)
    assert len(canvas.strokes) == 5 and len(canvas.strokes[-1]) == 1

    tablet(QEvent.Type.TabletPress, first, left, left)
    dialog.clear.click()
    tablet(QEvent.Type.TabletRelease, last, left)
    assert canvas.active is None and not canvas.strokes


def test_preview_shows_selected_source_and_retains_all_cells_on_resize(show_dialog):
    samples = {char: tuple(tuple((.08 + .6 * x + .08 * y, .09 + .75 * y) for x, y in stroke)
                           for stroke in glyph(char)) for char in "日月木"}
    font = make_font("手写", samples, personal=True)
    missing = "\U0010fffd"
    dialog = show_dialog(FontPreviewDialog(None, font, f"日国A{missing} "))
    assert "原始手写" in dialog.selection.text()
    dialog.preview.setFocus()
    for label in ("学习生成", "内置补字", "缺字", "空白"):
        QTest.keyClick(dialog.preview, Qt.Key.Key_Right)
        assert label in dialog.selection.text()
        if label == "缺字":
            assert "U+10FFFD" in dialog.selection.text()
    assert all(label in dialog.summary.text() for label in ("原始手写 1", "学习生成 1", "内置补字 1", "缺字 1"))

    dialog.text.setText("日" * 63 + "A")
    dialog.resize(360, 280)
    QApplication.processEvents()
    assert dialog.preview.count() == 64
    last = dialog.preview.item(63)
    dialog.preview.scrollToItem(last)
    QApplication.processEvents()
    rect = dialog.preview.visualItemRect(last)
    assert dialog.preview.viewport().rect().contains(rect.center())
    QTest.mouseClick(dialog.preview.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert "「A」" in dialog.selection.text() and "内置补字" in dialog.selection.text()

    dialog.text.clear()
    assert not dialog.selection.isVisible()
    imported = show_dialog(FontPreviewDialog(None, make_font("导入字体", {"日": glyph("日")}), "日"))
    assert "导入字形" in imported.selection.text()


def test_v6_preview_resolves_written_and_unwritten_outside_saved_previews(show_dialog, monkeypatch):
    reference = (((.16, .24), (.72, .48)),)
    missing = "\U0010fffd"
    font = learn_personal_font(make_font("预览", {"木": reference, missing: reference}), characters="日")
    layout_calls = []
    layout_glyph = type(font).layout_glyph

    def record_layout(font, char):
        layout_calls.append(char)
        return layout_glyph(font, char)

    monkeypatch.setattr(type(font), "layout_glyph", record_layout)
    dialog = show_dialog(FontPreviewDialog(None, font, "木林 " + missing))
    assert set(layout_calls) == {"木", "林"}
    assert set(font.glyphs) == {"日"}
    assert "风格模型 v6" in dialog.windowTitle() and font.ref.key[:8] in dialog.windowTitle()
    assert "2 / 3" in dialog.coverage.text() and "模型生成 2" in dialog.summary.text()
    assert dialog.missing_characters == (missing,) and not dialog.rewrite_missing.isEnabled()
    for i, (char, origin) in enumerate(zip("木林 " + missing, ("styled", "styled", "space", "missing"))):
        item = dialog.preview.item(i)
        dialog.preview.setCurrentRow(i)
        expected = layout_glyph(font, char) if origin == "styled" else font.resolve(char)[0]
        assert item.data(Qt.ItemDataRole.UserRole) == (expected.strokes if isinstance(expected, FontGlyph) else expected,
                                                      origin)
        assert font.resolve(char)[1] == origin
        if origin == "styled":
            assert item.data(Qt.ItemDataRole.UserRole)[0] != font.resolve(char)[0]
            assert font.resolve(char)[0] != reference
            assert ("已写训练参考" if i == 0 else "未写训练参考") in dialog.selection.text()
    for title, trained in (("查看已写字的模型预览", True), ("查看未写字的模型预览", False)):
        next(button for button in dialog.findChildren(QPushButton) if button.text() == title).click()
        assert dialog.preview.count()
        for char in dialog.text.text():
            assert (char in font.sample_glyphs) == trained and font.resolve(char)[1] == "styled"
