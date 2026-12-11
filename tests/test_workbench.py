import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QTabWidget

from wordplotter.app import Workbench, device_error_text
from wordplotter.font import glyph
from wordplotter.grbl import ControllerStatus, GrblCancelled, GrblConfig, build_gcode
from wordplotter.layout import LayoutSettings, layout_document, parse_text
from wordplotter.model import VectorShape
from wordplotter.molecule import molecule_shape
from wordplotter.project import ProjectState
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
        for _ in range(200):
            if condition():
                return
            QTest.qWait(10)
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

        def plot(page, config, *, confirmed, cancel, pause, on_phase, on_progress):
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

        def plot(_page, _config, *, confirmed, cancel, pause, on_phase, on_progress):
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
