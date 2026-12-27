"""Run the real Qt slots, signal queue and worker pool with a virtual plotter."""

import os
from dataclasses import replace
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QTabWidget

from wordplotter import grbl
from wordplotter.app import Workbench
from wordplotter.playback import Bookmark
from wordplotter.project import page_layout_key
from wordplotter.tracking import Trace


def wait_for(predicate):
    deadline = monotonic() + 10
    while not predicate():
        QTest.qWait(15)
        assert monotonic() < deadline


def test_stop_restart_scrub_repair_and_preview_only(tmp_path):
    app = QApplication.instance() or QApplication([])
    calls = []
    runs = []
    origin = (8., -12., 1.)
    stop = (14., -20., 3.)

    def move(page, config, trace, *, target, confirmed, cancel):
        assert confirmed
        calls.append((target, trace))
        point = dict(home=origin, seek=(15., -30., .2), **{"break": (14., -20., .2)})[target]
        return grbl.ControllerStatus("Idle", point, point)

    def writer(page, config, *, on_trace, resume, cancel, on_phase, **kwargs):
        runs.append(resume)
        on_phase("running")
        if resume is None:
            on_trace(Trace(origin, (0, 0, 0), stop, 5.25, len(page.strokes)))
            assert cancel.wait(8)
            raise grbl.GrblCancelled("Stopped", queue_cleared=True)
        on_trace(replace(resume, cursor=resume.limit))
        return grbl.ControllerStatus("Idle", origin, origin)

    def open_window():
        w = Workbench(fonts_path=tmp_path / "fonts")
        w.show()
        w.findChild(QTabWidget, "InspectorTabs").setCurrentIndex(1)
        wait_for(lambda: w.run_button.isEnabled())
        return w

    def close(w):
        w.pool.waitForDone(5000)
        w._mark_saved()
        w.close()
        app.processEvents()

    with patch("wordplotter.app.list_ports", return_value=[]), \
            patch("wordplotter.app.stream_page", side_effect=writer), \
            patch("wordplotter.recovery.reposition", side_effect=move), \
            patch.object(grbl.serial, "Serial", side_effect=AssertionError("no serial")), \
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        w = open_window()
        try:
            w.timeline.play.click()
            wait_for(lambda: w.timeline.cursor > 0)
            w.timeline.play.click()
            assert not calls and not runs
            w.run_button.click()
            wait_for(lambda: w.timeline.cursor == 5.25)
            assert w.timeline.live
            w.stop_button.click()
            wait_for(lambda: w.hardware_job is None)
            saved = Bookmark.load(w.recovery_path)
            assert saved.trace.cursor == 5.25 and saved.trace.actual == stop
        finally:
            close(w)
        w = open_window()
        try:
            t, r = w.timeline, w.recovery
            assert r.restore.isEnabled() and not r.resume.isEnabled()
            r.restore.click()
            wait_for(lambda: w.hardware_job is None)
            assert t.linked and t.cursor == 5.25 and r.resume.isEnabled()
            r.home.click()
            wait_for(lambda: w.hardware_job is None)
            assert r.record == saved and t.cursor == 0
            t.slider.setValue(15*t.SCALE)
            t.end.click()
            assert t.limit == 16
            t.slider.setValue(5*t.SCALE)
            assert len(calls) == 2
            t.slider.setSliderDown(True)
            t.slider.setValue(4*t.SCALE)
            assert len(calls) == 2 and t.cursor == 4
            t.slider.setSliderDown(False)
            wait_for(lambda: w.hardware_job is None)
            assert calls[-1][0] == "seek" and calls[-1][1].cursor == 4
            assert r.resume.isEnabled()
            r.resume.click()
            wait_for(lambda: w.hardware_job is None)
            assert runs[1].cursor == 4 and runs[1].limit == 16
            assert runs[1].origin == origin and runs[1].actual == (15., -30., .2)
            assert t.cursor == 16 and r.record.finished
            assert not r.restore.isEnabled() and not t.linked
            r.home.click()
            wait_for(lambda: w.hardware_job is None)
            t.play.click()
            assert not t.linked and w.run_button.isEnabled()
            slider = t.slider
            QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(20, 7))
            QTest.mouseMove(slider, QPoint(slider.width()//2, 7))
            QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(slider.width()//2, 7))
            assert .45 < t.cursor/t.count < .55 and len(calls) == 4
            w.ports.setEditText("COM99")
            assert not r.home.isEnabled()
            w.ports.setEditText("COM7")
            assert r.home.isEnabled()
            w.editor.setPlainText("改动后的内容")
            wait_for(lambda: not w.preview_dirty)
            assert r.record.key != page_layout_key(w._page()) and not r.home.isEnabled()
        finally:
            close(w)
