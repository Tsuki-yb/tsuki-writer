"""Local handwriting capture and preview for the stroke-font library."""

from collections import Counter
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, QSignalBlocker, QStandardPaths, Qt
from PySide6.QtGui import QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListView, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)

from .capture_component import ComponentPicker, paint_strokes
from .font import glyph
from .handwriting_sampling import DRAFT_SUFFIX, SAMPLE_GOALS, SamplingDraft, practice_characters
from .model import FontGlyph, Strokes
from .stroke_fonts import StrokeFont, is_glyph_character, make_font
from .widgets import SketchCanvas, pen


_STYLE_STARTERS = tuple("永月日木明好林思字国回水山人Aaf09。")


def _square_frame(bounds):
    side = min(bounds.width(), bounds.height()) - 16
    center = QRectF(bounds).center()
    return QRectF(center.x() - side / 2, center.y() - side / 2, side, side)


def _paint_glyph_grid(painter, frame, focused=False):
    painter.setPen(pen("#769382" if focused else "#aab7aa", 1))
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
    painter.setBrush(Qt.BrushStyle.NoBrush)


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
        return _square_frame(self.rect())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = self._frame()
        _paint_glyph_grid(painter, frame, self.hasFocus())
        paint_strokes(painter, frame, self.strokes)
        if self.active:
            paint_strokes(painter, frame, (self.active,))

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


@dataclass(frozen=True)
class ReviewedSample:
    """A preview rewrite request with ink already captured in the review cell."""

    char: str
    strokes: Strokes


class HandwritingDialog(QDialog):
    def __init__(self, parent, font: StrokeFont | None = None, *, document_text: str = "",
                 drafts_path: Path | None = None, start_character: str | ReviewedSample = "", missing_characters=()):
        super().__init__(parent)
        self.setWindowTitle("补充训练参考 · 另存 v6" if font else "从手写参考字学习风格 · v6")
        self.resize(736, 632)
        self.samples = {}
        if font is not None:
            self.samples = dict(font.sample_glyphs if font.personal else font.glyphs)
        self._notice = font.notice if font else ""
        self._advances = {char: width for char, width in font.advances.items() if char in self.samples} if font else {}
        self._document_counts = dict(Counter(char for char in document_text if is_glyph_character(char)).most_common())
        self._missing_targets = tuple(char for char in missing_characters if char in self._document_counts)
        self._drafts_path = drafts_path
        self._draft_file = None
        self._saved_state = (font.name if font else "我的笔迹", self.samples.copy())
        self.reference_font = None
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
        info = QLabel("任选一个熟悉的字写完整，即可开始学习。想多写几个，可选左右结构的「明」、"
                      "上下结构的「思」、包围结构的「国」或常用字母数字。已写和未写的字都由模型生成。")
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
        self.undo = QPushButton("撤销一段")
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
        targets = QHBoxLayout()
        self.target_mode = QComboBox()
        self.target_mode.setAccessibleName("参考字来源")
        self.target_mode.addItem("按结构选参考", "practice")
        self.target_mode.addItem(f"从文稿选参考（{len(self._document_counts):,}）", "document")
        self.target_mode.model().item(1).setEnabled(bool(self._document_counts))
        if self._missing_targets:
            self.target_mode.addItem(f"文档缺字（{len(self._missing_targets):,}）", "missing")
        self.goal = QComboBox()
        self.goal.setAccessibleName("常用笔形候选范围")
        for goal in SAMPLE_GOALS:
            self.goal.addItem(f"{goal} 个候选", goal)
        targets.addWidget(self.target_mode, 1)
        targets.addWidget(self.goal)
        choices.addLayout(targets)
        cell = QSize(38, 32)
        self.recommended = _character_grid("推荐采样字", cell)
        self.recommended.setMinimumSize(cell.width() * 6 + 20, cell.height() * 4 + 6)
        choices.addWidget(self.recommended, 3)
        self.sampled_label = QLabel()
        recorded_row = QHBoxLayout()
        recorded_row.addWidget(self.sampled_label, 1)
        self.reuse_component = QPushButton("提取部件…")
        self.reuse_component.setToolTip("从已记录的字样勾选整笔，载入可编辑的部件字格。")
        self.reuse_component.clicked.connect(self._reuse_component)
        self.reuse_component.setVisible(font is not None and font.style_revision == 5)
        recorded_row.addWidget(self.reuse_component)
        choices.addLayout(recorded_row)
        self.review_filter = QLineEdit()
        self.review_filter.setPlaceholderText("输入要检查的字")
        self.review_filter.setAccessibleName("筛选已采样字")
        choices.addWidget(self.review_filter)
        self.sampled = _character_grid("已采样字", QSize(54, 62))
        self.sampled.setItemDelegate(_PreviewGlyphDelegate(self.sampled))
        self.sampled.setMinimumHeight(70)
        self.sampled_items = {}
        self._refresh_samples()
        self.review_filter.textChanged.connect(self._filter_samples)
        choices.addWidget(self.sampled, 2)
        for grid in (self.recommended, self.sampled):
            grid.setAccessibleDescription("用方向键选择，按 Enter 换字。")
            grid.itemClicked.connect(self._select_character)
            grid.itemActivated.connect(self._select_character)
        workspace.addLayout(choices, 1)
        layout.addLayout(workspace, 1)

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.draft_status = QLabel()
        self.draft_status.setTextFormat(Qt.TextFormat.PlainText)
        self.draft_status.setWordWrap(True)
        self.draft_status.hide()
        layout.addWidget(self.draft_status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.generate = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.generate.setText("重新学习并另存 v6" if font else "学习风格并使用")
        self.generate.setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("关闭")
        self.open_draft = QPushButton("打开草稿…")
        self.open_draft.clicked.connect(self._open_draft)
        self.save_draft = QPushButton("保存草稿…")
        self.save_draft.clicked.connect(self._save_draft)
        self.next_char = QPushButton("保存字样，写下一个")
        self.next_char.clicked.connect(self._next_character)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer = QHBoxLayout()
        footer.addWidget(self.next_char)
        footer.addStretch()
        footer.addWidget(self.open_draft)
        footer.addWidget(self.save_draft)
        footer.addWidget(buttons)
        layout.addLayout(footer)
        for button in (self.use_char, self.undo, self.clear, self.restore, self.next_char,
                       self.open_draft, self.save_draft, self.reuse_component, *buttons.buttons()):
            button.setAutoDefault(False)
            button.setDefault(False)

        undo_shortcut = QShortcut(QKeySequence.StandardKey.Undo, self.canvas)
        undo_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        undo_shortcut.activated.connect(self.undo.click)
        self.undo.setToolTip(f"撤销末段线条（字格获得焦点时按 {undo_shortcut.key().toString(QKeySequence.SequenceFormat.NativeText)}）")
        for key in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(self.next_char.click)
        save_shortcut = QShortcut(QKeySequence.StandardKey.Save, self)
        save_shortcut.activated.connect(self.save_draft.click)
        self.name.textChanged.connect(self._sync)
        self.goal.currentIndexChanged.connect(self._change_targets)
        self.target_mode.currentIndexChanged.connect(self._change_targets)
        self._refresh_targets()
        review = start_character if isinstance(start_character, ReviewedSample) else None
        first = review.char if review else start_character
        first = first if is_glyph_character(first) else self._next_recommendation()
        self._set_character(first or next(iter(self._targets), "永"))
        if review:
            self.canvas.set_strokes(review.strokes)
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

    def _document_mode(self):
        return self.target_mode.currentData() != "practice"

    def _refresh_targets(self):
        document_mode = self._document_mode()
        self.goal.setVisible(not document_mode)
        mode = self.target_mode.currentData()
        if mode == "missing":
            self._targets = self._missing_targets
        elif document_mode:
            self._targets = tuple(self._document_counts)
        else:
            size = self.goal.currentData()
            self._targets = _STYLE_STARTERS if size == len(_STYLE_STARTERS) else practice_characters(size)
        self._target_rows = {char: row for row, char in enumerate(self._targets)}
        with QSignalBlocker(self.recommended):
            self.recommended.clear()
            self.recommended_items = {char: self._add_character(self.recommended, char) for char in self._targets}
            for char in self._targets:
                self._mark_target(char)

    def _mark_target(self, char):
        item = self.recommended_items.get(char)
        if item is None:
            return
        sampled = char in self.samples
        item.setBackground(QColor("#e2eddf") if sampled else Qt.GlobalColor.transparent)
        frequency = ""
        if self._document_mode() and char in self._document_counts:
            frequency = f" · 文档中出现 {self._document_counts[char]} 次"
        item.setToolTip(f"{'已采样' if sampled else '可选参考'}{frequency}")

    def _change_targets(self):
        self._remember_character()
        self._refresh_targets()
        if self.char in self._target_rows:
            char = self.char
        else:
            char = self._next_recommendation() or next(iter(self._targets), self.char)
        if char == self.char:
            self._select_current_items()
            self._sync()
        else:
            self._set_character(char)

    def _refresh_samples(self):
        with QSignalBlocker(self.sampled):
            self.sampled.clear()
            self.sampled_items.clear()
            for char, strokes in self.samples.items():
                self._update_sample_item(char, strokes)

    def _update_sample_item(self, char, strokes):
        item = self.sampled_items.get(char)
        if item is None:
            item = self._add_character(self.sampled, char)
            self.sampled_items[char] = item
        item.setData(Qt.ItemDataRole.UserRole, (strokes, "sample"))
        item.setToolTip(f"{char} · 参考线段 {len(strokes)}")
        query = self.review_filter.text().strip()
        item.setHidden(bool(query) and char not in query)

    def _filter_samples(self, text):
        query = text.strip()
        for char, item in self.sampled_items.items():
            item.setHidden(bool(query) and char not in query)
        self._sync()

    def _next_recommendation(self):
        after = self._target_rows.get(self.char, -1) + 1
        ordered = self._targets[after:] + self._targets[:after]
        return next((char for char in ordered if char != self.char and char not in self.samples), None)

    def _sync(self):
        saved = self.samples.get(self.char)
        self.reuse_component.setEnabled(bool(self.samples))
        strokes = self.canvas.strokes
        new_sample = saved is None and bool(strokes)
        modified = saved is not None and self._current_strokes() != saved
        count = len(self.samples) + new_sample
        self.undo.setEnabled(bool(strokes))
        self.clear.setEnabled(bool(strokes))
        self.restore.setEnabled(modified)
        next_target = self._next_recommendation()
        self.next_char.setEnabled(next_target is not None)
        self.next_char.setText("保存字样，写下一个" if strokes else "换个参考字")
        self.next_char.setToolTip(
            f"切换到「{next_target}」（Ctrl+Enter）" if next_target else "可自行输入其他参考字。"
        )
        has_name = bool(self.name.text().strip())
        self.generate.setEnabled(bool(count and has_name))
        progress = "可以开始学习，也可继续补充参考" if count else "一个可用的参考字即可开始学习"
        if not has_name:
            progress = "请输入字库名称"
        draft = "（含当前字样）" if new_sample else ""
        self.status.setText(f"已采样 {count} 个字{draft} · {progress}")
        query = self.review_filter.text().strip()
        matches = f" · 匹配 {len(set(query) & self.samples.keys())}" if query else ""
        self.sampled_label.setText(f"已记录字样（{len(self.samples)}）{matches}")
        if saved is not None and not strokes:
            current = "字格已清空，写入后可更新此参考字。"
        elif strokes:
            state = "已有样本" if saved is not None and not modified else "当前字样"
            current = f"{state} · {len(strokes)} 段线条"
        else:
            current = "待采样"
        self.glyph_status.setText(current)

    def _remember_character(self):
        if self.canvas.strokes:
            strokes = self._current_strokes()
            if self.samples.get(self.char) == strokes:
                return
            self.samples[self.char] = strokes
            self._update_sample_item(self.char, strokes)
            self._mark_target(self.char)

    def _set_character(self, char: str):
        self.char = char
        self.character.setText(char)
        self.character.selectAll()
        self.character_error.clear()
        self.example.setText(char)
        self._select_current_items()
        self.canvas.set_strokes(self.samples.get(char, ()))

    def _select_current_items(self):
        for grid, items in ((self.recommended, self.recommended_items), (self.sampled, self.sampled_items)):
            item = items.get(self.char)
            with QSignalBlocker(grid):
                grid.setCurrentItem(item if item is not None and not item.isHidden() else None)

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
        else:
            self._sync()

    def _restore_character(self):
        self.canvas.set_strokes(self.samples[self.char])
        self.canvas.setFocus()

    def _reuse_component(self):
        ink = self._current_strokes()
        edited = bool(ink) and ink != self.samples.get(self.char)
        picker = ComponentPicker(self, self.samples, self.char, edited)
        if picker.exec() == QDialog.DialogCode.Accepted:
            self._switch_character(picker.target.text())
            self.character.setText(self.char)
            self.character_error.clear()
            self.canvas.set_strokes(picker.result.strokes)
            self.canvas.setFocus()
        picker.deleteLater()

    def _draft_directory(self):
        if self._drafts_path is not None:
            return Path(self._drafts_path)
        data = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
        return Path(data) / "TsukiWriter" / "handwriting-drafts"

    def _draft(self):
        return SamplingDraft(self.name.text(), self.samples, self.char, self._current_strokes(),
                             self._notice, self._advances, self.goal.currentData(), self._document_mode())

    def _sample_state(self):
        samples = self.samples.copy()
        if self.canvas.strokes:
            samples[self.char] = self._current_strokes()
        return self.name.text(), samples

    def _save_draft(self):
        try:
            directory = self._draft_directory()
            directory.mkdir(parents=True, exist_ok=True)
            suggestion = self._draft_file or directory / f"手写采样{DRAFT_SUFFIX}"
            filename, _ = QFileDialog.getSaveFileName(self, "保存手写采样草稿", str(suggestion), "手写采样草稿 (*.twdraft)")
            if not filename:
                return
            path = Path(filename)
            if path.suffix.casefold() != DRAFT_SUFFIX:
                path = path.with_name(path.name + DRAFT_SUFFIX)
                if path.exists() and QMessageBox.question(self, "替换草稿", f"替换「{path.name}」？") != QMessageBox.StandardButton.Yes:
                    return
            self._draft().save(path)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "无法保存采样草稿", str(error))
            return
        self._record_draft(path, "已保存草稿")

    def _open_draft(self):
        initial = self._draft_file or self._draft_directory()
        filename, _ = QFileDialog.getOpenFileName(self, "打开手写采样草稿", str(initial), "手写采样草稿 (*.twdraft)")
        if not filename:
            return
        path = Path(filename)
        try:
            draft = SamplingDraft.load(path)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "无法打开采样草稿", str(error))
            return
        if self._sample_state() != self._saved_state:
            answer = QMessageBox.question(self, "打开采样草稿", "放弃当前未保存的采样修改并打开草稿？",
                                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                          QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.samples = draft.samples
        self._notice = draft.notice
        self._advances = draft.advances
        with QSignalBlocker(self.name), QSignalBlocker(self.goal), QSignalBlocker(self.target_mode), QSignalBlocker(self.review_filter):
            if self._missing_targets:
                self.target_mode.removeItem(self.target_mode.findData("missing"))
                self._missing_targets = ()
            self.name.setText(draft.name)
            self.goal.setCurrentIndex(self.goal.findData(draft.goal))
            self.target_mode.setCurrentIndex(int(draft.document_mode and bool(self._document_counts)))
            self.review_filter.clear()
        self._refresh_targets()
        self._refresh_samples()
        self._set_character(draft.character)
        self.canvas.set_strokes(draft.strokes)
        self._record_draft(path, "已打开草稿")
        self.canvas.setFocus()

    def _record_draft(self, path, action):
        self._draft_file = path
        self._saved_state = self._sample_state()
        self.draft_status.setText(f"{action} · {path.name}")
        self.draft_status.setToolTip(str(path))
        self.draft_status.show()

    def accept(self):
        self._remember_character()
        try:
            # Sample-only v5 can carry one reference while retaining capture metadata.
            # The workbench sends this input to its learner and installs only the result.
            self.reference_font = make_font(self.name.text(), self.samples, personal=True, style_revision=5,
                                            original_chars="".join(self.samples),
                                            notice=self._notice, advances=self._advances)
        except ValueError as error:
            self._sync()
            QMessageBox.warning(self, "无法生成个人字库", str(error))
            return
        super().accept()

    @property
    def font(self):
        """Captured reference font, retained for existing dialog callers."""
        return self.reference_font


_SOURCE_LABELS = {
    "sample": "原始手写", "font": "导入字形", "learned": "学习生成",
    "styled": "模型生成",
    "generated": "笔迹重建", "assisted": "部分学习",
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
            paint_strokes(painter, frame, strokes or ())
        painter.setPen(QColor("#49463c"))
        caption = cell.adjusted(1, 37, -1, 0)
        painter.drawText(caption, Qt.AlignmentFlag.AlignCenter, char if source != "space" else "空格")
        painter.restore()


class _ComparedInk(QWidget):
    """Paint both complete trajectories in identical capture-cell coordinates."""

    def __init__(self, written, composed):
        super().__init__()
        self.setAccessibleName("本次亲写与字库输出对照")
        self.written = written
        self.composed = composed
        self.setMinimumSize(280, 140)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        half = self.width() / 2
        frame = _square_frame(QRectF(0, 0, half, self.height()))
        for ink in (self.written, self.composed):
            _paint_glyph_grid(painter, frame)
            paint_strokes(painter, frame, ink)
            frame.translate(half, 0)


def font_edition(font):
    if font.style_revision == 6:
        return "风格模型 v6"
    if font.personal:
        return f"旧版个人字库 v{font.style_revision}"
    return "导入字库"


class FontPreviewDialog(QDialog):
    def __init__(self, parent, font: StrokeFont, document_text: str):
        super().__init__(parent)
        self.font = font
        self.rewrite_char: str | ReviewedSample = ""
        self.model_preview = font.style_revision == 6
        self.reference_chars = set(font.sample_glyphs) if self.model_preview else set()
        self.setWindowTitle(f"{font_edition(font)} · {font.name} · {font.ref.key[:8]}")
        self.resize(740, 540)
        self.pages = QStackedWidget()
        self.inventory = QWidget()
        self.pages.addWidget(self.inventory)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.pages)
        layout = QVBoxLayout(self.inventory)
        frequency = Counter(char for char in document_text if not char.isspace())
        sources = {char: font.resolve(char)[1] for char in frequency}
        by_source = Counter(sources.values())
        self.missing_characters = tuple(char for char, _ in frequency.most_common() if sources[char] == "missing")
        self.coverage = QLabel()
        self.coverage.setWordWrap(True)
        detail = self._source_counts(by_source)
        self.coverage.setText(f"全文覆盖 {len(frequency) - len(self.missing_characters):,} / {len(frequency):,} 个不同用字 · {detail}"
                              if frequency else "当前文档没有可统计的正文或表格用字")
        layout.addWidget(self.coverage)
        missing_row = QHBoxLayout()
        self.missing_selector = QComboBox()
        self.missing_selector.setAccessibleName("全文缺字")
        for char in self.missing_characters:
            self.missing_selector.addItem(f"{char}  U+{ord(char):04X}  ·  {frequency[char]} 次", char)
        self.rewrite_missing = QPushButton("缺少内容骨架" if self.model_preview else "用选中缺字作 v6 参考")
        self.rewrite_missing.clicked.connect(lambda: self._rewrite(self.missing_selector.currentData()))
        self.missing_selector.currentIndexChanged.connect(self._update_missing_action)
        self._update_missing_action()
        for control in (self.missing_selector, self.rewrite_missing):
            control.setVisible(bool(self.missing_characters))
            missing_row.addWidget(control)
        missing_row.addStretch()
        layout.addLayout(missing_row)
        layout.addWidget(QLabel("按页面字格试排（预览前 64 个字符）"))
        self.text = QLineEdit()
        text = "".join(" " if char.isspace() else char for char in document_text[:64])
        if self.model_preview:
            # Include examples outside the persisted preview cache.
            trained = "".join(islice((c for c in sorted(self.reference_chars) if font.resolve(c)[1] == "styled"), 16))
            candidates = dict.fromkeys((*frequency, *font.glyphs, *practice_characters(SAMPLE_GOALS[-1])))
            unseen = "".join(islice((c for c in candidates if c not in self.reference_chars
                                     and font.resolve(c)[1] == "styled"), 16))
            if not unseen:
                other_hanzi = map(chr, range(0x4E00, 0xA000))
                unseen = "".join(islice((c for c in other_hanzi if c not in self.reference_chars
                                         and font.resolve(c)[1] == "styled"), 16))
            examples = QHBoxLayout()
            for title, chars in (("查看已写字的模型预览", trained), ("查看未写字的模型预览", unseen)):
                button = QPushButton(title)
                button.setEnabled(bool(chars))
                button.clicked.connect(lambda _checked=False, value=chars: self.text.setText(value))
                examples.addWidget(button)
            layout.addLayout(examples)
            text = text or trained[:8] + unseen[:8]
        self.text.setText(text or "".join(islice(font.glyphs, 16)))
        self.text.setPlaceholderText("输入要检查的字样")
        self.text.setAccessibleName("预览文字")
        layout.addWidget(self.text)
        self.compare = QCheckBox("对照内置标准字形")
        self.compare.setChecked(font.style_revision < 5)
        layout.addWidget(self.compare)
        columns = QHBoxLayout()
        self.standard_label = QLabel("标准字形")
        self.standard_preview = self._add_preview(columns, self.standard_label, "标准字形字格")
        inventory = "当前字库"
        if self.model_preview:
            inventory = f"按需生成 · 训练参考 {len(self.reference_chars):,} 字 · 预存预览 {len(font.glyphs):,} 字"
        elif font.style_revision == 5:
            inventory += f" · 原始字样 {len(font.original_chars):,} · 部件组字 {len(font.donor_chars):,}"
        self.preview = self._add_preview(columns, QLabel(inventory), "预览字格")
        layout.addLayout(columns, 1)
        self.compare.toggled.connect(self._toggle_comparison)
        self.selection = QLabel()
        self.selection.setTextFormat(Qt.TextFormat.PlainText)
        self.selection.setWordWrap(True)
        layout.addWidget(self.selection)
        self.donors = _character_grid("组字所用原始笔画", QSize(54, 62))
        self.donors.setItemDelegate(_PreviewGlyphDelegate(self.donors))
        self.donors.setFixedHeight(70)
        layout.addWidget(self.donors)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(self.reject)
        self.rewrite = buttons.addButton("补充训练参考，重新学习" if self.model_preview else "用选中字作 v6 参考",
                                         QDialogButtonBox.ButtonRole.ActionRole)
        self.rewrite.clicked.connect(self._rewrite_current)
        self.review = buttons.addButton("盲写对照模型" if self.model_preview else "亲写对照（旧版 v5）",
                                        QDialogButtonBox.ButtonRole.ActionRole)
        if self.model_preview:
            self.review_targets = list(dict.fromkeys(trained + unseen))
        else:
            self.review_targets = sorted(font.donor_chars) if font.style_revision == 5 else []
        self.review.setEnabled(bool(self.review_targets))
        self.review.setToolTip("盲写后查看同字的模型输出，可将本次书写用作训练参考。" if self.model_preview
                               else "盲写后可与旧版组字对照，采用的字样将作为训练参考，另存 v6。")
        self.review.clicked.connect(self._start_review)
        layout.addWidget(buttons)
        self.preview.currentItemChanged.connect(self._show_source)
        self.preview.currentRowChanged.connect(self.standard_preview.setCurrentRow)
        self.standard_preview.currentRowChanged.connect(self.preview.setCurrentRow)
        self.preview.verticalScrollBar().valueChanged.connect(self.standard_preview.verticalScrollBar().setValue)
        self.standard_preview.verticalScrollBar().valueChanged.connect(self.preview.verticalScrollBar().setValue)
        self.text.textChanged.connect(self._refresh)
        self._toggle_comparison(self.compare.isChecked())

    def _source_label(self, source):
        if self.font.style_revision == 5 and source in {"sample", "generated"}:
            return "原始字样" if source == "sample" else "部件组字"
        return _SOURCE_LABELS[source]

    def _source_counts(self, counts):
        return " · ".join(f"{self._source_label(source)} {counts[source]:,}" for source in _SOURCE_LABELS
                          if source != "space" and counts[source])

    @staticmethod
    def _add_preview(columns, label, name):
        panel = QVBoxLayout()
        panel.addWidget(label)
        grid = _character_grid(name, QSize(54, 62))
        grid.setItemDelegate(_PreviewGlyphDelegate(grid))
        grid.setMinimumSize(120, 126)
        grid.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        panel.addWidget(grid, 1)
        columns.addLayout(panel, 1)
        return grid

    def _toggle_comparison(self, enabled):
        self.standard_label.setVisible(enabled)
        self.standard_preview.setVisible(enabled)
        self._refresh()

    def _show_source(self, item, _previous=None):
        self.donors.clear()
        self.donors.hide()
        self.selection.setVisible(item is not None)
        self.rewrite.setEnabled(item is not None and is_glyph_character(item.text()))
        if item is not None:
            _, source = item.data(Qt.ItemDataRole.UserRole)
            char = item.text() if source != "space" else "空格"
            codepoint = f" U+{ord(char):04X}" if source == "missing" else ""
            detail = f"所选字符「{char}」{codepoint} · {self._source_label(source)}"
            if self.model_preview and source == "styled":
                detail += " · 已写训练参考" if char in self.reference_chars else " · 未写训练参考"
            if self.model_preview and source == "missing":
                detail += " · 缺少内容骨架，排版留空"
                self.rewrite.setEnabled(False)
            if self.font.style_revision == 5 and source == "generated":
                donors = self.font.donor_chars[char]
                detail += " · 原始字样：" + "、".join(donors)
                for donor in donors:
                    sample = QListWidgetItem(donor, self.donors)
                    sample.setData(Qt.ItemDataRole.UserRole, (self.font.glyphs[donor], "sample"))
                self.donors.show()
            self.selection.setText(detail)

    def _start_review(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        header = QHBoxLayout()
        header.addWidget(QLabel("亲写对照"))
        self.review_selector = QComboBox()
        self.review_selector.setAccessibleName("选择盲写对照字")
        targets = self.review_targets
        if self.model_preview:
            targets = dict.fromkeys([*(c for c in self.text.text()[:64] if self.font.resolve(c)[1] == "styled"), *targets])
        self.review_selector.addItems(list(targets))
        item = self.preview.currentItem()
        if item is not None:
            self.review_selector.setCurrentText(item.text())
        header.addWidget(self.review_selector)
        header.addWidget(QLabel("请在字格内按平时的笔迹写完整。"), 1)
        layout.addLayout(header)
        self.review_canvas = GlyphCanvas()
        layout.addWidget(self.review_canvas, 1)
        actions = QHBoxLayout()
        undo = QPushButton("撤销一笔")
        undo.clicked.connect(self.review_canvas.undo)
        actions.addWidget(undo)
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.finish_review = QPushButton("写好了，查看对照")
        self.finish_review.clicked.connect(self._finish_review)
        actions.addWidget(self.finish_review)
        layout.addLayout(actions)

        def update_actions():
            has_ink = bool(self.review_canvas.strokes)
            self.review_selector.setEnabled(not has_ink)
            undo.setEnabled(has_ink)
            self.finish_review.setEnabled(has_ink)

        self.review_canvas.changed.connect(update_actions)
        update_actions()
        self._show_review_page(page)
        self.review_canvas.setFocus()

    def _finish_review(self):
        if self.review_canvas.active is not None or not self.review_canvas.strokes:
            return
        char = self.review_selector.currentText()
        written = tuple(tuple(stroke) for stroke in self.review_canvas.strokes)
        sample = ReviewedSample(char, written)
        composed, origin = self.font.resolve(char)
        page = QWidget()
        layout = QVBoxLayout(page)
        captions = QHBoxLayout()
        captions.setSpacing(0)
        origin = self._source_label(origin)
        donors = self.font.donor_chars.get(char)
        unit = "条生成路径" if self.model_preview else "笔"
        for title in (f"「{char}」本次亲写 · {len(written)} 笔",
                      f"「{char}」{origin} · {len(composed)} {unit}"):
            label = QLabel(title)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            captions.addWidget(label, 1)
        layout.addLayout(captions)
        if self.model_preview:
            layout.addWidget(QLabel("两侧均按原参考字格显示，保留书写时的相对大小和位置。"))
        self.comparison = _ComparedInk(written, composed)
        layout.addWidget(self.comparison, 1)
        if donors:
            source = QLabel("重组所用原始字样：" + "、".join(donors))
            source.setWordWrap(True)
            layout.addWidget(source)
        actions = QHBoxLayout()
        actions.addStretch()
        self.keep_font = QPushButton("保留现有字库")
        self.keep_font.clicked.connect(self.reject)
        actions.addWidget(self.keep_font)
        self.use_written = QPushButton("补充训练参考，重新学习" if self.model_preview else "作为训练参考，另存 v6")
        self.use_written.clicked.connect(lambda: self._use_written(sample))
        actions.addWidget(self.use_written)
        layout.addLayout(actions)
        self._show_review_page(page)
        self.keep_font.setFocus()

    def _use_written(self, sample):
        self.rewrite_char = sample
        self.accept()

    def _show_review_page(self, page):
        previous = self.pages.currentWidget()
        if page is not self.inventory:
            self.pages.addWidget(page)
        self.pages.setCurrentWidget(page)
        if previous is not self.inventory:
            self.pages.removeWidget(previous)
            previous.deleteLater()

    def reject(self):
        if self.pages.currentWidget() is self.inventory:
            super().reject()
        else:
            self._show_review_page(self.inventory)
            self.review.setFocus()

    def _rewrite_current(self):
        item = self.preview.currentItem()
        if item is not None:
            self._rewrite(item.text())

    def _update_missing_action(self):
        writable = not self.model_preview and is_glyph_character(self.missing_selector.currentData())
        self.rewrite_missing.setEnabled(writable)
        self.rewrite_missing.setToolTip("模型缺少此字符的内容骨架，补充风格参考无法提供骨架。" if self.model_preview
                                        else "" if writable else "此字符不能作为采样字，可在文稿中检查其编码。")

    def _rewrite(self, char):
        if is_glyph_character(char):
            self.rewrite_char = char
            self.accept()

    def _refresh(self):
        row = self.preview.currentRow()
        counts = Counter()
        with QSignalBlocker(self.preview), QSignalBlocker(self.standard_preview):
            self.preview.clear()
            self.standard_preview.clear()
            for char in self.text.text()[:64]:
                strokes, source = ((), "space") if char.isspace() else self.font.resolve(char)
                if self.font.style_revision >= 4 and source in {"sample", "generated", "assisted", "styled"}:
                    rendered = self.font.layout_glyph(char)
                    strokes = rendered.strokes if isinstance(rendered, FontGlyph) else rendered
                item = QListWidgetItem(char, self.preview)
                item.setData(Qt.ItemDataRole.UserRole, (strokes, source))
                item.setToolTip(self._source_label(source))
                counts[source] += 1
                if not self.compare.isChecked():
                    continue
                standard = () if source == "space" else glyph(char)
                reference = QListWidgetItem(char, self.standard_preview)
                origin = "space" if source == "space" else "missing" if standard is None else "fallback"
                reference.setData(Qt.ItemDataRole.UserRole, (standard, origin))
            if self.preview.count():
                row = max(0, min(row, self.preview.count() - 1))
                self.preview.setCurrentRow(row)
                self.standard_preview.setCurrentRow(row)
        self._show_source(self.preview.currentItem())
        self.summary.setText(f"试排 {self.preview.count()} 个字符 · {self._source_counts(counts)}".rstrip(" ·"))
