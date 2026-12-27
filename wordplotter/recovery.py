"""Explicitly armed hardware seeking and the last page's recovery record."""

import time
from dataclasses import replace
from multiprocessing import get_context

from PySide6.QtWidgets import QGridLayout, QLabel, QMessageBox, QPushButton

from .grbl import reposition, read_reference
from .playback import Bookmark
from .project import page_layout_key
from .tracking import Trace


class Recovery:
    def __init__(self, window, layout, path):
        self.window, self.path = window, path
        self.timeline = window.timeline
        self.record = Bookmark.load(path)
        self.anchor = self.job = self.sample = self.page = None
        self.key = self.port = ""
        self.last_save = 0.
        self.save_failed = False
        self.note = QLabel()
        self.note.setObjectName("Hint")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        grid = QGridLayout()
        layout.addLayout(grid)
        self.home = QPushButton("起始复位")
        self.restore = QPushButton("回到中断点")
        self.align = QPushButton("已对准起点")
        self.resume = QPushButton("从此续写")
        self.resume.setObjectName("Primary")
        self.align.setToolTip("设备重启后，手动对准原纸角和初始抬笔高度，再重新记录起点。")
        self.home.clicked.connect(lambda: self.move("home"))
        self.restore.clicked.connect(lambda: self.move("break"))
        self.align.clicked.connect(lambda: self.move("align"))
        self.resume.clicked.connect(self.continue_plot)
        for i, button in enumerate((self.home, self.restore, self.align, self.resume)):
            grid.addWidget(button, i//2, i%2)
        self.timeline.released.connect(self._release)
        self.timeline.changed.connect(self.update)
        self.timeline.unlink.connect(self.disarm)
        window.ports.currentTextChanged.connect(window._update_actions)

    def disarm(self):
        self.anchor = None
        self.timeline.linked = False
        self.timeline.refresh()
        self.window._update_actions()

    def update(self, *_):
        w, t, rec = self.window, self.timeline, self.record
        busy = w.hardware_job is not None or w.document_job is not None
        port = w._config().port
        page = self.job.page if self.job else w._page()
        if self.page is not page or port != self.port or w.preview_dirty:
            self.anchor = None
            self.port = port
            if self.page is not page:
                self.page = page
                if page and w.page_index < len(w.base_pages) and page is w.base_pages[w.page_index]:
                    self.key = w.page_keys[w.page_index]
                else:
                    self.key = page_layout_key(page) if page else ""
                t.reset(len(page.strokes) if page else 0)
            t.linked = False
            t.refresh()
        editing = not busy and w.drag_layout_button.isChecked()
        if editing:
            self.anchor = None
            t.clock.stop()
            t.refresh()
            w.view.set_writing_progress(None)
        match = bool(rec and rec.port == port and rec.key == self.key and rec.page_number == w.page_index+1
                     and rec.trace.limit <= t.count)
        ready = bool(not busy and match and not w.preview_dirty and not w.drag_layout_button.isChecked())
        self.home.setEnabled(ready)
        self.restore.setEnabled(ready and not rec.finished)
        self.align.setEnabled(ready)
        self.resume.setEnabled(ready and self.anchor is not None and t.cursor < t.limit)
        t.play.setEnabled(not busy and not editing)
        t.end.setEnabled(not busy and not editing)
        t.slider.setEnabled((not busy or t.live) and not w.preview_dirty and not editing)
        if self.job:
            note = "拖动进度条可临时查看其他位置，松开后回到实时进度。"
        elif not rec:
            note = "书写后可复位，拖动进度条补写。"
        elif not match:
            note = f"恢复记录仅适用于 {rec.port} · 第 {rec.page_number} 页原排版。"
        elif self.anchor:
            note = "已联动 · 松开滑块抬笔定位，点「从此续写」落笔。"
        elif rec.finished:
            note = "可复位后拖动进度条补写。"
        else:
            note = f"中断记录 · 第 {min(t.count, int(rec.trace.cursor)+1)} 笔。复位后可拖动补写。"
        if self.save_failed:
            note += " 记录未能保存到磁盘。"
        if t.linked != (self.anchor is not None):
            t.linked = self.anchor is not None
            t.refresh()
        self.note.setText(note)

    def _save(self):
        try:
            self.record.save(self.path)
            self.save_failed = False
        except OSError:
            self.save_failed = True
        self.last_save = time.monotonic()

    def begin(self, job, resume):
        self.anchor = self.sample = None
        self.job = job
        self.update()
        t = self.timeline
        t.reset(len(job.page.strokes))
        t.live = True
        t.limit = resume.limit if resume else t.count
        t.follow(resume.cursor if resume else 0, animate=False)

    def observe(self, sample):
        self.sample = sample
        self.record = Bookmark(self.key, self.job.config.port, self.job.page_number, sample)
        if time.monotonic() - self.last_save >= 1:
            self._save()
        self.timeline.follow(sample.cursor, animate=self.window.plot_phase == "running")

    def finish(self, status=None):
        t = self.timeline
        if self.sample is not None:
            if status is not None:
                self.sample = replace(self.sample, actual=status.wpos, cursor=self.sample.limit)
            self.record = Bookmark(self.key, self.job.config.port, self.job.page_number, self.sample,
                                   finished=status is not None)
            self._save()
        t.live = False
        t.follow(t.limit if status is not None else self.sample.cursor if self.sample else t.target, animate=False)
        self.job = self.sample = None

    def _release(self):
        self.update()
        if self.anchor and self.timeline.linked and self.window.hardware_job is None:
            self.move("seek")

    def move(self, target):
        self.update()
        w, rec, t = self.window, self.record, self.timeline
        if not self.home.isEnabled() or (target == "break" and not self.restore.isEnabled()):
            return
        config, page = w._config(), w._page()
        sample = rec.trace
        if target == "seek":
            if self.anchor is None:
                return
            sample = replace(self.anchor, cursor=t.cursor, limit=t.count)
        else:
            x, y, z = sample.origin if target != "break" else sample.actual
            instruction = ("已手动对准原纸角和初始抬笔高度？将读取当前位置作为新起点，不执行移动。"
                           if target == "align" else
                           f"将抬笔移至工作坐标 X {x:.3f}、Y {y:.3f} mm。请确认控制器未重新上电、原点未变化。"
                           "若已重启，请取消并手动对准纸角，再选「已对准起点」。")
            if QMessageBox.question(
                w, "确认定位并开启联动",
                f"{config.port} · 第 {rec.page_number} 页\n{instruction}\n\n"
                f"请确认纸张和笔未移动，抬高 {config.pen_lift_mm:g} mm 及平移范围内无障碍。"
                "定位成功后，松开进度滑块会自动移动笔架。点击「退出联动」可恢复纯预览。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
        t.clock.stop()
        cancel = get_context("spawn").Event()
        w.cancel = cancel
        w.hardware_kind = target
        self.pending = sample
        w.hardware_job = w._submit(target, lambda _:
            read_reference(config, cancel=cancel) if target == "align" else
            reposition(page, config, sample, target=target, confirmed=True, cancel=cancel))
        w.status_badge.setText("正在核对起点" if target == "align" else "正在抬笔定位")
        w._update_actions()

    def positioned(self, kind, status):
        w, t, sample = self.window, self.timeline, self.pending
        if kind == "align":
            def minus(a, b):
                return tuple(x-y for x, y in zip(a, b))
            actual = minus(status.wpos, minus(sample.origin, sample.actual))
            sample = Trace(status.wpos, minus(status.mpos, status.wpos), actual, sample.cursor, sample.limit)
            self.record = replace(self.record, trace=sample)
            self._save()
        if kind == "break":
            t.limit = sample.limit
        cursor = 0 if kind in ("home", "align") else sample.cursor
        self.anchor = replace(sample, actual=status.wpos, cursor=cursor)
        t.show_cursor(cursor)
        w.status_badge.setText("已定位 · 抬笔")
        x, y, _ = status.wpos
        w.motion_note.setText(f"工作坐标 X {x:.2f} · Y {y:.2f} mm。可拖动进度条或从此续写。")

    def continue_plot(self):
        self.update()
        if not self.resume.isEnabled():
            return
        w, t = self.window, self.timeline
        sample = replace(self.anchor, cursor=t.cursor, limit=t.limit)
        if w.result.warnings and not w._approve_layout_warnings():
            return
        if QMessageBox.question(
            w, "确认续写",
            f"{self.port} · 第 {w.page_index+1} 页\n从第 {int(sample.cursor)+1} 笔"
            f"（笔内 {sample.cursor % 1:.0%}）写至第 {sample.limit} 笔后返回原起点。\n"
            "请核对预览、纸张、抬笔空间和行程。中断位置按末次坐标估算，必要时可往前补几笔。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            w._resume_plot(sample)
