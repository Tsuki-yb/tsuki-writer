import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton, QTabWidget

from wordplotter.app import Workbench, device_error_text
from wordplotter.font import glyph
from wordplotter.font_dialog import FontPreviewDialog, HandwritingDialog
from wordplotter.grbl import ControllerStatus, GrblCancelled, GrblConfig, build_gcode
from wordplotter.layout import Block, DocumentInput, LayoutSettings, Span, TableCell, WordTable, layout_document, parse_text
from wordplotter.model import VectorShape
from wordplotter.molecule import molecule_shape
from wordplotter.project import ProjectState
from wordplotter.stroke_fonts import import_font, learn_personal_font, make_font
from wordplotter.svg_import import import_svg
from wordplotter.vectors import shape_paths
from wordplotter.widgets import export_svg


class WorkbenchTests(TestCase):
    @staticmethod
    def settle(window):
        for _ in range(250):
            if window.result is not None and not window.preview_dirty:
                break
            QTest.qWait(20)

    def wait_for(self, condition):
        deadline = monotonic() + 15
        while monotonic() < deadline:
            if condition():
                return
            QApplication.processEvents()
            sleep(.01)
        self.fail("The workbench did not reach the expected state")

    def test_right_bottom_start_does_not_rotate_upright_preview_or_plot(self):
        application = QApplication.instance() or QApplication([])
        with patch("wordplotter.app.list_ports", return_value=[]), patch.object(Workbench, "_start_plot") as start:
            window = Workbench()
            try:
                self.settle(window)
                original = window._page()
                window.start_corner.setCurrentIndex(window.start_corner.findData("bottom_right"))
                self.settle(window)
                page = window._page()
                self.assertEqual(page.strokes, original.strokes)
                self.assertEqual(page.origin_mm, (150, 183))
                self.assertEqual(window._current_project().settings.start_corner, "bottom_right")
                window.run_button.click()
                job = start.call_args.args[0]
                self.assertEqual(job.rotation, 0)
                self.assertIs(job.page, page)
            finally:
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_serial_io_failure_is_distinguished_from_port_open_failure(self):
        self.assertIn("通信中途失败", device_error_text("GetOverlappedResult failed (PermissionError(13, '拒绝访问。'))"))
        self.assertIn("串口无法打开", device_error_text("could not open port COM7: PermissionError(13, '拒绝访问。')"))

    def test_old_single_point_drawing_can_be_dragged_and_exported(self):
        application = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temporary, patch("wordplotter.app.list_ports", return_value=[]):
            window = Workbench()
            try:
                point = VectorShape(8, 8, (((4, 4),),))
                state = ProjectState("", None, (point,), ("笔点",), LayoutSettings())
                window._restore_project(state, Path(temporary) / "point.paperplot")
                window.show()
                self.settle(window)
                window.drag_layout_button.click()
                view = window.view
                x, y = window._page().strokes[0][0]
                start = view.mapFromScene(QPointF(x, y))
                stop = view.mapFromScene(QPointF(x + 8, y + 8))
                QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
                QTest.mouseMove(view.viewport(), stop)
                QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=stop)
                moved = window._page()
                self.assertGreater(moved.strokes[0][0][0], x + 7)
                self.assertGreater(moved.strokes[0][0][1], y + 7)
                path = Path(temporary) / "point.svg"
                export_svg(moved, path)
                dot = ET.parse(path).find(".//{http://www.w3.org/2000/svg}circle")
                self.assertAlmostEqual(float(dot.get("cx")), moved.strokes[0][0][0], places=3)
                self.assertEqual(sum(" Z2.0F" in line for line in build_gcode(moved, GrblConfig())), 1)
            finally:
                window.pool.waitForDone(5000)
                application.processEvents()
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_layout_controls_fit_the_minimum_window_with_independent_margins(self):
        application = QApplication.instance() or QApplication([])
        with patch("wordplotter.app.list_ports", return_value=[]):
            window = Workbench()
            try:
                window.resize(window.minimumSize())
                window.show()
                window._apply_paper_preset(1)
                window.margin_mode.setCurrentIndex(1)
                self.settle(window)
                gap_label = window.line_form.labelForField(window.line_gap)
                self.assertEqual(gap_label.text(), "单元格行距")
                self.assertTrue(window.line_gap.isVisible())
                viewport = window.findChild(QTabWidget, "InspectorTabs").widget(0).viewport()
                self.assertLessEqual(window.settings_card.width(), viewport.width())
                for control in (window.paper_preset, window.paper_width, window.paper_height,
                                *window.margin_controls.values(), window.lines_per_page, window.line_gap):
                    with self.subTest(control=control.accessibleName()):
                        left = control.mapTo(viewport, QPoint()).x()
                        self.assertGreaterEqual(left, 0)
                        self.assertLessEqual(left + control.width(), viewport.width())
                window.line_mode.setCurrentIndex(0)
                self.assertEqual(gap_label.text(), "行间距")
                self.assertTrue(window.lines_per_page.isHidden())
            finally:
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_selected_chemical_drawing_can_be_exported_without_the_page(self):
        application = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temporary, patch("wordplotter.app.list_ports", return_value=[]):
            target = Path(temporary) / "benzene.svg"
            window = Workbench()
            try:
                self.assertFalse(window.export_drawing_action.isEnabled())
                drawing = molecule_shape("c1ccccc1", 30)
                window._append_drawing(drawing, "苯")
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
                    window.export_drawing_action.trigger()
                exported = import_svg(target).shape
                self.assertEqual(len(exported.strokes), len(drawing.strokes))
                self.assertAlmostEqual(exported.width_mm, drawing.width_mm, places=3)
            finally:
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_pause_continue_and_rewrite_use_the_active_task(self):
        application = QApplication.instance() or QApplication([])
        plots = []

        def plot(page, config, *, confirmed, cancel, pause, on_phase, on_progress, on_trace, resume):
            plots.append((page, config, confirmed))
            on_phase("running")
            if len(plots) == 1:
                self.assertTrue(pause.wait(2))
                on_phase("pausing")
                on_phase("paused")
                for _ in range(200):
                    if not pause.is_set():
                        break
                    cancel.wait(.01)
                self.assertFalse(pause.is_set())
                on_phase("resuming")
                on_phase("running")
            on_progress(1, 1)
            return ControllerStatus("Idle", (0, 0, 0), (0, 0, 0))

        with patch("wordplotter.app.list_ports", return_value=[]), \
                patch("wordplotter.app.stream_page", side_effect=plot), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as confirm:
            window = Workbench()
            try:
                self.settle(window)
                self.assertFalse(window.rewrite_button.isEnabled())
                original = window._page()
                self.assertEqual(window.pen_lift.value(), .8)
                window.pen_lift.setValue(1.5)
                window.run_button.click()
                self.wait_for(window.top_pause.isEnabled)
                window.top_pause.click()
                self.assertFalse(window.top_pause.isEnabled())
                self.wait_for(lambda: window.status_badge.text() == "已暂停")
                self.assertTrue(window.stop_button.isEnabled())
                self.assertFalse(window.rewrite_button.isEnabled())
                self.assertEqual(window.pause_button.text(), "继续")
                window.pause_button.click()
                self.wait_for(window.rewrite_button.isEnabled)

                window.feed.setValue(3500)
                window.pen_lift.setValue(.5)
                window.editor.setPlainText("新文稿")
                self.settle(window)
                self.assertNotEqual(window._page(), original)
                window.rewrite_button.click()
                self.wait_for(lambda: len(plots) == 2 and window.hardware_job is None)
                self.assertIn("确认复写", confirm.call_args.args)
                self.assertIs(plots[1][0], original)
                self.assertEqual(plots[1], plots[0])
                self.assertEqual(plots[1][1].pen_lift_mm, 1.5)
                self.assertEqual(window.progress.value(), 100)
            finally:
                window.pool.waitForDone(5000)
                application.processEvents()
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_stop_releases_controls_after_queue_is_cleared(self):
        application = QApplication.instance() or QApplication([])

        def plot(_page, _config, *, confirmed, cancel, pause, on_phase, on_progress, on_trace, resume):
            on_phase("running")
            if cancel.wait(2):
                raise GrblCancelled("Plot stopped. Controller Idle.", queue_cleared=True)
            return ControllerStatus("Idle", (0, 0, 0), (0, 0, 0))

        with patch("wordplotter.app.list_ports", return_value=[]), \
                patch("wordplotter.app.stream_page", side_effect=plot), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            window = Workbench()
            try:
                self.settle(window)
                window.run_button.click()
                self.wait_for(window.top_stop.isEnabled)
                window.top_stop.click()
                self.assertEqual(window.status_badge.text(), "正在停止")
                self.assertFalse(window.rewrite_button.isEnabled())
                self.wait_for(window.run_button.isEnabled)
                self.assertEqual(window.status_badge.text(), "已停止 · 设备空闲")
                self.assertTrue(window.rewrite_button.isEnabled())
                self.assertFalse(window.top_pause.isEnabled())
            finally:
                window.pool.waitForDone(5000)
                application.processEvents()
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_preview_and_svg_use_the_printable_strokes(self):
        document = parse_text("# 写字机试写\n\n正文 $x^2=\\frac{1}{2}$。")
        pages = layout_document(document, LayoutSettings(seed=17, naturalness=.2), glyph)
        self.assertFalse(pages.warnings)
        page, = pages.pages
        program = build_gcode(page, GrblConfig())
        self.assertEqual(sum("Z2.0" in line.replace(" ", "") for line in program), len(page.strokes))
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "page.svg"
            export_svg(page, path)
            svg = ET.parse(path)
            self.assertEqual(len(svg.findall(".//{http://www.w3.org/2000/svg}path")), len(page.strokes))
            self.assertEqual(svg.getroot().attrib["width"], "150mm")

    def test_qt_preview_never_opens_serial(self):
        application = QApplication.instance() or QApplication([])
        with patch("wordplotter.app.list_ports", return_value=[("COM7", "Test port")]), \
                patch("wordplotter.app.query_controller") as inspect, patch("wordplotter.app.stream_page") as stream:
            window = Workbench()
            try:
                window.show()
                self.settle(window)
                self.assertIsNotNone(window.result)
                self.assertGreater(len(window.result.pages[0].strokes), 100)
                self.assertFalse(window.result.warnings)
                self.assertTrue(window.run_button.isEnabled())
                inspect.assert_not_called()
                stream.assert_not_called()
            finally:
                window.close()
                application.processEvents()

    def test_project_drawings_and_travel_overlay_do_not_change_ink(self):
        application = QApplication.instance() or QApplication([])
        with patch("wordplotter.app.list_ports", return_value=[]), patch("wordplotter.app.stream_page") as stream:
            window = Workbench()
            try:
                window.show()
                options = LayoutSettings(margin_mm=11, naturalness=.24, seed=5, char_spacing_mm=.22, rotation=180)
                shapes = (shape_paths("rectangle", 30, 18), shape_paths("triangle", 35, 15))
                state = ProjectState(text="项目测试", document=None, drawings=shapes, drawing_names=("框", "三角"), settings=options)
                window._restore_project(state, Path("test.paperplot"))
                self.settle(window)
                self.assertEqual(window._current_project().settings, options)
                self.assertEqual(window._current_project().drawings, shapes)
                page = window._page()
                self.assertGreater(len(page.strokes), 3)
                self.assertEqual(page.origin_mm, (150, 183))
                self.assertIn("右下", window.geometry_note.text())
                before = len(window.view.scene().items())
                window.show_travel.setChecked(True)
                self.assertEqual(len(window.view.scene().items()), before + 1)
                self.assertEqual(window._page(), page)
                window.drawing_list.setCurrentRow(0)
                window._move_drawing(1)
                self.assertEqual(window.drawing_names, ["三角", "框"])
                self.assertTrue(window.project_dirty)
                stream.assert_not_called()
            finally:
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_font_switch_changes_geometry_without_dropping_strokes(self):
        application = QApplication.instance() or QApplication([])
        with patch("wordplotter.app.list_ports", return_value=[]), patch("wordplotter.app.stream_page") as stream:
            window = Workbench()
            try:
                window.editor.setPlainText("单线字体切换")
                window.naturalness.setValue(0)
                self.settle(window)
                standard = window._page().strokes
                window.font_preset.setCurrentIndex(window.font_preset.findData("compact"))
                self.settle(window)
                compact = window._page().strokes
                self.assertEqual(len(standard), len(compact))
                self.assertNotEqual(standard, compact)
                self.assertEqual(window._current_project().settings.font_preset, "compact")
                stream.assert_not_called()
            finally:
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_personal_font_worker_uses_new_library_and_document_sampling_text(self):
        application = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temporary, patch("wordplotter.app.list_ports", return_value=[]), \
                patch("wordplotter.app.stream_page") as stream:
            window = Workbench(fonts_path=Path(temporary) / "fonts")
            try:
                table = WordTable((1,), 1, (TableCell(0, 0, 1, 1, (Block((Span("表格采样"),)),)),))
                window.document = DocumentInput((
                    Block((Span("文稿正文"), Span(r"\frac{x}{y}", formula=True))),
                    Block(table=table),
                    Block(drawing=VectorShape(2, 2, (((0, 0), (2, 2)),))),
                ))
                self.assertEqual(window._font_document_text(), "文稿正文\n表格采样")

                samples = make_font("测试字库", {char: glyph(char) for char in "日月木"}, personal=True)
                with patch("wordplotter.app.learn_personal_font", wraps=learn_personal_font) as learn:
                    window._generate_personal_font(samples)
                    self.wait_for(lambda: window.document_job is None)
                    learn.assert_called_once()
                ref = window.font_preset.currentData()
                font = window.font_library.load(ref)
                self.assertEqual(font.style_revision, 6)
                self.assertEqual(font.sample_glyphs, samples.sample_glyphs)
                self.assertEqual(font.resolve("明")[1], "styled")
                self.assertEqual(font.resolve("日")[1], "styled")
                self.assertNotIn("明", font.glyphs)
                self.assertFalse(font.donor_chars)
                stream.assert_not_called()
            finally:
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_menu_builds_from_single_imported_original_and_fills_document_tail(self):
        application = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temporary, patch("wordplotter.app.list_ports", return_value=[]):
            directory = Path(temporary)
            source = directory / "mine.psf"
            source.write_text("#psf 1\nname 实测\nsize 100\nglyph 0x0041 adv=70\nm 5 -4\nl 26 -87\n", encoding="utf-8")
            imported = import_font(source)
            window = Workbench(fonts_path=directory / "library")
            menu = next(btn.menu() for btn in window.findChildren(QPushButton) if btn.text() == "管理字库")
            actions = {action.text(): action for action in menu.actions()}
            text = "A" * 70 + "木\U0010fffd"
            window.editor.setPlainText(text)

            def preview(dialog):
                self.assertEqual(dialog.missing_characters, ("\U0010fffd",))
                self.assertEqual(dialog.preview.count(), 64)
                self.assertFalse(dialog.rewrite_missing.isEnabled())
                dialog.text.setText("木")
                self.assertIn("未写训练参考", dialog.selection.text())
                dialog.rewrite.click()
                return dialog.result()

            def capture(dialog):
                self.assertEqual(dialog.char, "木")
                self.assertEqual(dialog.target_mode.currentData(), "practice")
                self.assertEqual(dialog.samples, imported.glyphs)
                dialog.canvas.set_strokes((((.1, .1), (.8, .8)),))
                dialog.generate.click()
                return dialog.result()

            try:
                with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(source)], "")):
                    actions["导入成品字库（保留版本）…"].trigger()
                    self.wait_for(lambda: window.document_job is None)
                self.assertEqual(window._font_reference(), imported.ref)
                with patch("wordplotter.app.learn_personal_font", wraps=learn_personal_font) as learn:
                    menu.aboutToShow.emit()
                    actions["从当前字库的参考字重新学习风格（v6）"].trigger()
                    self.wait_for(lambda: window.document_job is None)
                    generated = window._font_reference()
                    built = window.font_library.load(generated)
                    self.assertEqual(built.style_revision, 6)
                    self.assertEqual(built.sample_glyphs, imported.glyphs)
                    self.assertFalse(built.advances)
                    self.assertEqual(built.resolve("A")[1], "styled")
                    self.assertNotEqual(built.resolve("A")[0], imported.glyphs["A"])
                    self.assertEqual(built.resolve("木")[1], "styled")
                    with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")):
                        actions["从参考字文件学习风格…"].trigger()
                        self.wait_for(lambda: window.document_job is None)
                    self.assertEqual(window._font_reference(), generated)
                    self.settle(window)
                    self.assertTrue(any("U+10FFFD" in note for note in window.result.warnings))
                    self.assertEqual(window.result.pages, layout_document(parse_text(text), window._layout_settings(),
                                                                         built.layout_glyph).pages)
                    with patch.object(FontPreviewDialog, "exec", preview), patch.object(HandwritingDialog, "exec", capture):
                        actions["字库预览与文档缺字…"].trigger()
                        self.wait_for(lambda: window.document_job is None)
                    self.assertEqual(learn.call_count, 3)
                self.settle(window)
                filled = window.font_library.load(window._font_reference())
                self.assertEqual(filled.resolve("木")[1], "styled")
                self.assertNotEqual(filled.resolve("木")[0], filled.sample_glyphs["木"])
                self.assertEqual(filled.resolve("\U0010fffd"), (None, "missing"))
                self.assertEqual(window.result.pages, layout_document(parse_text(text), window._layout_settings(),
                                                                     filled.layout_glyph).pages)
                self.assertEqual(window.font_library.load(imported.ref).glyphs, imported.glyphs)
                self.assertEqual(window.font_library.load(generated).sample_glyphs, imported.glyphs)
            finally:
                window.pool.waitForDone(5000)
                application.processEvents()
                window._mark_saved()
                window.close()
                application.processEvents()

    def test_paper_menu_trains_only_confirmed_references(self):
        application = QApplication.instance() or QApplication([])
        paths = {"木": (((.24, .76), (.28, .16)), ((.61, .3), (.15, .41)))}
        with TemporaryDirectory() as temporary, patch("wordplotter.app.list_ports", return_value=[]):
            window = Workbench(fonts_path=Path(temporary) / "fonts")
            menu = next(b.menu() for b in window.findChildren(QPushButton) if b.text() == "管理字库")
            action = next(a for a in menu.actions() if a.text() == "从纸面样字学习…")
            try:
                with patch("wordplotter.paper_dialog.collect_paper_references", side_effect=[{}, paths]), \
                        patch("wordplotter.app.learn_personal_font", wraps=learn_personal_font) as learn:
                    action.trigger()
                    learn.assert_not_called()
                    self.assertFalse(window.font_library.entries())
                    action.trigger()
                    self.wait_for(lambda: window.document_job is None)
                    learn.assert_called_once()
                font = window.font_library.load(window._font_reference())
                self.assertEqual(font.sample_glyphs, paths)
                self.assertIn("无序线段", font.notice)
                self.assertEqual(font.style_revision, 6)
                for char in "木林":
                    ink, origin = font.resolve(char)
                    self.assertEqual(origin, "styled")
                    self.assertTrue(ink)
                    self.assertNotEqual(ink, paths["木"])
                self.assertEqual(window.font_library.entries(), (font.ref,))
            finally:
                window.pool.waitForDone(5000)
                application.processEvents()
                window._mark_saved()
                window.close()

    def test_missing_project_font_keeps_reference_even_with_same_name_available(self):
        application = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temporary, patch("wordplotter.app.list_ports", return_value=[]):
            window = Workbench(fonts_path=Path(temporary) / "fonts")
            try:
                samples = {"日": glyph("日")}
                available = window.font_library.add(make_font("笔记", samples))
                window._select_font(available)
                self.settle(window)
                missing = make_font("笔记", samples, personal=True, style_revision=5, original_chars="日").ref
                project = ProjectState("日", None, (), (), LayoutSettings(font_preset="compact"), font_ref=missing)
                with patch("wordplotter.app.glyph") as preset:
                    window._restore_project(project, Path(temporary) / "missing.paperplot")
                    self.wait_for(lambda: "缺少字库" in window.footer.text())
                    preset.assert_not_called()
                self.assertEqual(window._current_project().font_ref, missing)
                self.assertIsNone(window.result)
                self.assertFalse(window.export_button.isEnabled() or window.run_button.isEnabled())
            finally:
                window._mark_saved()
                window.close()
                application.processEvents()
