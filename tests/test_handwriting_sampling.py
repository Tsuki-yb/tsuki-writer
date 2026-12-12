import json
from string import ascii_letters, digits

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QProgressBar

from wordplotter.font import glyph
from wordplotter.font_dialog import FontPreviewDialog, HandwritingDialog
from wordplotter.handwriting_sampling import SAMPLE_GOALS, practice_characters
from wordplotter.stroke_fonts import FontLibrary, import_font, learn_personal_font, make_font


INK = (((.15, .25), (.456789123, .57)), ((.78, .83),))


@pytest.fixture
def show_dialog():
    app = QApplication.instance() or QApplication(["sampling-test", "-platform", "offscreen"])
    assert app.platformName() == "offscreen"
    dialogs = []

    def show(dialog):
        dialogs.append(dialog)
        dialog.show()
        app.processEvents()
        return dialog

    yield show
    for dialog in dialogs:
        dialog.close()
    app.processEvents()


def test_practice_tiers_have_distinct_drawable_characters():
    previous = ()
    for goal in SAMPLE_GOALS:
        chars = practice_characters(goal)
        assert len(chars) == len(set(chars)) == goal
        assert chars[:len(previous)] == previous
        assert all(glyph(char) for char in chars)
        previous = chars
    assert set("明林情AabB0139，。") <= set(practice_characters(80))
    assert set(ascii_letters + digits + "扌纟汽") <= set(practice_characters(220))


def test_optional_document_candidates_keep_other_references_and_skip_written_glyphs(show_dialog, tmp_path):
    dialog = show_dialog(HandwritingDialog(None, document_text=" 𠀀文里文 U\n文里!\t", drafts_path=tmp_path))
    assert dialog.target_mode.currentData() == "practice"
    assert dialog.goal.currentData() == dialog.recommended.count() == min(SAMPLE_GOALS) <= 20
    assert set("明思国A9") <= dialog.recommended_items.keys()
    assert not dialog.findChildren(QProgressBar)
    dialog.goal.setCurrentIndex(dialog.goal.findData(220))
    assert dialog.recommended.count() == 220
    assert dialog.recommended.verticalScrollBar().maximum() > 0
    dialog.character.setText("永")
    dialog.use_char.click()
    dialog.canvas.set_strokes(INK)
    dialog.target_mode.setCurrentIndex(1)
    assert list(dialog.recommended_items) == ["文", "里", "𠀀", "U", "!"]
    assert dialog.char == "文"
    assert "3 次" in dialog.recommended_items["文"].toolTip()
    assert set(dialog.samples) == {"永"} and "可选参考" in dialog.recommended_items["文"].toolTip()
    assert "已采样 1 个字" in dialog.status.text()

    dialog.canvas.set_strokes(INK)
    assert "已采样 2 个字" in dialog.status.text() and dialog.generate.isEnabled()
    QTest.keyClick(dialog.canvas, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert dialog.char == "里" and set(dialog.samples) == {"永", "文"}
    assert "已采样" in dialog.recommended_items["文"].toolTip()
    dialog.next_char.click()
    assert dialog.char == "𠀀"
    dialog.review_filter.setText("文")
    assert [char for char, item in dialog.sampled_items.items() if not item.isHidden()] == ["文"]
    item = dialog.sampled_items["文"]
    assert item.data(Qt.ItemDataRole.UserRole) == (INK, "sample")
    dialog._select_character(item)
    assert dialog.char == "文" and dialog._current_strokes() == INK
    dialog.next_char.click()
    assert dialog.char == "里"


def test_draft_resumes_and_retargets_current_document(show_dialog, tmp_path, monkeypatch):
    directory = tmp_path / "handwriting-drafts"
    file = directory / "试写.twdraft"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(file), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(file), ""))
    first = show_dialog(HandwritingDialog(None, document_text="测试测试文", drafts_path=directory))
    first.name.setText("字样草稿")
    first.goal.setCurrentIndex(first.goal.findData(140))
    first.target_mode.setCurrentIndex(1)
    first.canvas.set_strokes(INK)
    first.next_char.click()
    first.canvas.set_strokes(INK[::-1])
    assert first.generate.isEnabled()
    first.save_draft.click()
    assert first.font is None
    first.close()
    assert file.is_file() and not list(tmp_path.rglob("*.twfont"))
    assert "测试测试文" not in file.read_text(encoding="utf-8")

    second = show_dialog(HandwritingDialog(None, document_text="试试题测卷", drafts_path=directory))
    second.open_draft.click()
    assert second.name.text() == "字样草稿" and second.goal.currentData() == 140
    assert second.samples == {"测": INK}
    assert second.char == "试" and second._current_strokes() == INK[::-1]
    assert list(second.recommended_items) == ["试", "题", "测", "卷"]
    assert "已采样 2 个字" in second.status.text() and second.recommended.count() == 4
    assert second.generate.isEnabled()

    # A malformed draft leaves the current glyph and all other samples in place.
    payload = json.loads(file.read_bytes())
    payload["strokes"] = [[[0, 2]]]
    file.write_text(json.dumps(payload), encoding="utf-8")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    second.open_draft.click()
    assert warnings and second.char == "试" and second._current_strokes() == INK[::-1]


@pytest.mark.parametrize("revision", [2, 3, 4])
def test_loaded_original_samples_survive_draft_and_generation(show_dialog, tmp_path, monkeypatch, revision):
    library = FontLibrary(tmp_path / "fonts")
    originals = {char: glyph(char) for char in "日月木"}
    materialized = {"明": glyph("明"), "林": glyph("林")} if revision >= 3 else {}
    assisted = "林" if revision == 4 else ""
    font = make_font("已用的字库", originals | materialized, personal=True, style_revision=revision,
                     original_chars="日月木", assisted_chars=assisted, notice="来源信息", advances={"日": .78})
    library.add(font)
    saved, = library.directory.glob("*.twfont")
    original_bytes = saved.read_bytes()
    loaded = import_font(saved)
    directory = tmp_path / "handwriting-drafts"
    file = directory / "补写.twdraft"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(file), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(file), ""))
    first = show_dialog(HandwritingDialog(None, loaded, drafts_path=directory))
    assert first.goal.currentData() == first.recommended.count() == min(SAMPLE_GOALS)
    assert first.samples == loaded.sample_glyphs
    assert set(first.sampled_items) == set(originals)
    first.character.setText("月")
    first.use_char.click()
    first.clear.click()
    first.save_draft.click()
    first.close()

    second = show_dialog(HandwritingDialog(None, drafts_path=directory))
    second.open_draft.click()
    assert second.samples == loaded.sample_glyphs and not second.canvas.strokes
    assert second.restore.isEnabled()
    second.generate.click()
    assert second.result() == QDialog.DialogCode.Accepted
    assert second.font.sample_glyphs == loaded.sample_glyphs
    assert second.font.advances == loaded.advances and second.font.notice == loaded.notice
    assert saved.read_bytes() == original_bytes and len(library.entries()) == 1


def test_preview_counts_all_v4_sources_and_compares_same_text(show_dialog):
    originals = {char: INK for char in "日月木"}
    font = make_font("重组预览", originals | {"明": INK, "林": INK}, personal=True,
                     style_revision=4, original_chars="日月木", assisted_chars="林")
    dialog = show_dialog(FontPreviewDialog(None, font, "日明林火林"))
    for label in ("原始手写 1", "笔迹重建 1", "部分学习 2", "内置补字 1"):
        assert label in dialog.summary.text()
    dialog.standard_preview.setCurrentRow(2)
    assert dialog.preview.currentRow() == 2 and "部分学习" in dialog.selection.text()
    assert dialog.standard_preview.item(2).data(Qt.ItemDataRole.UserRole) == (glyph("林"), "fallback")
    assert dialog.preview.item(2).data(Qt.ItemDataRole.UserRole)[1] == "assisted"
    dialog.compare.click()
    assert not dialog.standard_preview.isVisible()
    dialog.text.setText("明明 火")
    dialog.compare.click()
    assert dialog.standard_preview.isVisible() and dialog.standard_preview.count() == dialog.preview.count() == 4
    dialog.preview.setCurrentRow(2)
    assert not dialog.rewrite.isEnabled()
    dialog.preview.setCurrentRow(3)
    dialog.rewrite.click()
    assert dialog.result() == QDialog.DialogCode.Accepted and dialog.rewrite_char == "火"
    capture = show_dialog(HandwritingDialog(None, font, start_character=dialog.rewrite_char))
    assert capture.char == "火" and capture.samples == font.sample_glyphs and not capture.canvas.strokes


def test_single_capture_supplies_enough_training_ink_for_document(show_dialog):
    dialog = show_dialog(HandwritingDialog(None, document_text="木火森林", start_character="木"))
    assert not dialog.generate.isEnabled()
    sample = (((.12, .24), (.48, .39)),)
    dialog.canvas.set_strokes(sample)
    dialog.generate.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.font.sample_glyphs == {"木": sample}
    learned = learn_personal_font(dialog.font, characters="")
    assert learned.style_revision == 6 and learned.glyphs == {}
    assert all(learned.resolve(char)[1] == "styled" for char in "木火森林")
    assert learned.resolve("木")[0] != sample


def test_generated_selection_draws_original_donors_and_full_document_missing_queue(show_dialog, monkeypatch):
    font = make_font("我的字", {"日": INK, "月": INK[::-1], "明": INK}, personal=True,
                     style_revision=5, original_chars="日月", donor_chars={"明": "日月"})
    monkeypatch.setattr("wordplotter.font_dialog.glyph", lambda char: pytest.fail(f"unexpected lookup {char}"))
    document = "明" + "日" * 70 + "𠀀木𠀀"
    dialog = show_dialog(FontPreviewDialog(None, font, document))
    assert dialog.preview.count() == 64 and not dialog.compare.isChecked()
    assert "2 / 4" in dialog.coverage.text() and "缺字 2" in dialog.coverage.text()
    assert "部件组字 1" in dialog.coverage.text() and "原始字样 1" in dialog.coverage.text()
    assert "日、月" in dialog.selection.text() and dialog.donors.isVisible()
    for row, char in enumerate("日月"):
        item = dialog.donors.item(row)
        assert item.text() == char
        assert item.data(Qt.ItemDataRole.UserRole) == (font.glyphs[char], "sample")
    dialog.preview.setCurrentRow(1)
    assert dialog.donors.count() == 0 and not dialog.donors.isVisible()
    dialog.text.setText("木")
    assert "缺字" in dialog.selection.text() and "2 / 4" in dialog.coverage.text()
    assert dialog.missing_characters == ("𠀀", "木")
    dialog.missing_selector.setCurrentIndex(1)
    dialog.rewrite_missing.click()
    assert dialog.rewrite_char == "木" and dialog.result() == QDialog.DialogCode.Accepted
    capture = show_dialog(HandwritingDialog(None, font, document_text=document, start_character=dialog.rewrite_char,
                                            missing_characters=dialog.missing_characters))
    assert capture.char == "木" and capture.target_mode.currentData() == "practice"
    assert capture.recommended.count() == min(SAMPLE_GOALS)
    capture.target_mode.setCurrentIndex(capture.target_mode.findData("missing"))
    assert capture.char == "木" and list(capture.recommended_items) == ["𠀀", "木"]
    capture.canvas.set_strokes(INK)
    capture.next_char.click()
    assert capture.char == "𠀀" and capture.samples == font.sample_glyphs | {"木": INK}


def test_supplement_uses_structural_examples_without_unlocking_document_parts(show_dialog, monkeypatch):
    def unexpected_plan(*args):
        pytest.fail("The style learner requested a legacy composition plan")

    monkeypatch.setattr("wordplotter.handwriting_sampling.document_practice_plan", unexpected_plan)
    font = learn_personal_font(make_font("参考", {"日": INK}))
    dialog = show_dialog(HandwritingDialog(None, font, document_text="明明"))
    assert dialog.target_mode.currentData() == "practice"
    assert dialog.recommended.count() <= 20 and "明" in dialog.recommended_items
    assert dialog.target_mode.findData("components") == -1
    assert not dialog.reuse_component.isVisible()
    dialog.target_mode.setCurrentIndex(dialog.target_mode.findData("document"))
    assert list(dialog.recommended_items) == ["明"] and dialog.char == "明"
    dialog.canvas.set_strokes(INK)
    assert not dialog.next_char.isEnabled() and dialog.generate.isEnabled()
    dialog.generate.click()
    assert dialog.reference_font.sample_glyphs.keys() == {"日", "明"}


def test_coverage_reports_unwritable_format_character_by_codepoint(show_dialog):
    font = make_font("原样", {"日": INK}, personal=True, style_revision=5, original_chars="日")
    dialog = show_dialog(FontPreviewDialog(None, font, "日\u200d木"))
    assert "1 / 3" in dialog.coverage.text()
    dialog.missing_selector.setCurrentIndex(dialog.missing_selector.findData("\u200d"))
    assert "U+200D" in dialog.missing_selector.currentText()
    assert not dialog.rewrite_missing.isEnabled()
    dialog.missing_selector.setCurrentIndex(dialog.missing_selector.findData("木"))
    assert dialog.rewrite_missing.isEnabled()
