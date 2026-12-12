"""Select complete pen paths from recorded handwriting for a new capture draft."""

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QVBoxLayout, QWidget,
)

from .stroke_fonts import is_glyph_character
from .widgets import pen


def normalize_component(strokes):
    """Apply one translation and uniform scale to the complete, ordered selection."""
    if not strokes:
        return ()
    xs, ys = zip(*(point for stroke in strokes for point in stroke))
    left, right, top, bottom = min(xs), max(xs), min(ys), max(ys)
    cx, cy = (left + right) / 2, (top + bottom) / 2
    # Aim for an 80% ink box; limit magnification so a short dot stays small.
    scale = .8 / max(right - left, bottom - top, .4)
    return tuple(tuple((.5 + (x - cx) * scale, .5 + (y - cy) * scale) for x, y in stroke)
                 for stroke in strokes)


def paint_strokes(painter, frame, strokes):
    for stroke in strokes:
        path = QPainterPath()
        for index, (x, y) in enumerate(stroke):
            point = frame.topLeft() + QPointF(x * frame.width(), y * frame.height())
            (path.lineTo if index else path.moveTo)(point)
        if len(stroke) == 1:
            painter.drawPoint(path.currentPosition())
        else:
            painter.drawPath(path)


_COLORS = ("#08775e", "#4267ad", "#a85429", "#8c488e", "#007782", "#805c12")


class _PenPreview(QWidget):
    def __init__(self, name):
        super().__init__()
        self.setAccessibleName(name)
        self.setMinimumSize(152, 152)
        self.strokes = ()
        self.colors = {}
        self.cursor_row = -1

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height()) - 14
        frame = QRectF((self.width() - side)/2, (self.height() - side)/2, side, side)
        painter.fillRect(frame, QColor("#fffdf8"))
        painter.setPen(pen("#c5cbbf", 1))
        painter.drawRect(frame)
        # Paint checked paths above muted ones, even where they overlap.
        for i in sorted(range(len(self.strokes)), key=self.colors.__contains__):
            painter.setPen(pen(self.colors.get(i, "#c2c6c1"), 3 if i in self.colors else 2))
            paint_strokes(painter, frame, (self.strokes[i],))
        if self.cursor_row >= 0:
            stroke = self.strokes[self.cursor_row]
            color = _COLORS[self.cursor_row % len(_COLORS)]
            painter.setPen(pen(color, 1.5, dashed=self.cursor_row not in self.colors))
            paint_strokes(painter, frame, (stroke,))
            x, y = stroke[0]
            label = str(self.cursor_row + 1)
            width = painter.fontMetrics().horizontalAdvance(label) + 8
            badge = QRectF(min(frame.right()-width, frame.left()+side*x),
                           max(frame.top(), frame.top()+side*y-18), width, 18)
            painter.fillRect(badge, QColor(color))
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)


class ComponentPicker(QDialog):
    def __init__(self, parent, samples, current, edited):
        super().__init__(parent)
        self.setWindowTitle("从已记录字样提取部件")
        self.samples = samples
        self.current = current
        self.edited = edited
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.source = QComboBox()
        self.source.setAccessibleName("来源字样")
        self.source.addItems(sorted(samples))
        if current in samples:
            self.source.setCurrentText(current)
        form.addRow("来源字样", self.source)
        layout.addLayout(form)
        layout.addWidget(QLabel("勾选部件用到的整笔，可跳选。选中列表中的笔号可查看它的起点。"))

        previews = QHBoxLayout()
        self.paths = QListWidget()
        self.paths.setAccessibleName("勾选原样笔画")
        self.paths.setMaximumWidth(115)
        self.original = _PenPreview("原样选笔预览")
        self.result = _PenPreview("归一化部件预览")
        for title, widget in (("笔号", self.paths), ("原样", self.original), ("部件字格", self.result)):
            column = QVBoxLayout()
            column.addWidget(QLabel(title))
            column.addWidget(widget, 1)
            previews.addLayout(column, 1 if widget is self.paths else 2)
        layout.addLayout(previews, 1)
        self.target = QLineEdit()
        self.target.setAccessibleName("部件目标字")
        self.target.setPlaceholderText("输入一个字符，如 氵 或 木")
        if current not in samples and not edited:
            self.target.setText(current)
            self.target.selectAll()
        target_form = QFormLayout()
        target_form.addRow("部件目标字", self.target)
        layout.addLayout(target_form)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.load = buttons.button(QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.source.currentTextChanged.connect(self._change_source)
        self.paths.itemChanged.connect(self._update_selection)
        self.paths.currentRowChanged.connect(self._highlight)
        self.target.textChanged.connect(self._update_action)
        self._change_source(self.source.currentText())
        self.resize(560, 380)

    def _change_source(self, char):
        self.original.strokes = self.samples[char]
        with QSignalBlocker(self.paths):
            self.paths.clear()
            for i in range(len(self.original.strokes)):
                item = QListWidgetItem(f"第 {i+1} 笔", self.paths)
                item.setCheckState(Qt.CheckState.Unchecked)
            self.paths.setCurrentRow(0)
        self._highlight(self.paths.currentRow())
        self._update_selection()

    def _highlight(self, row):
        self.original.cursor_row = row
        self.original.update()

    def _update_selection(self):
        rows = [i for i in range(self.paths.count()) if self.paths.item(i).checkState() == Qt.CheckState.Checked]
        self.original.colors = {i: _COLORS[i % len(_COLORS)] for i in rows}
        self.result.strokes = normalize_component([self.original.strokes[i] for i in rows])
        self.result.colors = dict(enumerate(self.original.colors.values()))
        self.original.update()
        self.result.update()
        self._update_action()

    def _update_action(self):
        target = self.target.text()
        valid = is_glyph_character(target)
        self.load.setEnabled(valid and bool(self.result.strokes))
        caption = "载入采样字格"
        note = ""
        if not valid:
            note = "请输入一个可显示的字符。"
        elif self.edited and target == self.current:
            caption = "替换当前字格草稿"
            note = f"将替换「{target}」字格中尚未保存的笔画。"
        elif self.edited:
            caption = f"保存「{self.current}」并载入部件"
        if valid and target in self.samples:
            note += f"「{target}」已有原样。载入后可恢复原样，换字或保存字样时才会替换。"
        self.load.setText(caption)
        self.status.setText(f"已选 {len(self.result.strokes)} / {self.paths.count()} 笔　{note}".rstrip())
