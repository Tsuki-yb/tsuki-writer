from itertools import pairwise
from pathlib import Path
from xml.etree import ElementTree as ET

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame, QGraphicsPathItem, QGraphicsScene,
    QGraphicsView, QLabel, QListWidget, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from . import model
from .layout import LayoutSettings
from .model import Page, Point, VectorShape, rotate_page
from .preview import CurrentStroke, PreviewCache, PreviewPath


def pen(color: str, width: float, *, dashed: bool = False) -> QPen:
    result = QPen(QColor(color), width)
    result.setCapStyle(Qt.PenCapStyle.RoundCap)
    result.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    if dashed:
        result.setStyle(Qt.PenStyle.DashLine)
    return result


def action_icon(kind: str, color: str = "#4e4a41", *, disabled: str = "#a6a097") -> QIcon:
    icon = QIcon()
    for mode, tint in ((QIcon.Mode.Normal, color), (QIcon.Mode.Disabled, disabled)):
        pixmap = QPixmap(32, 32)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(pen(tint, 1.5))
        if kind == "play":
            glyph = QPainterPath(QPointF(5, 3))
            glyph.lineTo(12, 8)
            glyph.lineTo(5, 13)
            glyph.closeSubpath()
            painter.fillPath(glyph, QColor(tint))
        elif kind == "stop":
            painter.fillRect(QRectF(4, 4, 8, 8), QColor(tint))
        elif kind in {"back", "next"}:
            outer, inner = (10, 6) if kind == "back" else (6, 10)
            painter.drawLine(QPointF(outer, 4), QPointF(inner, 8))
            painter.drawLine(QPointF(inner, 8), QPointF(outer, 12))
        else:
            painter.drawLine(QPointF(3.5, 8), QPointF(12.5, 8))
            if kind == "plus":
                painter.drawLine(QPointF(8, 3.5), QPointF(8, 12.5))
        painter.end()
        icon.addPixmap(pixmap, mode)
    return icon


class WorkbenchHeader(QFrame):
    def __init__(self, artwork: Path):
        super().__init__()
        self.artwork = QPixmap(str(artwork))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        bounds = QRectF(self.rect())
        ink = QColor("#151926")
        base = QLinearGradient(bounds.topLeft(), bounds.topRight())
        base.setColorAt(0, QColor("#1b1c19"))
        base.setColorAt(.46, ink)
        base.setColorAt(.74, ink)
        base.setColorAt(1, QColor("#1b1c19"))
        painter.fillRect(bounds, base)
        if not self.artwork.isNull():
            source = QRectF(self.artwork.rect())
            source.setHeight(source.height() * .78)
            artwork_width = source.width() * bounds.height() / source.height() * 1.24
            artwork = QRectF(bounds.width() * .72 - artwork_width, 0, artwork_width, bounds.height())
            painter.drawPixmap(artwork, self.artwork, source)
            inset = QPointF(3, 0)
            fade = QLinearGradient(artwork.topLeft() + inset, artwork.topRight() - inset)
            fade.setColorAt(0, ink)
            fade.setColorAt(.38, QColor(21, 25, 38, 28))
            fade.setColorAt(.69, QColor(21, 25, 38, 0))
            fade.setColorAt(.85, QColor(21, 25, 38, 53))
            fade.setColorAt(.96, QColor(21, 25, 38, 231))
            fade.setColorAt(1, ink)
            painter.fillRect(artwork.adjusted(-3, 0, 3, 0), fade)
        else:
            painter.setPen(pen("#393a31", 1))
            center = QPointF(bounds.width() * .55, bounds.height() * 1.22)
            for radius in (62, 85, 108, 131):
                painter.drawEllipse(center, radius, radius)
        painter.fillRect(QRectF(0, bounds.height() - 1, bounds.width(), 1), QColor("#47443a"))


class DeviceBadge(QLabel):
    def __init__(self):
        super().__init__()
        self.setObjectName("StatusBadge")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setText("离线预览")

    def setText(self, text: str):
        super().setText(text)
        if text in {"正在书写", "本页已完成", "控制器 · Idle", "已停止 · 设备空闲"}:
            tone = "ready"
        elif any(part in text for part in ("停止", "中止", "未就绪", "失败", "报警", "Alarm", "Door")):
            tone = "attention"
        elif text == "离线预览":
            tone = "offline"
        else:
            tone = "pending"
        if self.property("tone") != tone:
            self.setProperty("tone", tone)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        color = {
            "attention": "#f19482", "ready": "#a4cb9d",
            "offline": "#9e9e92", "pending": "#ecc281",
        }[self.property("tone")]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QPointF(13, self.height() / 2), 3, 3)


class ElidedLabel(QLabel):
    def __init__(self, text: str, name: str):
        super().__init__(text)
        self.setObjectName(name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def setText(self, text: str):
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, event):
        painter = QPainter(self)
        area = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, area.width())
        self.style().drawItemText(painter, area, Qt.AlignmentFlag.AlignVCenter, self.palette(),
                                  self.isEnabled(), text, QPalette.ColorRole.WindowText)


class DrawingList(QListWidget):
    def paintEvent(self, event):
        super().paintEvent(event)
        if self.count() == 0:
            painter = QPainter(self.viewport())
            painter.setPen(QColor("#756f62"))
            painter.drawText(self.viewport().rect(), Qt.AlignmentFlag.AlignCenter, "暂无附加图形")


class PaperView(QGraphicsView):
    zoom_changed = Signal(int)
    item_moved = Signal(int, float, float)

    def __init__(self):
        super().__init__()
        self.paper = QRectF()
        self.current_page: Page | None = None
        self.zoom_level = 100
        self._layout_editing = False
        self._ink_items: list[QGraphicsPathItem] = []
        self._group_paths: dict[int, QGraphicsPathItem] = {}
        self._layout_requested = False
        self._guide_key = None
        self._guide_items = []
        self._travel_items: list[PreviewPath] = []
        self._cache = PreviewCache()
        self._settle_zoom = QTimer(self, singleShot=True, interval=120)
        self._settle_zoom.timeout.connect(self._finish_zoom)
        self._progress: tuple[int, float] | None = None
        self._active: CurrentStroke | None = None
        self._partial: PreviewPath | None = None
        self._hovered_item: int | None = None
        self._selected_item: int | None = None
        self._drag_start: QPointF | None = None
        self._drag_limits: tuple[Point, Point] | None = None
        self.setObjectName("PaperView")
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.viewport().setMouseTracking(True)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setAccessibleName("纸面预览")
        self.setToolTip("按住 Ctrl 滚动缩放，拖动平移。绿点标记起笔与回位。")
        self.grid = QPixmap(20, 20)
        self.grid.fill(Qt.GlobalColor.transparent)
        painter = QPainter(self.grid)
        painter.setPen(QColor("#46473d"))
        painter.drawPoint(0, 0)
        painter.end()

    def drawBackground(self, painter, rect):
        painter.save()
        painter.resetTransform()
        bounds = self.viewport().rect()
        shade = QLinearGradient(bounds.topLeft(), bounds.bottomLeft())
        shade.setColorAt(0, QColor("#242620"))
        shade.setColorAt(1, QColor("#30312a"))
        painter.fillRect(bounds, shade)
        painter.drawTiledPixmap(bounds, self.grid)
        if self.paper.isEmpty():
            painter.setPen(QColor("#c4bfb0"))
            painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, "暂无可预览的纸面")
        painter.restore()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        # The background gradient and dot grid are anchored to the viewport.
        self.viewport().update()

    _CHUNK = 96
    # This ink at 92% over the paper gives the ordinary near-black preview.
    # Opacity changes preserve each block's raster when playback starts or stops.
    _INK = "#10140d"
    _NORMAL = .92

    def set_layout_editing(self, enabled: bool):
        if self._layout_requested != enabled:
            self._layout_requested = enabled
            self._sync_layout_mode()

    def _sync_layout_mode(self):
        enabled = self._layout_requested and self._progress is None
        if enabled == self._layout_editing:
            return
        self._clear_layout_interaction()
        self._layout_editing = enabled
        drag_mode = QGraphicsView.DragMode.NoDrag if enabled else QGraphicsView.DragMode.ScrollHandDrag
        self.setDragMode(drag_mode)
        self.setToolTip(
            "拖动笔画组可调整纸面位置，按 Esc 取消。按住 Ctrl 滚动缩放。"
            if enabled else "按住 Ctrl 滚动缩放，拖动平移。绿点标记起笔与回位。"
        )
        self._draw_ink()

    def show_page(self, page: Page | None, settings: LayoutSettings | None = None, *,
                  guides: bool = True, grid: bool = False, travel: bool = False, preserve_view: bool = True):
        scene = self.scene()
        # Page is immutable. Equality deliberately ignores draggable groups.
        if page is self.current_page:
            if page is not None:
                self._update_layers(settings, guides, grid, travel)
                if not preserve_view:
                    self.fit_page()
            return
        paper = QRectF(0, 0, page.width_mm, page.height_mm) if page else QRectF()
        keep_view = (preserve_view and page is not None and self.current_page is not None
                     and paper == self.paper and page.origin_mm == self.current_page.origin_mm)
        self._clear_layout_interaction()
        self._settle_zoom.stop()
        self._cache.zooming = self._cache.refining = False
        self._cache.clear()
        self._progress = self._active = self._partial = None
        self._ink_items.clear()
        self._group_paths.clear()
        self._guide_items.clear()
        self._guide_key = None
        self._travel_items.clear()
        self.current_page = None
        self._sync_layout_mode()
        scene.clear()
        self.current_page = page
        self.paper = paper
        if not page:
            scene.setSceneRect(QRectF())
            self.viewport().update()
            return
        scene.setSceneRect(self.paper.adjusted(-8, -8, 8, 8))
        for offset, opacity in ((3.5, 24), (2, 49), (1, 80)):
            scene.addRect(self.paper.translated(offset, offset), QPen(Qt.PenStyle.NoPen), QColor(0, 0, 0, opacity))
        scene.addRect(self.paper, pen("#e6e0d0", .20), QColor("#fffdf6"))
        self._update_layers(settings, guides, grid, travel)
        self._draw_ink()
        origin_x, origin_y = page.origin_mm
        marker = scene.addEllipse(origin_x - 1.15, origin_y - 1.15, 2.3, 2.3,
                                  pen("#234f39", .25), QColor("#a8dfad"))
        marker.setZValue(2)
        marker.setToolTip("实际起笔及返回位置；绿色标记不会写到纸上。")
        if not keep_view:
            self.fit_page()

    def _update_layers(self, settings, guides, grid, travel):
        key = (settings, guides, grid) if settings is not None and (guides or grid) else None
        if key != self._guide_key:
            for item in self._guide_items:
                self.scene().removeItem(item)
            self._guide_items.clear()
            if key:
                self._draw_guides(*key)
            self._guide_key = key
        if travel and not self._travel_items:
            for start in range(0, len(self.current_page.strokes), self._CHUNK):
                path = self._travel_path(start)
                item = PreviewPath(path, pen("#ca873f", .14, dashed=True), self._cache)
                item.setZValue(.5)
                self.scene().addItem(item)
                self._travel_items.append(item)
        elif not travel:
            for item in self._travel_items:
                self._cache.discard(item)
                self.scene().removeItem(item)
            self._travel_items.clear()

    def set_writing_progress(self, completed: int | None, fraction: float = 0.0):
        """Show page-local progress. None restores normal ink and layout editing."""
        page = self.current_page
        if page is None:
            return
        count = len(page.strokes)
        if completed is None:
            progress = None
        else:
            completed = max(0, min(count, completed))
            progress = (completed, max(0.0, min(1.0, fraction)) if completed < count else 0.0)
        old = self._progress
        if old == progress:
            return
        self._update_active_area()
        self._progress = progress
        self._sync_layout_mode()
        if old is None or progress is None or old[0] != completed:
            self._active = None
            if progress is not None and completed < count:
                self._active = CurrentStroke(page.strokes[completed])
            if not self._layout_editing:
                self._update_written_chunks(old[0] if old else None, completed)
            if progress is None and self._partial is not None:
                self._cache.discard(self._partial)
                self.scene().removeItem(self._partial)
                self._partial = None
        if self._active is not None:
            self._active.seek(progress[1])
            self._update_active_area()

    def _update_written_chunks(self, previous, completed):
        # Only the chunk containing the cursor needs a separate completed prefix.
        size = self._CHUNK
        first, stop = 0, len(self._ink_items)
        if previous is not None and completed is not None:
            first = min(previous, completed) // size
            stop = min(stop, max(previous, completed) // size + 1)
        count = len(self.current_page.strokes)
        for index in range(first, stop):
            item = self._ink_items[index]
            end = min(count, (index + 1) * size)
            done = completed is not None and end <= completed
            item.setOpacity(self._NORMAL if completed is None else (1.0 if done else .22))
        if completed is not None and completed < count and completed % size:
            start = completed - completed % size
            path = self._line_path(self.current_page.strokes[start:completed], dots=True)
            if self._partial is None:
                self._partial = PreviewPath(path, pen(self._INK, .25), self._cache)
                self._partial.setZValue(1.5)
                self.scene().addItem(self._partial)
            else:
                self._partial.setPath(path)
            self._partial.setVisible(True)
        elif self._partial is not None:
            self._partial.setVisible(False)

    def _update_active_area(self):
        active = self._active
        if active is None or active.tip is None:
            return
        bounds = active.prefix.controlPointRect().adjusted(-.2, -.2, .2, .2)
        bounds = bounds.united(QRectF(active.tip, active.tip).adjusted(-.1, -.1, .1, .1))
        area = self.viewportTransform().mapRect(bounds).toAlignedRect().adjusted(-10, -10, 10, 10)
        self.viewport().update(area)

    def _draw_ink(self):
        scene = self.scene()
        for ink in self._ink_items:
            self._cache.discard(ink)
            scene.removeItem(ink)
        self._ink_items.clear()
        self._group_paths.clear()
        page = self.current_page
        if page is None:
            return
        if not self._layout_editing or not page.items:
            for start in range(0, len(page.strokes), self._CHUNK):
                self._add_ink(self._line_path(page.strokes[start:start + self._CHUNK], dots=True))
            return
        ungrouped = QPainterPath()
        covered = 0
        for index, group in enumerate(page.items):
            if covered < group.start:
                ungrouped.addPath(self._line_path(page.strokes[covered:group.start], dots=True))
            path = self._line_path(page.strokes[group.start:group.stop], dots=True)
            if not path.isEmpty():
                self._group_paths[index] = self._add_ink(path)
            covered = group.stop
        ungrouped.addPath(self._line_path(page.strokes[covered:], dots=True))
        if not ungrouped.isEmpty():
            self._add_ink(ungrouped)

    def _add_ink(self, path: QPainterPath) -> QGraphicsPathItem:
        ink = PreviewPath(path, pen(self._INK, .25), self._cache)
        ink.setOpacity(self._NORMAL)
        self.scene().addItem(ink)
        ink.setZValue(1)
        self._ink_items.append(ink)
        return ink

    def _travel_path(self, first: int, moved_item: int | None = None, delta: Point = (0.0, 0.0)) -> QPainterPath:
        page = self.current_page
        path = QPainterPath()
        previous = origin = page.origin_mm
        group = page.items[moved_item] if moved_item is not None else None
        dx, dy = delta
        stop = min(len(page.strokes), first + self._CHUNK)
        for index in range(first - 1, -1, -1):
            if page.strokes[index]:
                previous = page.strokes[index][-1]
                if group and group.start <= index < group.stop:
                    previous = (previous[0] + dx, previous[1] + dy)
                break
        for index in range(first, stop):
            stroke = page.strokes[index]
            if not stroke:
                continue
            start, end = stroke[0], stroke[-1]
            if group is not None and group.start <= index < group.stop:
                start = (start[0] + dx, start[1] + dy)
                end = (end[0] + dx, end[1] + dy)
            if previous != start:
                path.moveTo(*previous)
                path.lineTo(*start)
            previous = end
        if stop == len(page.strokes) and previous != origin:
            path.moveTo(*previous)
            path.lineTo(*origin)
        return path

    def _scene_position(self, event) -> QPointF:
        return self.viewportTransform().inverted()[0].map(event.position())

    def _item_at(self, point: QPointF) -> int | None:
        tolerance = 6 / self.transform().m11()
        tolerance_squared = tolerance * tolerance
        x, y = point.x(), point.y()
        candidates = []
        for index, ink in self._group_paths.items():
            bounds = ink.boundingRect()
            if bounds.adjusted(-tolerance, -tolerance, tolerance, tolerance).contains(point):
                candidates.append((index, bounds.contains(point)))
        if len(candidates) == 1 and candidates[0][1]:
            return candidates[0][0]
        best = None
        for index, inside in candidates:
            group = self.current_page.items[index]
            distance = float("inf")
            for stroke in self.current_page.strokes[group.start:group.stop]:
                if len(stroke) == 1:
                    ax, ay = stroke[0]
                    distance = min(distance, (x - ax) ** 2 + (y - ay) ** 2)
                for (ax, ay), (bx, by) in pairwise(stroke):
                    dx, dy = bx - ax, by - ay
                    length_squared = dx * dx + dy * dy
                    along = ((x - ax) * dx + (y - ay) * dy) / length_squared if length_squared else 0.0
                    along = max(0.0, min(1.0, along))
                    distance = min(distance, (x - ax - along * dx) ** 2 + (y - ay - along * dy) ** 2)
            near_ink = distance <= tolerance_squared
            if near_ink or inside:
                rank = (not near_ink, distance, index)
                if best is None or rank < best:
                    best = rank
        return best[2] if best is not None else None

    def drawForeground(self, painter, rect):
        active = self._active
        if active is not None and active.tip is not None:
            painter.save()
            unit = 1 / self.transform().m11()
            painter.setPen(pen("#087b68", max(.34, 2 * unit)))
            painter.drawPath(active.prefix)
            painter.drawLine(active.prefix.currentPosition(), active.tip)
            painter.setPen(pen("#fffdf6", 1.5 * unit))
            painter.setBrush(QColor("#d75527"))
            painter.drawEllipse(active.tip, 4.5 * unit, 4.5 * unit)
            painter.restore()
        if self._hovered_item is None and self._selected_item is None:
            return
        painter.save()
        padding = 3 / self.transform().m11()
        for index in dict.fromkeys((self._hovered_item, self._selected_item)):
            ink = self._group_paths.get(index)
            if ink is None:
                continue
            selected = index == self._selected_item
            outline = pen("#156955" if selected else "#647c75", 2 if selected else 1, dashed=not selected)
            outline.setCosmetic(True)
            painter.setPen(outline)
            painter.drawRect(ink.sceneBoundingRect().adjusted(-padding, -padding, padding, padding))
        painter.restore()

    def _set_hovered_item(self, index: int | None):
        if index != self._hovered_item:
            self._hovered_item = index
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor if index is not None else Qt.CursorShape.ArrowCursor)
            self.viewport().update()

    def _clear_layout_interaction(self):
        if self._drag_start is not None:
            self._set_drag_preview((0.0, 0.0))
            self._drag_start = None
            self._drag_limits = None
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        self._set_hovered_item(None)
        if self._selected_item is not None:
            self._selected_item = None
            self.viewport().update()

    def _set_drag_preview(self, delta: Point):
        ink = self._group_paths[self._selected_item]
        if ink.pos() != QPointF(*delta):
            ink.setPos(*delta)
            if self._travel_items:
                group = self.current_page.items[self._selected_item]
                last = group.stop
                strokes = self.current_page.strokes
                while last < len(strokes) and not strokes[last]:
                    last += 1
                for i in range(group.start // self._CHUNK, min(len(self._travel_items), last // self._CHUNK + 1)):
                    self._travel_items[i].setPath(self._travel_path(i * self._CHUNK, self._selected_item, delta))

    def _drag_delta(self, event) -> Point:
        delta = self._scene_position(event) - self._drag_start
        lower, upper = self._drag_limits
        return max(lower[0], min(upper[0], delta.x())), max(lower[1], min(upper[1], delta.y()))

    def mousePressEvent(self, event):
        if self._layout_editing:
            if event.button() == Qt.MouseButton.LeftButton:
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                self._clear_layout_interaction()
                position = self._scene_position(event)
                self._selected_item = self._item_at(position)
                if self._selected_item is not None:
                    page = self.current_page
                    width, height = page.width_mm, page.height_mm
                    # A full-page displacement reaches each limit, including engine rounding.
                    self._drag_limits = (
                        model.limit_page_item_delta(page, self._selected_item, -width, -height),
                        model.limit_page_item_delta(page, self._selected_item, width, height),
                    )
                    self._drag_start = position
                    self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
                self.viewport().update()
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton and self._drag_start is not None:
                self._clear_layout_interaction()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._layout_editing and event.button() == Qt.MouseButton.LeftButton:
            self.mousePressEvent(event)
        else:
            super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_start is not None:
            if event.buttons() & Qt.MouseButton.LeftButton:
                self._set_drag_preview(self._drag_delta(event))
                event.accept()
                return
            self._clear_layout_interaction()
        if self._layout_editing:
            self._set_hovered_item(self._item_at(self._scene_position(event)))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._layout_editing and event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            if self._drag_start is not None:
                index = self._selected_item
                delta = self._drag_delta(event)
                self._clear_layout_interaction()
                if delta != (0.0, 0.0):
                    self.item_moved.emit(index, *delta)
                    return
                self._selected_item = index
                self.viewport().update()
            self._set_hovered_item(self._item_at(self._scene_position(event)))
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._layout_editing:
            self._clear_layout_interaction()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        self._clear_layout_interaction()
        super().focusOutEvent(event)

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.Leave:
            self._set_hovered_item(None)
        elif event.type() in (QEvent.Type.Hide, QEvent.Type.UngrabMouse):
            self._clear_layout_interaction()
        return super().viewportEvent(event)

    def _draw_guides(self, settings: LayoutSettings, guides: bool, grid: bool):
        left, top, right_margin, bottom_margin = settings.margins_mm
        right = settings.width_mm - right_margin
        bottom = settings.height_mm - bottom_margin
        if right <= left or bottom <= top:
            return
        pitch = settings.line_pitch_mm
        lines = []
        if grid and pitch is not None:
            lines.extend(((left, top + index * pitch), (right, top + index * pitch))
                         for index in range(settings.lines_per_page))
            lines.append(((left, bottom), (right, bottom)))
        grid_lines = len(lines)
        if guides and any((left, top, right_margin, bottom_margin)):
            corners = ((left, top), (right, top), (right, bottom), (left, bottom), (left, top))
            lines.extend(zip(corners, corners[1:]))
        # The engine lays out ink in the original paper coordinates before rotating the page.
        paths = rotate_page(Page(settings.width_mm, settings.height_mm, tuple(lines)), settings.rotation).strokes
        if grid_lines:
            self._guide_items.append(self.scene().addPath(self._line_path(paths[:grid_lines]), pen("#a6b2af", .16)))
        if len(paths) > grid_lines:
            self._guide_items.append(self.scene().addPath(self._line_path(paths[grid_lines:]), pen("#aa9d84", .17, dashed=True)))

    @staticmethod
    def _line_path(strokes, *, dots=False):
        path = QPainterPath()
        for stroke in strokes:
            if dots and len(stroke) == 1:
                path.addEllipse(QPointF(*stroke[0]), .06, .06)
            if len(stroke) < 2:
                continue
            path.moveTo(*stroke[0])
            for position in stroke[1:]:
                path.lineTo(*position)
        return path

    def fit_page(self):
        if not self.paper.isEmpty():
            self._clear_layout_interaction()
            self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
            self.zoom_level = 100
            self.zoom_changed.emit(self.zoom_level)

    def zoom(self, direction: int):
        if self.paper.isEmpty():
            return
        self._clear_layout_interaction()
        target = max(40, min(400, round(self.zoom_level * (1.2 if direction > 0 else 1 / 1.2))))
        if target == self.zoom_level:
            return
        self._cache.refining = False
        self._cache.zooming = True
        self._settle_zoom.start()
        ratio = target / self.zoom_level
        self.scale(ratio, ratio)
        self.zoom_level = target
        self.zoom_changed.emit(target)

    def _finish_zoom(self):
        self._cache.zooming = False
        self._cache.refining = True
        self.viewport().update()

    def paintEvent(self, event):
        cache = self._cache
        cache.deadline = None
        cache.deferred = False
        super().paintEvent(event)
        if cache.deferred:
            self.viewport().update()
        else:
            cache.refining = False

    def resizeEvent(self, event):
        self._clear_layout_interaction()
        super().resizeEvent(event)
        if self.zoom_level == 100:
            self.fit_page()

    def wheelEvent(self, event):
        self._clear_layout_interaction()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(event.angleDelta().y())
            event.accept()
        else:
            super().wheelEvent(event)


def export_svg(page: Page, destination: Path):
    svg = ET.Element("svg", {
        "xmlns": "http://www.w3.org/2000/svg",
        "width": f"{page.width_mm}mm", "height": f"{page.height_mm}mm",
        "viewBox": f"0 0 {page.width_mm} {page.height_mm}",
    })
    ET.SubElement(svg, "title").text = "月书·书写预览"
    ET.SubElement(svg, "desc").text = f"Task origin: X={page.origin_mm[0]:g} mm, Y={page.origin_mm[1]:g} mm."
    group = ET.SubElement(svg, "g", {"fill": "none", "stroke": "#183d35", "stroke-width": "0.22", "stroke-linecap": "round", "stroke-linejoin": "round"})
    for stroke in page.strokes:
        if len(stroke) == 1:
            x, y = stroke[0]
            ET.SubElement(group, "circle", cx=f"{x:.3f}", cy=f"{y:.3f}", r="0.11", fill="#183d35", stroke="none")
        elif len(stroke) >= 2:
            commands = " ".join(f"{'M' if not index else 'L'} {horizontal:.3f} {vertical:.3f}"
                                for index, (horizontal, vertical) in enumerate(stroke))
            ET.SubElement(group, "path", d=commands)
    ET.indent(svg)
    ET.ElementTree(svg).write(destination, encoding="utf-8", xml_declaration=True)


class SketchCanvas(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(460, 260)
        self.strokes: list[list[Point]] = []
        self.active: list[Point] | None = None

    def _frame(self):
        return QRectF(self.rect()).adjusted(8, 8, -8, -8)

    def _normal_point(self, pos: QPointF) -> Point:
        frame = self._frame()
        return (max(0.0, min(1.0, (pos.x() - frame.left()) / frame.width())),
                max(0.0, min(1.0, (pos.y() - frame.top()) / frame.height())))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._frame().contains(event.position()):
            self.active = [self._normal_point(event.position())]

    def mouseMoveEvent(self, event):
        if self.active is not None:
            point = self._normal_point(event.position())
            prior = self.active[-1]
            if abs(point[0] - prior[0]) + abs(point[1] - prior[1]) >= .004:
                self.active.append(point)
                self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.active is not None:
            if len(self.active) > 1:
                self.strokes.append(self.active)
            self.active = None
            self.changed.emit()
            self.update()

    def clear(self):
        self.strokes.clear()
        self.changed.emit()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = self._frame()
        painter.setPen(pen("#cfdbd5", 1))
        painter.setBrush(QColor("white"))
        painter.drawRoundedRect(frame, 8, 8)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(pen("#116c55", 2))
        for stroke in self.strokes + ([self.active] if self.active else []):
            path = QPainterPath()
            for index, (horizontal, vertical) in enumerate(stroke):
                coords = frame.left() + horizontal * frame.width(), frame.top() + vertical * frame.height()
                if index:
                    path.lineTo(*coords)
                else:
                    path.moveTo(*coords)
            painter.drawPath(path)


class SketchDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("手绘图形")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("用鼠标画单线图形，每次松开鼠标等于抬笔。"))
        self.canvas = SketchCanvas()
        layout.addWidget(self.canvas)
        sizes = QFormLayout()
        self.physical_width = QDoubleSpinBox()
        self.physical_height = QDoubleSpinBox()
        for widget, value in ((self.physical_width, 72), (self.physical_height, 40)):
            widget.setRange(5, 150)
            widget.setValue(value)
            widget.setSuffix(" mm")
        sizes.addRow("成品宽", self.physical_width)
        sizes.addRow("成品高", self.physical_height)
        layout.addLayout(sizes)
        clear = QPushButton("清空")
        clear.clicked.connect(self.canvas.clear)
        layout.addWidget(clear)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        insert = buttons.button(QDialogButtonBox.StandardButton.Ok)
        insert.setText("插入图形")
        insert.setEnabled(False)
        self.canvas.changed.connect(lambda: insert.setEnabled(bool(self.canvas.strokes)))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def drawing(self) -> VectorShape:
        width, height = self.physical_width.value(), self.physical_height.value()
        strokes = tuple(tuple((horizontal * width, vertical * height) for horizontal, vertical in stroke) for stroke in self.canvas.strokes)
        return VectorShape(width, height, strokes)
