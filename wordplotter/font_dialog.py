"""Local handwriting capture and preview for the stroke-font library."""

from collections import Counter

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QShortcut
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListView, QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton,
    QStyle, QStyledItemDelegate, QVBoxLayout,
)

from .stroke_fonts import GLYPH_SAMPLES, MIN_SAMPLES, StrokeFont, is_glyph_character, make_font
from .widgets import SketchCanvas, pen


def _paint_strokes(painter, frame, strokes):
    for stroke in strokes:
        path = QPainterPath()
        for index, (x, y) in enumerate(stroke):
            point = frame.topLeft() + QPointF(x * frame.width(), y * frame.height())
            (path.lineTo if index else path.moveTo)(point)
        if len(stroke) == 1:
            painter.drawPoint(path.currentPosition())
        else:
            painter.drawPath(path)


class GlyphCanvas(SketchCanvas):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(284, 284)
        self.setAccessibleName("手写采样字格")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setTabletTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._input = None

    def _frame(self):
        side = min(self.width(), self.height()) - 16
        return QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = self._frame()
        painter.setPen(pen("#769382" if self.hasFocus() else "#aab7aa", 1))
        painter.setBrush(QColor("#fffdf8"))
        painter.drawRect(frame)
        painter.setPen(pen("#dddcd0", 1, dashed=True))
        painter.drawLine(frame.topLeft(), frame.bottomRight())
        painter.drawLine(frame.topRight(), frame.bottomLeft())
        center = frame.center()
        painter.setPen(pen("#c5cbbf", 1, dashed=True))
        painter.drawLine(QPointF(frame.left(), center.y()), QPointF(frame.right(), center.y()))
        painter.drawLine(QPointF(center.x(), frame.top()), QPointF(center.x(), frame.bottom()))
        painter.setPen(pen("#116c55", 3))
        _paint_strokes(painter, frame, self.strokes)
        if self.active:
            _paint_strokes(painter, frame, (self.active,))

    def _begin_stroke(self, position, source):
        if self.active is None and self._frame().contains(position):
            self._input = source
            self.active = [self._normal_point(position)]
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.update()

    def _extend_stroke(self, position):
        x, y = self._normal_point(position)
        last_x, last_y = self.active[-1]
        if abs(x - last_x) + abs(y - last_y) >= .004:
            self.active.append((x, y))
            self.update()

    def _end_stroke(self, position):
        self._extend_stroke(position)
        self.strokes.append(self.active)
        self._cancel_stroke()
        self.changed.emit()

    def _cancel_stroke(self):
        self.active = None
        self._input = None
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._begin_stroke(event.position(), "mouse")

    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._input == "mouse":
            self._extend_stroke(event.position())

    def mouseReleaseEvent(self, event):
        if self._input == "mouse" and event.button() == Qt.MouseButton.LeftButton:
            self._end_stroke(event.position())

    def tabletEvent(self, event):
        # Accept tablet events so Qt does not also synthesize mouse events for the pen.
        event.accept()
        kind = event.type()
        tip = event.button() == Qt.MouseButton.LeftButton
        if kind == QEvent.Type.TabletPress and tip:
            self._begin_stroke(event.position(), "tablet")
        elif self._input == "tablet":
            if kind == QEvent.Type.TabletMove and event.buttons() & Qt.MouseButton.LeftButton:
                self._extend_stroke(event.position())
            elif kind == QEvent.Type.TabletRelease and tip:
                self._end_stroke(event.position())

    def event(self, event):
        kind = event.type()
        if kind in (QEvent.Type.Hide, QEvent.Type.WindowDeactivate):
            self._cancel_stroke()
        elif kind == QEvent.Type.UngrabMouse and self._input == "mouse":
            self._cancel_stroke()
        elif kind in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.update()
        return super().event(event)

    def clear(self):
        self.set_strokes(())

    def set_strokes(self, strokes):
        self.strokes = [list(stroke) for stroke in strokes]
        self._cancel_stroke()
        self.changed.emit()

    def undo(self):
        if self.strokes:
            self.set_strokes(self.strokes[:-1])


def _character_grid(name, size):
    grid = QListWidget()
    grid.setAccessibleName(name)
    grid.setViewMode(QListView.ViewMode.IconMode)
    grid.setMovement(QListView.Movement.Static)
    grid.setResizeMode(QListView.ResizeMode.Adjust)
    grid.setGridSize(size)
    grid.setUniformItemSizes(True)
    grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    grid.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
    return grid


class HandwritingDialog(QDialog):
    def __init__(self, parent, font: StrokeFont | None = None):
        super().__init__(parent)
        self.setWindowTitle("补写采样字" if font else "学习我的笔迹")
        self.resize(626, 566)
        self.samples = dict(font.glyphs) if font else {}
        self._source_font = font
        self.font = None
        self.char = ""

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(font.name if font else "我的笔迹")
        self.name.setMaxLength(80)
        form.addRow("字库名称", self.name)
        target_row = QHBoxLayout()
        self.character = QLineEdit()
        self.character.setMaxLength(2)  # A supplementary character occupies two UTF-16 code units in Qt.
        self.character.setFixedWidth(72)
        self.use_char = QPushButton("换字")
        self.use_char.clicked.connect(self._choose_character)
        self.character.returnPressed.connect(self._choose_character)
        self.character.setAccessibleName("输入采样字")
        self.character_error = QLabel()
        self.character_error.setStyleSheet("color: #9c412f;")
        self.character_error.setWordWrap(True)
        self.character.textChanged.connect(self.character_error.clear)
        target_row.addWidget(self.character)
        target_row.addWidget(self.use_char)
        target_row.addWidget(self.character_error, 1)
        form.addRow("输入采样字", target_row)
        layout.addLayout(form)
        info = QLabel("在字格内按平时的笔顺书写，松开鼠标或抬笔即结束一笔。换字时会保留当前字样。")
        info.setWordWrap(True)
        layout.addWidget(info)

        workspace = QHBoxLayout()
        writing = QVBoxLayout()
        current = QHBoxLayout()
        self.example = QLabel()
        self.example.setTextFormat(Qt.TextFormat.PlainText)
        self.example.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.example.setMinimumSize(46, 44)
        self.example.setStyleSheet("font-size: 28px; background: #eee7db; border-radius: 5px;")
        self.glyph_status = QLabel()
        self.glyph_status.setWordWrap(True)
        current.addWidget(self.example)
        current.addWidget(self.glyph_status, 1)
        writing.addLayout(current)
        self.canvas = GlyphCanvas()
        self.canvas.changed.connect(self._sync)
        writing.addWidget(self.canvas, 1)

        actions = QHBoxLayout()
        self.undo = QPushButton("撤销一笔")
        self.undo.clicked.connect(self.canvas.undo)
        self.clear = QPushButton("清空字格")
        self.clear.clicked.connect(self.canvas.clear)
        self.restore = QPushButton("恢复原样")
        self.restore.clicked.connect(self._restore_character)
        actions.addWidget(self.undo)
        actions.addWidget(self.clear)
        actions.addWidget(self.restore)
        actions.addStretch()
        writing.addLayout(actions)
        workspace.addLayout(writing, 1)

        choices = QVBoxLayout()
        self.recommended_label = QLabel()
        choices.addWidget(self.recommended_label)
        cell = QSize(38, 31)
        self.recommended = _character_grid("推荐采样字", cell)
        self.recommended.setFixedSize(cell.width() * 5 + 8, cell.height() * ((len(GLYPH_SAMPLES) + 4) // 5) + 8)
        self.recommended.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recommended_items = {char: self._add_character(self.recommended, char) for char in GLYPH_SAMPLES}
        choices.addWidget(self.recommended)
        self.sampled_label = QLabel()
        choices.addWidget(self.sampled_label)
        self.sampled = _character_grid("已采样字", cell)
        self.sampled.setMinimumHeight(cell.height() * 2 + 8)
        self.sampled.setFixedWidth(self.recommended.width())
        self.sampled_items = {char: self._add_character(self.sampled, char) for char in self.samples}
        choices.addWidget(self.sampled, 1)
        for grid in (self.recommended, self.sampled):
            grid.setAccessibleDescription("用方向键选择，按 Enter 换字。")
            grid.itemClicked.connect(self._select_character)
            grid.itemActivated.connect(self._select_character)
        workspace.addLayout(choices)
        layout.addLayout(workspace, 1)

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("生成个人字库的最低采样进度")
        self.progress.setRange(0, MIN_SAMPLES)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.generate = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.generate.setText("生成并使用")
        self.generate.setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.next_char = QPushButton("保存字样，写下一个")
        self.next_char.clicked.connect(self._next_character)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer = QHBoxLayout()
        footer.addWidget(self.next_char)
        footer.addStretch()
        footer.addWidget(buttons)
        layout.addLayout(footer)
        for button in (self.use_char, self.undo, self.clear, self.restore, self.next_char, *buttons.buttons()):
            button.setAutoDefault(False)
            button.setDefault(False)

        undo_shortcut = QShortcut(QKeySequence.StandardKey.Undo, self.canvas)
        undo_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        undo_shortcut.activated.connect(self.undo.click)
        self.undo.setToolTip(f"撤销一笔（字格获得焦点时按 {undo_shortcut.key().toString(QKeySequence.SequenceFormat.NativeText)}）")
        for key in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(self.next_char.click)
        self.name.textChanged.connect(self._sync)
        self._set_character(next((char for char in GLYPH_SAMPLES if char not in self.samples), GLYPH_SAMPLES[0]))
        self.canvas.setFocus()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # QDialog otherwise activates its first enabled action when Return is unhandled.
            focused = self.focusWidget()
            if isinstance(focused, QPushButton) and not event.isAutoRepeat():
                focused.click()
            event.accept()
            return
        super().keyPressEvent(event)

    @staticmethod
    def _add_character(grid, char):
        item = QListWidgetItem(char, grid)
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        item.setSizeHint(grid.gridSize() - QSize(4, 3))
        return item

    def _current_strokes(self):
        return tuple(tuple(stroke) for stroke in self.canvas.strokes)

    def _next_recommendation(self):
        after = GLYPH_SAMPLES.find(self.char) + 1
        ordered = GLYPH_SAMPLES[after:] + GLYPH_SAMPLES[:after]
        return next((char for char in ordered if char != self.char and char not in self.samples), None)

    def _sync(self):
        saved = self.samples.get(self.char)
        strokes = self.canvas.strokes
        new_sample = saved is None and bool(strokes)
        modified = saved is not None and self._current_strokes() != saved
        count = len(self.samples) + new_sample
        self.undo.setEnabled(bool(strokes))
        self.clear.setEnabled(bool(strokes))
        self.restore.setEnabled(modified)
        next_target = self._next_recommendation()
        self.next_char.setEnabled(next_target is not None and bool(strokes or saved))
        self.next_char.setToolTip(
            f"保存字样并切换到「{next_target}」（Ctrl+Enter）" if next_target
            else "没有其他待采样的推荐字，可输入其他字。"
        )
        has_name = bool(self.name.text().strip())
        self.generate.setEnabled(count >= MIN_SAMPLES and has_name)
        self.progress.setValue(min(count, MIN_SAMPLES))
        remaining = MIN_SAMPLES - count
        progress = f"再写 {remaining} 个不同的字即可生成字库" if remaining > 0 else "已达到生成字库所需的样本数"
        if remaining <= 0 and not has_name:
            progress = "请输入字库名称"
        draft = "（含当前字样）" if new_sample else ""
        self.status.setText(f"已采样 {count} 个字{draft} · {progress}")
        self.sampled_label.setText(f"已记录字样（{len(self.samples)}）")
        done = sum(char in self.samples for char in GLYPH_SAMPLES)
        self.recommended_label.setText(f"推荐字（{done}/{len(GLYPH_SAMPLES)}）")
        if saved is not None and not strokes:
            current = "字格已清空，写入新笔画后可替换原样。"
        elif strokes:
            state = "已有样本" if saved is not None and not modified else "当前字样"
            current = f"{state} · {len(strokes)} 笔"
        else:
            current = "待采样"
        self.glyph_status.setText(current)

    def _remember_character(self):
        if self.canvas.strokes:
            self.samples[self.char] = self._current_strokes()
            if self.char not in self.sampled_items:
                with QSignalBlocker(self.sampled):
                    self.sampled_items[self.char] = self._add_character(self.sampled, self.char)

    def _set_character(self, char: str):
        self.char = char
        self.character.setText(char)
        self.character.selectAll()
        self.character_error.clear()
        self.example.setText(char)
        for grid, items in ((self.recommended, self.recommended_items), (self.sampled, self.sampled_items)):
            with QSignalBlocker(grid):
                grid.setCurrentItem(items.get(char))
        self.canvas.set_strokes(self.samples.get(char, ()))

    def _switch_character(self, char):
        if char != self.char:
            self._remember_character()
            self._set_character(char)

    def _select_character(self, item):
        self._switch_character(item.text())
        self.character.setText(self.char)
        self.character_error.clear()
        self.canvas.setFocus()

    def _choose_character(self):
        char = self.character.text()
        if not is_glyph_character(char):
            self.character_error.setText("请输入一个可显示的汉字、字母、数字或符号。")
            self.character.setFocus()
            self.character.selectAll()
            return
        self._switch_character(char)
        self.canvas.setFocus()

    def _next_character(self):
        char = self._next_recommendation()
        if char is not None:
            self._switch_character(char)
            self.canvas.setFocus()

    def _restore_character(self):
        self.canvas.set_strokes(self.samples[self.char])
        self.canvas.setFocus()

    def accept(self):
        self._remember_character()
        source = self._source_font
        try:
            self.font = make_font(self.name.text(), self.samples, personal=True,
                                  notice=source.notice if source else "",
                                  advances=source.advances if source else None)
        except ValueError as error:
            self._sync()
            QMessageBox.warning(self, "无法生成个人字库", str(error))
            return
        super().accept()


_SOURCE_LABELS = {
    "sample": "原始手写", "font": "导入字形", "learned": "学习生成",
    "fallback": "内置补字", "missing": "缺字", "space": "空白",
}


class _PreviewGlyphDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(52, 60)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(option.font)
        cell = QRectF(option.rect).adjusted(2, 2, -2, -2)
        if option.state & QStyle.StateFlag.State_Selected:
            painter.setPen(pen("#997c4e", 1))
            painter.setBrush(QColor("#eddbb6"))
            painter.drawRoundedRect(cell, 4, 4)
        char = index.data()
        strokes, source = index.data(Qt.ItemDataRole.UserRole)
        frame = QRectF(cell.center().x() - 16, cell.top() + 4, 32, 32)
        if source == "missing":
            painter.setPen(pen("#9c412f", 1.3, dashed=True))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(frame.adjusted(5, 3, -5, -3))
        else:
            painter.setPen(pen("#49463c", 1.65))
            _paint_strokes(painter, frame, strokes or ())
        painter.setPen(QColor("#49463c"))
        caption = cell.adjusted(1, 37, -1, 0)
        painter.drawText(caption, Qt.AlignmentFlag.AlignCenter, char if source != "space" else "空格")
        painter.restore()


class FontPreviewDialog(QDialog):
    def __init__(self, parent, font: StrokeFont, example: str):
        super().__init__(parent)
        self.font = font
        self.setWindowTitle(f"预览字库 · {font.name}")
        self.resize(638, 365)
        layout = QVBoxLayout(self)
        self.text = QLineEdit()
        self.text.setMaxLength(64)
        self.text.setText(example or "月书写字 · 你好 Aa123")
        self.text.setPlaceholderText("输入要检查的字样")
        self.text.setAccessibleName("预览文字")
        layout.addWidget(self.text)
        self.preview = _character_grid("预览字格", QSize(54, 62))
        self.preview.setItemDelegate(_PreviewGlyphDelegate(self.preview))
        self.preview.setMinimumSize(320, 154)
        layout.addWidget(self.preview, 1)
        self.selection = QLabel()
        self.selection.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.selection)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.preview.currentItemChanged.connect(self._show_source)
        self.text.textChanged.connect(self._refresh)
        self._refresh()

    def _show_source(self, item, _previous=None):
        self.selection.setVisible(item is not None)
        if item is not None:
            _, source = item.data(Qt.ItemDataRole.UserRole)
            char = item.text() if source != "space" else "空格"
            codepoint = f" U+{ord(char):04X}" if source == "missing" else ""
            self.selection.setText(f"所选字符「{char}」{codepoint} · {_SOURCE_LABELS[source]}")

    def _refresh(self):
        row = self.preview.currentRow()
        counts = Counter()
        with QSignalBlocker(self.preview):
            self.preview.clear()
            for char in self.text.text():
                strokes, source = ((), "space") if char.isspace() else self.font.resolve(char)
                item = QListWidgetItem(char, self.preview)
                item.setData(Qt.ItemDataRole.UserRole, (strokes, source))
                item.setToolTip(_SOURCE_LABELS[source])
                counts[source] += 1
            if self.preview.count():
                self.preview.setCurrentRow(max(0, min(row, self.preview.count() - 1)))
        self._show_source(self.preview.currentItem())
        detail = " · ".join(f"{label} {counts[source]}" for source, label in _SOURCE_LABELS.items()
                            if source != "space" and counts[source])
        self.summary.setText(f"字库共 {len(self.font.glyphs):,} 个字形" + (f" · {detail}" if detail else ""))
