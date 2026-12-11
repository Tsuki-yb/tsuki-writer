"""Edit a millimeter canvas and export it as a single document vector block."""

from dataclasses import dataclass, replace
from functools import cached_property
from math import ceil, dist, floor, inf, nextafter

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import (
    QColor, QKeySequence, QPainter, QPainterPath, QPainterPathStroker,
    QShortcut, QTransform, QUndoCommand, QUndoStack,
)
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QFrame, QHBoxLayout, QLabel, QListWidget, QPushButton,
    QToolButton, QVBoxLayout, QWidget,
)

from .model import Point, Stroke, VectorShape
from .vectors import shape_paths
from .widgets import pen


__all__ = ["VectorEditorDialog"]

_MIN_MM = 0.001
# Cover the span between the SVG importer's extreme transformed coordinates.
_MAX_MM = 2_000_000_000.0
_TOOLS = {
    "select": ("选择", "点击笔画或在右侧列表选择对象。拖动可移动对象。"),
    "line": ("线段", "在画布上从起点拖到终点。"),
    "rectangle": ("矩形", "在画布上拖出矩形的对角线。"),
    "ellipse": ("椭圆", "在画布上拖出椭圆的外接矩形。"),
    "triangle": ("三角形", "在画布上拖出三角形的外接矩形。"),
    "freehand": ("手绘", "按住鼠标画一笔，松开后完成这一笔。"),
}


@dataclass(frozen=True)
class _Object:
    label: str
    stroke: Stroke

    @cached_property
    def bounds(self) -> tuple[float, float, float, float]:
        xs, ys = zip(*self.stroke)
        return min(xs), min(ys), max(xs), max(ys)

    @cached_property
    def path(self) -> QPainterPath:
        path = QPainterPath(QPointF(*self.stroke[0]))
        for point in self.stroke[1:]:
            path.lineTo(*point)
        return path

    def with_bounds(self, bounds: tuple[float, float, float, float]) -> "_Object":
        left, top, right, bottom = self.bounds
        x0, y0, x1, y1 = bounds

        def map_axis(value, start, end, new_start, new_end):
            if (start, end) == (new_start, new_end):
                return value
            if value == start:
                return new_start
            if value == end:
                return new_end
            fraction = (value - start) / (end - start)
            return min(new_end, new_start + fraction * (new_end - new_start))

        return replace(self, stroke=tuple(
            (map_axis(x, left, right, x0, x1), map_axis(y, top, bottom, y0, y1))
            for x, y in self.stroke
        ))


@dataclass(frozen=True)
class _Drawing:
    width: float
    height: float
    objects: tuple[_Object, ...] = ()

    @classmethod
    def start(cls, initial: VectorShape | None, width: float, height: float) -> "_Drawing":
        if initial is not None:
            width, height = initial.width_mm, initial.height_mm
        minimum = 0.0 if initial is not None else _MIN_MM
        if not all(minimum <= extent <= _MAX_MM for extent in (width, height)):
            raise ValueError(f"Canvas dimensions must be finite and between {minimum:g} and {_MAX_MM:g} mm")
        objects = []
        if initial is not None:
            for stroke in initial.strokes:
                if not stroke or any(not (0 <= x <= width and 0 <= y <= height) for x, y in stroke):
                    raise ValueError("Initial strokes must contain finite points within the input canvas")
                objects.append(_Object("导入笔画", stroke))
        # A horizontal or vertical import may have a zero canvas extent.
        return cls(max(width, _MIN_MM), max(height, _MIN_MM), tuple(objects))


class _Edit(QUndoCommand):
    def __init__(self, canvas, label, drawing, selected):
        super().__init__(label)
        self._canvas = canvas
        self._before = canvas.drawing, canvas.selected
        self._after = drawing, selected

    def undo(self):
        self._canvas.restore(*self._before)

    def redo(self):
        self._canvas.restore(*self._after)


class _MillimeterSpinBox(QDoubleSpinBox):
    def keyPressEvent(self, event):
        super().keyPressEvent(event)
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            event.accept()


class _VectorCanvas(QWidget):
    changed = Signal()

    def __init__(self, drawing: _Drawing):
        super().__init__()
        self.setObjectName("VectorCanvas")
        self.setAccessibleName("矢量画布")
        self.setMinimumSize(390, 300)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.drawing = drawing
        self.selected = 0 if drawing.objects else -1
        self.history = QUndoStack(self)
        self.history.setUndoLimit(100)
        self.tool = "select"
        self.snap = False
        self._anchor: Point | None = None
        self._preview: _Object | None = None
        self._points: list[Point] = []

    def restore(self, drawing, selected):
        self.cancel_gesture()
        self.drawing = drawing
        self.selected = selected
        self.changed.emit()

    def edit(self, label, drawing, selected):
        if drawing != self.drawing:
            self.history.push(_Edit(self, label, drawing, selected))

    def select(self, index):
        if index != self.selected:
            self.cancel_gesture()
            self.selected = index
            self.changed.emit()

    def set_tool(self, tool):
        self.cancel_gesture()
        self.tool = tool
        self.setCursor(Qt.CursorShape.ArrowCursor if tool == "select" else Qt.CursorShape.CrossCursor)

    def cancel_gesture(self):
        self._anchor = None
        self._preview = None
        self._points.clear()
        self.update()

    def _view(self) -> tuple[QRectF, float]:
        area = QRectF(self.rect()).adjusted(26, 26, -26, -26)
        width, height = self.drawing.width, self.drawing.height
        scale = min(area.width() / width, area.height() / height)
        frame = QRectF(0, 0, width * scale, height * scale)
        frame.moveCenter(area.center())
        return frame, scale

    def _transform(self) -> QTransform:
        frame, scale = self._view()
        return QTransform(scale, 0, 0, scale, frame.left(), frame.top())

    def _to_mm(self, position: QPointF) -> Point:
        frame, scale = self._view()
        return (position.x() - frame.left()) / scale, (position.y() - frame.top()) / scale

    def _canvas_point(self, raw: Point) -> Point:
        def fit(value, extent):
            if self.snap and 0 < value < extent:
                value = floor(value + 0.5)
            return max(0.0, min(extent, value))

        return fit(raw[0], self.drawing.width), fit(raw[1], self.drawing.height)

    def _hit(self, position: QPointF) -> int:
        transform = self._transform()
        outline = QPainterPathStroker()
        outline.setWidth(14)
        outline.setCapStyle(Qt.PenCapStyle.RoundCap)
        outline.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        interior = -1
        for index in reversed(range(len(self.drawing.objects))):
            obj = self.drawing.objects[index]
            x0, y0, x1, y1 = obj.bounds
            area = transform.mapRect(QRectF(x0, y0, x1 - x0, y1 - y0))
            if not area.adjusted(-7, -7, 7, 7).contains(position):
                continue
            path = transform.map(obj.path)
            if path.isEmpty() or outline.createStroke(path).contains(position):
                return index
            if interior == -1 and obj.stroke[0] == obj.stroke[-1] and path.contains(position):
                interior = index
        return interior

    def _moved(self, raw: Point) -> _Object | None:
        obj = self.drawing.objects[self.selected]
        left, top, right, bottom = obj.bounds

        def origin(start, end, delta, limit):
            if delta == 0:
                return start
            target = start + delta
            if self.snap:
                target = floor(target + 0.5)
            return max(0.0, min(max(start, limit - (end - start)), target))

        x = origin(left, right, raw[0] - self._anchor[0], self.drawing.width)
        y = origin(top, bottom, raw[1] - self._anchor[1], self.drawing.height)
        if (x, y) == (left, top):
            return None
        x1 = right if x == left else min(self.drawing.width, x + (right - left))
        y1 = bottom if y == top else min(self.drawing.height, y + (bottom - top))
        return obj.with_bounds((x, y, x1, y1))

    def _dragged(self, raw: Point, *, final: bool = False) -> _Object | None:
        if self.tool == "select":
            return self._moved(raw)
        start, end = self._anchor, self._canvas_point(raw)
        label = _TOOLS[self.tool][0]
        if self.tool == "freehand":
            if end != self._points[-1] and (final or dist(end, self._points[-1]) * self._view()[1] >= 1.5):
                self._points.append(end)
            return _Object(label, tuple(self._points)) if len(self._points) > 1 else None
        if self.tool == "line":
            return _Object(label, (start, end)) if start != end else None
        left, right = sorted((start[0], end[0]))
        top, bottom = sorted((start[1], end[1]))
        if left == right or top == bottom:
            return None
        shape = shape_paths(self.tool, right - left, bottom - top)
        return _Object(label, tuple((min(right, left + x), min(bottom, top + y)) for x, y in shape.strokes[0]))

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.cancel_gesture()
        raw = self._to_mm(event.position())
        if self.tool == "select":
            self.select(self._hit(event.position()))
            if self.selected >= 0:
                self._anchor = raw
        elif self._view()[0].contains(event.position()):
            self._anchor = self._canvas_point(raw)
            self._points.append(self._anchor)

    def mouseMoveEvent(self, event):
        if self._anchor is not None:
            self._preview = self._dragged(self._to_mm(event.position()))
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._anchor is None:
            return super().mouseReleaseEvent(event)
        obj = self._dragged(self._to_mm(event.position()), final=True)
        self.cancel_gesture()
        if obj is None:
            return
        objects = self.drawing.objects
        if self.tool == "select":
            index = self.selected
            self.edit("移动对象", replace(self.drawing, objects=objects[:index] + (obj,) + objects[index + 1:]), index)
        else:
            self.edit("绘制对象", replace(self.drawing, objects=objects + (obj,)), len(objects))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._anchor is not None:
            self.cancel_gesture()
            return
        super().keyPressEvent(event)

    def _paint_grid(self, painter: QPainter, frame: QRectF, scale: float):
        step = 1
        while step * scale < 7:
            step *= 5
        painter.setPen(pen("#e5eee8", 1))
        for index in range(1, ceil(self.drawing.width / step)):
            x = frame.left() + index * step * scale
            painter.drawLine(QPointF(x, frame.top()), QPointF(x, frame.bottom()))
        for index in range(1, ceil(self.drawing.height / step)):
            y = frame.top() + index * step * scale
            painter.drawLine(QPointF(frame.left(), y), QPointF(frame.right(), y))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e4ebe6"))
        painter.drawRoundedRect(QRectF(self.rect()), 10, 10)
        frame, scale = self._view()
        painter.fillRect(frame.translated(3, 4), QColor("#d0ddd5"))
        painter.setPen(pen("#b4cbbd", 1))
        painter.setBrush(QColor("#ffffff"))
        painter.drawRect(frame)
        if self.snap:
            self._paint_grid(painter, frame, scale)

        transform = self._transform()
        painter.setBrush(Qt.BrushStyle.NoBrush)

        def draw(obj, color, width):
            painter.setPen(pen(color, width))
            if obj.path.isEmpty():
                painter.drawPoint(transform.map(QPointF(*obj.stroke[0])))
            else:
                painter.drawPath(transform.map(obj.path))

        selected = None
        for index, obj in enumerate(self.drawing.objects):
            if index == self.selected:
                selected = (self._preview or obj) if self.tool == "select" else obj
            else:
                draw(obj, "#193d34", 1.8)
        if selected is not None:
            draw(selected, "#a9ddc5", 5)
            draw(selected, "#117253", 2.3)
            left, top, right, bottom = selected.bounds
            bounds = transform.mapRect(QRectF(left, top, right - left, bottom - top))
            painter.setPen(pen("#438c70", 1, dashed=True))
            painter.drawRect(bounds.adjusted(-4, -4, 4, 4))
        if self._preview is not None and self.tool != "select":
            draw(self._preview, "#177458", 2.1)


class VectorEditorDialog(QDialog):
    """Edit one vector block. An initial drawing supplies its own canvas dimensions.

    Each imported stroke is independently selectable. Canvas dimensions are
    0.001–2,000,000,000 mm and a smaller imported extent is padded to 0.001 mm.
    Numeric controls use 0.001 mm precision. Export preserves unedited points.
    """

    def __init__(self, parent=None, *, initial: VectorShape | None = None,
                 width_mm: float = 70.0, height_mm: float = 45.0):
        super().__init__(parent)
        self.setObjectName("VectorEditor")
        self.setWindowTitle("矢量图编辑器")
        self.resize(950, 645)
        self.setStyleSheet(_STYLE)
        self.canvas = _VectorCanvas(_Drawing.start(initial, width_mm, height_mm))
        self._listed_objects: tuple[_Object, ...] = ()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        toolbar = QHBoxLayout()
        tools = QButtonGroup(self)
        for tool, (title, hint) in _TOOLS.items():
            button = QToolButton()
            button.setObjectName(f"VectorTool_{tool}")
            button.setText(title)
            button.setToolTip(hint)
            button.setCheckable(True)
            button.setChecked(tool == "select")
            button.clicked.connect(lambda _checked=False, name=tool: self._switch_tool(name))
            tools.addButton(button)
            toolbar.addWidget(button)
        toolbar.addStretch()
        for name, label, action, changed, shortcuts in (
            ("Undo", "撤销", self.canvas.history.undo, self.canvas.history.canUndoChanged, QKeySequence.StandardKey.Undo),
            ("Redo", "重做", self.canvas.history.redo, self.canvas.history.canRedoChanged, QKeySequence.StandardKey.Redo),
        ):
            button = self._button(label, f"Vector{name}", action)
            button.setEnabled(False)
            changed.connect(button.setEnabled)
            shortcut = QShortcut(shortcuts, self)
            shortcut.activated.connect(action)
            button.setToolTip(f"{label}（{shortcut.key().toString(QKeySequence.SequenceFormat.NativeText)}）")
            toolbar.addWidget(button)
        layout.addLayout(toolbar)

        content = QHBoxLayout()
        content.setSpacing(12)
        content.addWidget(self.canvas, 1)
        content.addWidget(self._inspector())
        layout.addLayout(content, 1)

        self._hint = QLabel()
        self._hint.setObjectName("VectorHint")
        layout.addWidget(self._hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self._insert = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._insert.setObjectName("VectorInsert")
        self._insert.setText("插入图形")
        self._insert.setAutoDefault(False)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setAutoDefault(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.canvas.changed.connect(self._refresh)
        self._refresh()
        self.canvas.setFocus()

    def _button(self, text, name, action):
        button = QPushButton(text)
        button.setObjectName(name)
        button.setAutoDefault(False)
        button.clicked.connect(action)
        return button

    def _spin(self, name, minimum, action) -> QDoubleSpinBox:
        spin = _MillimeterSpinBox()
        spin.setObjectName(name)
        spin.setDecimals(3)
        spin.setRange(minimum, _MAX_MM)
        spin.setSingleStep(1.0)
        spin.setSuffix(" mm")
        spin.setKeyboardTracking(False)
        spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        spin.valueChanged.connect(action)
        return spin

    def _inspector(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("VectorInspector")
        panel.setFixedWidth(226)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        def heading(title):
            label = QLabel(title)
            label.setProperty("section", True)
            layout.addWidget(label)

        heading("画布尺寸")
        form = QFormLayout()
        self._canvas_fields = []
        for axis, label in (("Width", "宽度"), ("Height", "高度")):
            spin = self._spin(f"VectorCanvas{axis}", _MIN_MM,
                              lambda value, dimension=axis: self._resize_canvas(dimension, value))
            self._canvas_fields.append(spin)
            form.addRow(label, spin)
        layout.addLayout(form)
        snap = QCheckBox("吸附到 1 mm 网格")
        snap.setObjectName("VectorSnap")
        snap.toggled.connect(self._toggle_snap)
        layout.addWidget(snap)
        layout.addSpacing(5)

        heading("所选对象")
        form = QFormLayout()
        self._bounds_fields = []
        for index, (field, label) in enumerate((("X", "左侧 X"), ("Y", "顶部 Y"),
                                                ("Width", "宽度"), ("Height", "高度"))):
            spin = self._spin(f"VectorSelection{field}", 0.0,
                              lambda value, coordinate=index: self._edit_bounds(coordinate, value))
            self._bounds_fields.append(spin)
            form.addRow(label, spin)
        layout.addLayout(form)
        layout.addSpacing(5)

        heading("对象（按绘制顺序）")
        self._objects = QListWidget()
        self._objects.setObjectName("VectorObjects")
        self._objects.setAccessibleName("对象列表")
        self._objects.setUniformItemSizes(True)
        self._objects.setMinimumHeight(78)
        self._objects.currentRowChanged.connect(self.canvas.select)
        layout.addWidget(self._objects, 1)
        self._delete = self._button("删除所选对象", "VectorDelete", self._delete_selected)
        self._delete.setToolTip("删除所选对象（Delete）")
        for widget in (self.canvas, self._objects):
            shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), widget)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self._delete_selected)
        layout.addWidget(self._delete)
        return panel

    def _refresh(self):
        drawing = self.canvas.drawing
        selected = self.canvas.selected
        with QSignalBlocker(self._objects):
            if drawing.objects is not self._listed_objects:
                old_labels = tuple(obj.label for obj in self._listed_objects)
                labels = tuple(obj.label for obj in drawing.objects)
                if old_labels != labels:
                    self._objects.clear()
                    self._objects.addItems([f"{index + 1}  {label}" for index, label in enumerate(labels)])
                self._listed_objects = drawing.objects
            self._objects.setCurrentRow(selected)
        for spin, value in zip(self._canvas_fields, (drawing.width, drawing.height)):
            with QSignalBlocker(spin):
                spin.setValue(value)
        values = (0.0, 0.0, 0.0, 0.0)
        if selected >= 0:
            left, top, right, bottom = drawing.objects[selected].bounds
            values = left, top, right - left, bottom - top
        for index, (spin, value) in enumerate(zip(self._bounds_fields, values)):
            with QSignalBlocker(spin):
                spin.setValue(value)
                spin.setEnabled(selected >= 0 and (index < 2 or value > 0))
        self._delete.setEnabled(selected >= 0)
        self._insert.setEnabled(bool(drawing.objects))
        self._hint.setText(_TOOLS[self.canvas.tool][1] + "  拖动在画布边缘停止。")

    def _switch_tool(self, tool):
        self.canvas.set_tool(tool)
        self.canvas.setFocus()
        self._refresh()

    def _toggle_snap(self, enabled):
        self.canvas.cancel_gesture()
        self.canvas.snap = enabled

    def _resize_canvas(self, dimension, value):
        drawing = self.canvas.drawing
        target = replace(drawing, **{dimension.lower(): value})
        if any(obj.bounds[2] > target.width or obj.bounds[3] > target.height for obj in drawing.objects):
            self._refresh()
            self._hint.setText("画布尺寸无法缩小到该数值。请先移动或缩小超出边界的对象。")
            return
        self.canvas.edit("调整画布尺寸", target, self.canvas.selected)

    def _edit_bounds(self, coordinate, value):
        drawing, index = self.canvas.drawing, self.canvas.selected
        if index < 0:
            return
        obj = drawing.objects[index]
        left, top, right, bottom = obj.bounds
        bounds = [left, top, right - left, bottom - top]
        bounds[coordinate] = value
        x, y, width, height = bounds
        # Preserve the exact far edge on axes whose size and position did not change.
        x1 = x + width if coordinate in (0, 2) else right
        y1 = y + height if coordinate in (1, 3) else bottom
        # Allow one rounding step at the boundary when adding position and size.
        if (x1 > nextafter(drawing.width, inf) or y1 > nextafter(drawing.height, inf)
                or (coordinate >= 2 and value == 0)):
            self._refresh()
            self._hint.setText("请输入画布范围内的位置和尺寸。具有宽度或高度的边不能缩为 0。")
            return
        updated = obj.with_bounds((min(x, drawing.width), min(y, drawing.height),
                                   min(x1, drawing.width), min(y1, drawing.height)))
        objects = drawing.objects[:index] + (updated,) + drawing.objects[index + 1:]
        self.canvas.edit("调整对象位置或尺寸", replace(drawing, objects=objects), index)

    def _delete_selected(self):
        drawing, index = self.canvas.drawing, self.canvas.selected
        if index >= 0:
            objects = drawing.objects[:index] + drawing.objects[index + 1:]
            self.canvas.edit("删除对象", replace(drawing, objects=objects), min(index, len(objects) - 1))

    def accept(self):
        if self.canvas.drawing.objects:
            super().accept()

    def drawing(self) -> VectorShape:
        """Return the canvas dimensions and one immutable path per object, in draw order."""
        drawing = self.canvas.drawing
        return VectorShape(drawing.width, drawing.height, tuple(obj.stroke for obj in drawing.objects))


_STYLE = """
QDialog#VectorEditor { background: #eaf0ec; }
#VectorEditor QWidget { color: #19372f; }
#VectorInspector { background: #fbfdfa; border: 1px solid #d5e0d9; border-radius: 10px; }
#VectorInspector QLabel[section="true"] { color: #21483d; font-weight: 700; }
#VectorHint { color: #536a61; padding: 3px 1px; }
#VectorEditor QToolButton, #VectorEditor QPushButton {
    background: white; border: 1px solid #cfdbd2; border-radius: 6px; padding: 6px 10px;
}
#VectorEditor QToolButton:hover, #VectorEditor QPushButton:hover { background: #edf7f0; border-color: #98baa8; }
#VectorEditor QToolButton:checked { background: #d8eee2; border-color: #72ab91; color: #115840; font-weight: 700; }
#VectorEditor QToolButton:focus, #VectorEditor QPushButton:focus,
#VectorEditor QDoubleSpinBox:focus, #VectorObjects:focus { border-color: #26866a; }
#VectorEditor QPushButton#VectorInsert { color: white; background: #177458; border-color: #177458; font-weight: 700; }
#VectorEditor QPushButton#VectorInsert:hover { background: #126047; }
#VectorEditor QPushButton#VectorInsert:focus { border-color: #0b4331; }
#VectorEditor QPushButton#VectorDelete { color: #9e2937; }
#VectorEditor QPushButton#VectorInsert:disabled, #VectorEditor QPushButton#VectorDelete:disabled,
#VectorEditor QPushButton:disabled, #VectorEditor QDoubleSpinBox:disabled {
    color: #75867c; background: #eef3ef; border-color: #dce5df;
}
#VectorEditor QDoubleSpinBox, #VectorObjects {
    background: white; border: 1px solid #ccdbd1; border-radius: 5px; padding: 3px 6px;
    selection-background-color: #d8eee2; selection-color: #115840;
}
#VectorObjects::item { padding: 5px 4px; }
"""
