"""Offline scrubbing, live position interpolation and local recovery records."""

import json
import math
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider, QStyle, QVBoxLayout, QWidget

from .tracking import Trace


@dataclass(frozen=True)
class Bookmark:
    key: str
    port: str
    page_number: int
    trace: Trace
    finished: bool = False

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(asdict(self), allow_nan=False).encode()
        output = QSaveFile(str(path))
        if not output.open(QIODevice.OpenModeFlag.WriteOnly) or output.write(data) != len(data) or not output.commit():
            raise OSError(output.errorString())

    @classmethod
    def load(cls, path: Path):
        try:
            if path.stat().st_size > 4096:
                return None
            data = json.loads(path.read_bytes())
            sample = data.pop("trace")
            for name in ("origin", "offset", "actual"):
                xyz = tuple(sample[name])
                if len(xyz) != 3 or not all(type(v) in (int, float) and math.isfinite(v) for v in xyz):
                    return None
                sample[name] = xyz
            trace = Trace(**sample)
            record = cls(trace=trace, **data)
            if (type(trace.limit) is int and type(trace.cursor) in (int, float)
                    and 0 <= trace.cursor <= trace.limit and type(record.page_number) is int
                    and isinstance(record.port, str) and isinstance(record.key, str)
                    and type(record.finished) is bool):
                return record
        except (AttributeError, KeyError, ValueError, TypeError, OSError, RecursionError, OverflowError):
            pass
        return None


class StrokeSlider(QSlider):
    """Click anywhere to jump. Only a deliberate mouse release can seek hardware."""

    mark = None

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.mark is not None:
            handle = self.style().pixelMetric(QStyle.PixelMetric.PM_SliderLength, None, self)
            x = round(handle/2 + (self.width()-handle) * self.mark)
            with QPainter(self) as painter:
                painter.fillRect(x-1, 1, 3, self.height()-2, QColor("#c65b31"))

    def _pick(self, event):
        handle = self.style().pixelMetric(QStyle.PixelMetric.PM_SliderLength, None, self)
        x = round(event.position().x() - handle/2)
        self.setSliderPosition(QStyle.sliderValueFromPosition(0, self.maximum(), x, max(1, self.width()-handle)))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self._pick(event)
            event.accept()

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self._pick(event)

    def mouseReleaseEvent(self, event):
        if self.isSliderDown() and event.button() == Qt.MouseButton.LeftButton:
            self._pick(event)
            self.setSliderDown(False)

    def wheelEvent(self, event):
        event.ignore()


class Timeline(QWidget):
    unlink = Signal()
    released = Signal()
    changed = Signal()
    SCALE = 100

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.count = self.cursor = self.limit = 0
        self.live = self.linked = False
        self.target = self.previous = self.since = 0.
        self.slider = StrokeSlider(Qt.Orientation.Horizontal)
        self.slider.setObjectName("InkSlider")
        self.slider.setAccessibleName("书写进度")
        self.slider.setToolTip("拖动预览笔迹，左右键逐笔调整。联动开启时，松开鼠标才会抬笔定位。")
        self.slider.setSingleStep(self.SCALE)
        self.slider.setPageStep(10*self.SCALE)
        self.slider.sliderPressed.connect(self._pressed)
        self.slider.sliderReleased.connect(self._released)
        self.slider.valueChanged.connect(self._scrub)
        self.mode = QLabel("预览")
        self.mode.setObjectName("PageBadge")
        self.info = QLabel()
        self.info.setObjectName("Hint")
        self.info.setMinimumWidth(0)
        self.play = QPushButton("演示")
        self.play.setToolTip("离线播放书写过程，始终不发送指令")
        self.play.clicked.connect(self._play)
        self.end = QPushButton("设为终点")
        self.end.setToolTip("补写到当前笔为止，再把滑块移回漏字开头。再次点击清除终点。")
        self.end.clicked.connect(self._mark)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 4, 12, 0)
        layout.setSpacing(1)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        bar.addWidget(self.mode)
        bar.addWidget(self.info, 1)
        bar.addWidget(self.play)
        bar.addWidget(self.end)
        layout.addLayout(bar)
        layout.addWidget(self.slider)
        self.clock = QTimer(self)
        self.clock.setInterval(33)
        self.clock.timeout.connect(self._tick)
        self.reset(0)

    def reset(self, count):
        self.clock.stop()
        self.count = self.limit = count
        self.live = self.linked = False
        self.cursor = self.target = 0.
        with QSignalBlocker(self.slider):
            self.slider.setRange(0, count*self.SCALE)
            self.slider.setValue(0)
        self.view.set_writing_progress(None)
        self.setVisible(bool(count))
        self.refresh()

    def refresh(self):
        self.mode.setText("试看" if self.slider.isSliderDown() else "书写" if self.live else
                          "联动" if self.linked else "预览")
        mark = self.limit / self.count if self.limit < self.count else None
        if mark != self.slider.mark:
            self.slider.mark = mark
            self.slider.update()
        self.play.setToolTip("关闭自动定位，恢复纯预览" if self.linked else "离线演示，不会发送运动指令")
        self.play.setText("退出联动" if self.linked else "停止演示" if self.clock.isActive() and not self.live else "演示")
        self.end.setText("清除终点" if self.limit < self.count else "设为终点")
        n = min(int(self.cursor)+1, self.count)
        percent = self.cursor*100/max(1,self.count)
        suffix = f" · 至 {self.limit}" if self.limit < self.count else ""
        full = f"{percent:.1f}%  ·  {n} / {self.count} 笔{suffix}"
        self.info.setToolTip(full)
        self.info.setText(full if self.info.fontMetrics().horizontalAdvance(full) <= self.info.width()
                          else f"{percent:.0f}% · {n} 笔{suffix}")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh()

    def show_cursor(self, value):
        self.cursor = max(0., min(value, self.count))
        with QSignalBlocker(self.slider):
            self.slider.setValue(round(self.cursor * self.SCALE))
        self.view.set_writing_progress(int(self.cursor), self.cursor % 1)
        self.refresh()

    def follow(self, cursor, *, animate):
        self.target = cursor
        if self.slider.isSliderDown():
            return
        if not animate or cursor <= self.cursor:
            self.clock.stop()
            self.show_cursor(cursor)
            return
        self.previous, self.since = self.cursor, time.monotonic()
        self.clock.start()

    def _tick(self):
        if self.live:
            fraction = min(1., (time.monotonic()-self.since)/.18)
            value = self.previous + (self.target-self.previous)*fraction
            if fraction >= 1.:
                self.clock.stop()
        else:
            value = min(self.limit, self.previous + (time.monotonic()-self.since)*18)
            if value >= self.limit:
                self.clock.stop()
        self.show_cursor(value)

    def _pressed(self):
        self.clock.stop()
        self.refresh()

    def _scrub(self, value):
        self.clock.stop()
        self.show_cursor(value/self.SCALE)
        if not self.live:
            self.changed.emit()
        elif not self.slider.isSliderDown():
            self.show_cursor(self.target)

    def _released(self):
        if self.live:
            self.show_cursor(self.target)
        else:
            # Snap to a complete stroke for manual repairs. Breakpoints keep
            # their exact fractional cursor until explicitly scrubbed.
            self.show_cursor(int(self.slider.value()/self.SCALE))
            self.released.emit()

    def _mark(self):
        self.clock.stop()
        self.limit = self.count if self.limit < self.count else min(self.count, int(self.cursor)+1)
        self.refresh()
        self.changed.emit()

    def _play(self):
        if self.linked:
            self.unlink.emit()
            return
        if self.clock.isActive():
            self.clock.stop()
            self.view.set_writing_progress(None)
            self.refresh()
            self.changed.emit()
            return
        if self.cursor >= self.limit:
            self.show_cursor(0)
        self.previous, self.since = self.cursor, time.monotonic()
        self.clock.start()
        self.refresh()
        self.changed.emit()
