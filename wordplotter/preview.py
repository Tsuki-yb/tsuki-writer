"""Raster cache and arc-length interpolation for the paper preview."""

from bisect import bisect_right
from collections import OrderedDict
from itertools import accumulate, pairwise
from math import ceil, dist, floor
from time import perf_counter

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsPathItem

from .model import Stroke


class PreviewCache:
    """Bound the total raster storage per view, including offscreen strips."""

    MAX_PIXELS = 8 * 1024 * 1024

    def __init__(self):
        self.zooming = False
        self.refining = False
        self.deferred = False
        self.deadline = None
        self._images = OrderedDict()
        self._pixels = 0

    def clear(self):
        self._images.clear()
        self._pixels = 0

    def discard(self, item):
        entry = self._images.pop(item, None)
        if entry is not None:
            image = entry[2]
            self._pixels -= image.width() * image.height()

    def _reuse_scale(self, cached, scale):
        if cached == scale or self.zooming:
            return True
        if not self.refining:
            return False
        # Give the event loop a chance to handle input between batches of strips.
        if self.deadline is None:
            self.deadline = perf_counter() + .008
        elif perf_counter() >= self.deadline:
            self.deferred = True
            return True
        return False

    def paint(self, item, painter):
        scale = painter.deviceTransform().m11()
        if scale <= 0 or painter.deviceTransform().isRotating():
            painter.strokePath(item.path(), item.pen())
            return
        entry = self._images.get(item)
        if entry is not None and self._reuse_scale(entry[0], scale):
            self._images.move_to_end(item)
            _, target, image = entry
        else:
            self.discard(item)
            bounds = item.boundingRect()
            left = floor(bounds.left() * scale) - 1
            top = floor(bounds.top() * scale) - 1
            width = ceil(bounds.right() * scale) - left + 1
            height = ceil(bounds.bottom() * scale) - top + 1
            pixels = width * height
            # A sparse diagonal or a very large drawing can span the whole page.
            if pixels > self.MAX_PIXELS // 2 or max(width, height) > 16384:
                painter.strokePath(item.path(), item.pen())
                return
            while self._pixels + pixels > self.MAX_PIXELS:
                self.discard(next(iter(self._images)))
            image = QPixmap(width, height)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as raster:
                raster.setRenderHint(QPainter.RenderHint.Antialiasing)
                raster.translate(-left, -top)
                raster.scale(scale, scale)
                style = item.pen()
                path = item.path()
                if style.widthF() * scale > 1 and style.style() == Qt.PenStyle.SolidLine:
                    # Qt's wide, antialiased stroker gets expensive on compound paths.
                    raster.setPen(style)
                    for polyline in path.toSubpathPolygons():
                        raster.drawPolyline(polyline)
                else:
                    raster.strokePath(path, style)
            target = QRectF(left / scale, top / scale, width / scale, height / scale)
            self._images[item] = (scale, target, image)
            self._pixels += pixels
        painter.drawPixmap(target, image, QRectF(image.rect()))


class PreviewPath(QGraphicsPathItem):
    """Non-interactive ink. Layout hit testing uses the original page geometry."""

    def __init__(self, path: QPainterPath, pen: QPen, cache: PreviewCache):
        super().__init__(path)
        self.cache = cache
        super().setPen(pen)
        self._bounds = self._ink_bounds(path)

    def boundingRect(self):
        return self._bounds

    def _ink_bounds(self, path):
        # Round joins/caps. Avoid constructing the full stroked outline for picking.
        pad = self.pen().widthF() / 2
        return path.controlPointRect().adjusted(-pad, -pad, pad, pad)

    def shape(self):
        return QPainterPath()

    def paint(self, painter, option, widget=None):
        self.cache.paint(self, painter)

    def setPen(self, pen):
        self.cache.discard(self)
        super().setPen(pen)
        self._bounds = self._ink_bounds(self.path())

    def setPath(self, path):
        self.cache.discard(self)
        super().setPath(path)
        self._bounds = self._ink_bounds(path)


class CurrentStroke:
    """Build the length index once and only append vertices crossed since last frame."""

    def __init__(self, stroke: Stroke):
        self.points = stroke
        self.lengths = list(accumulate((dist(a, b) for a, b in pairwise(stroke)), initial=0.0))
        self.prefix = QPainterPath()
        self.count = 0
        self.tip = None

    def seek(self, fraction: float):
        if not self.points:
            return
        length = fraction * self.lengths[-1]
        stop = bisect_right(self.lengths, length)
        if not self.count or stop < self.count:
            self.prefix = QPainterPath(QPointF(*self.points[0]))
            self.count = 1
        for i in range(self.count, stop):
            self.prefix.lineTo(*self.points[i])
        self.count = stop
        a = QPointF(*self.points[stop - 1])
        if stop == len(self.points):
            self.tip = a
        else:
            start = self.lengths[stop - 1]
            ratio = (length - start) / (self.lengths[stop] - start)
            self.tip = a + (QPointF(*self.points[stop]) - a) * ratio
