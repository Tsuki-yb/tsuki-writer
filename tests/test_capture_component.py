from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest

from wordplotter.capture_component import ComponentPicker, normalize_component
from wordplotter.font_dialog import HandwritingDialog
from wordplotter.stroke_fonts import make_font


# A joined path, an unrelated pen, then a dot recorded after lifting the pen.
SOURCE = (((.125, .125), (.25, .125), (.25, .25)), ((.875, .375), (.875, .75)), ((.375, .625),))
ORIGINAL = (((.125, .75), (.875, .75)),)


@pytest.fixture
def capture():
    app = QApplication.instance() or QApplication(["capture-test", "-platform", "offscreen"])
    assert app.platformName() == "offscreen"
    font = make_font("采样", {"林": SOURCE, "木": ORIGINAL, "森": SOURCE},
                     personal=True, style_revision=5, original_chars="林木", donor_chars={"森": "林木"})
    dialog = HandwritingDialog(None, font, start_character="林")
    dialog.show()
    app.processEvents()
    yield dialog
    dialog.close()
    app.processEvents()


def open_picker(capture, interact):
    # Drive the actual modal, carrying assertion failures out of the Qt event loop.
    errors = []
    def run():
        picker = QApplication.activeModalWidget()
        try:
            assert isinstance(picker, ComponentPicker)
            interact(picker)
        except Exception as error:
            errors.append(error)
        finally:
            if picker and picker.isVisible():
                picker.reject()
    QTimer.singleShot(0, run)
    capture.reuse_component.click()
    if errors:
        raise errors[0]


def select_paths(picker):
    assert picker.source.currentText() == "林"
    assert {picker.source.itemText(i) for i in range(picker.source.count())} == {"林", "木"}
    assert not picker.load.isEnabled()
    for row in (2, 0):
        picker.paths.setCurrentRow(row)
        QTest.keyClick(picker.paths, Qt.Key.Key_Space)
    assert len(picker.result.strokes) == 2
    assert list(picker.result.colors.values()) == [picker.original.colors[i] for i in (0, 2)]
    # The detached dot and joined corner keep one shared scale and their original order.
    expected = (((.3, .1), (.5, .1), (.5, .3)), ((.7, .9),))
    for path, want in zip(picker.result.strokes, expected, strict=True):
        for point, wanted in zip(path, want, strict=True):
            assert point == pytest.approx(wanted)
    image = picker.result.grab().toImage()
    side = min(picker.result.width(), picker.result.height()) - 14
    def color_at(x, y):
        dpr = image.devicePixelRatio()
        return image.pixelColor(round(((picker.result.width()-side)/2 + x*side)*dpr),
                                round(((picker.result.height()-side)/2 + y*side)*dpr)).name()
    assert color_at(.5, .2) == picker.result.colors[0]
    assert color_at(.6, .6) == "#fffdf8"  # A bridge to the dot would cross this pixel.


def test_noncontiguous_component_is_an_editable_new_sample(capture, monkeypatch):
    monkeypatch.setattr("wordplotter.font_dialog.glyph", lambda *_: pytest.fail("reference lookup"))
    before = capture.samples.copy()
    def choose(picker):
        select_paths(picker)
        for bad in ("", "木木", "氵木木", " ", "\u200b"):
            picker.target.setText(bad)
            assert not picker.load.isEnabled()
        picker.target.setText("氵")
        assert picker.load.isEnabled()
        picker.load.click()
    open_picker(capture, choose)
    assert capture.char == "氵" and capture.samples == before
    assert capture._current_strokes() == normalize_component((SOURCE[0], SOURCE[2]))
    capture.undo.click()
    QTest.mouseClick(capture.canvas, Qt.MouseButton.LeftButton, pos=capture.canvas.rect().center())
    draft = capture._current_strokes()
    assert draft[-1] != normalize_component((SOURCE[0], SOURCE[2]))[-1]
    capture.next_char.click()
    assert capture.samples == before | {"氵": draft}
    capture.generate.click()
    portable = tuple(tuple((round(x, 6), round(y, 6)) for x, y in stroke) for stroke in draft)
    assert capture.font.sample_glyphs["氵"] == portable and capture.font.sample_glyphs["林"] == SOURCE


def test_existing_target_can_restore_and_cancel_keeps_unsaved_ink(capture):
    def to_existing(picker):
        select_paths(picker)
        picker.target.setText("木")
        assert "已有原样" in picker.status.text()
        picker.load.click()
    open_picker(capture, to_existing)
    assert capture.char == "木" and capture.samples["木"] == ORIGINAL
    assert capture.restore.isEnabled()
    draft = capture._current_strokes()
    def cancel(picker):
        assert picker.source.currentText() == "木" and picker.original.strokes == ORIGINAL
        picker.paths.item(0).setCheckState(Qt.CheckState.Checked)
        picker.target.setText("木")
        assert "替换当前字格草稿" == picker.load.text()
        picker.source.setCurrentText("林")
        assert not picker.result.strokes and not picker.load.isEnabled()
        picker.target.setText("𠀀")
        picker.paths.item(1).setCheckState(Qt.CheckState.Checked)
        assert picker.load.isEnabled() and "保存「木」" in picker.load.text()
        picker.reject()
    open_picker(capture, cancel)
    assert capture._current_strokes() == draft and capture.samples["木"] == ORIGINAL
    capture.restore.click()
    assert capture._current_strokes() == ORIGINAL
    capture.generate.click()
    assert capture.font.sample_glyphs == {"林": SOURCE, "木": ORIGINAL}


def test_single_dot_and_small_mark_normalization():
    assert normalize_component((((.8, .3),),)) == (((.5, .5),),)
    short, = normalize_component((((.1, .1), (.11, .1)),))
    assert short[0] == pytest.approx((.49, .5))
    assert short[1] == pytest.approx((.51, .5))


def test_same_source_and_target_changes_only_on_normal_capture_save(capture):
    def choose(picker):
        picker.paths.item(2).setCheckState(Qt.CheckState.Checked)
        picker.target.setText("林")
        picker.load.click()
    open_picker(capture, choose)
    centered_dot = (((.5, .5),),)
    assert capture.samples["林"] == SOURCE and capture._current_strokes() == centered_dot
    capture.next_char.click()
    assert capture.samples == {"木": ORIGINAL, "林": centered_dot}
