"""A standalone, reviewed paper-reference importer for the sampling window."""

from pathlib import Path

from PIL import Image, ImageDraw
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QGraphicsScene, QGraphicsView, QHBoxLayout,
    QHeaderView, QLabel, QPushButton, QStackedWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .model import Strokes
from .paper_samples import extract_cells, load_photo, reviewed_references, sheet_svg


def _pixmap(image):
    rgb = image.convert("RGB")
    data = rgb.tobytes()
    return QPixmap.fromImage(QImage(data, rgb.width, rgb.height, 3 * rgb.width,
                                    QImage.Format.Format_RGB888).copy())


class _CornerView(QGraphicsView):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setTransformationAnchor(self.ViewportAnchor.AnchorUnderMouse)
        self.corners = []
        self.pins = []
        self.photo = None
        self.zoom = 1.
        self.setMinimumSize(280, 210)

    def set_photo(self, image):
        self.scene().clear()
        self.pins.clear()
        self.corners.clear()
        self.photo = self.scene().addPixmap(_pixmap(image))
        self.scene().setSceneRect(self.photo.boundingRect())
        self.zoom = 1.
        self.fitInView(self.photo, Qt.AspectRatioMode.KeepAspectRatio)
        self.changed.emit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.photo is not None and self.zoom == 1.:
            self.fitInView(self.photo, Qt.AspectRatioMode.KeepAspectRatio)

    def wheelEvent(self, event):
        if self.photo is None:
            return
        level = min(12., max(1., self.zoom * (1.5 if event.angleDelta().y() > 0 else 1/1.5)))
        self.scale(level/self.zoom, level/self.zoom)
        self.zoom = level
        if level == 1.:
            self.fitInView(self.photo, Qt.AspectRatioMode.KeepAspectRatio)
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.add_corner(self.mapToScene(event.position().toPoint()))
            event.accept()
        else:
            super().mousePressEvent(event)

    def add_corner(self, pos: QPointF):
        if self.photo is None or not self.photo.boundingRect().contains(pos) or len(self.corners) == 4:
            return
        self.corners.append((pos.x(), pos.y()))
        pin = self.scene().addEllipse(QRectF(-5, -5, 10, 10), QPen(QColor("#e77618"), 2))
        pin.setFlag(pin.GraphicsItemFlag.ItemIgnoresTransformations)
        pin.setPos(pos)
        self.pins.append(pin)
        self.changed.emit()

    def undo(self):
        if self.pins:
            self.scene().removeItem(self.pins.pop())
            self.corners.pop()
            self.changed.emit()


def _centerline_preview(strokes):
    image = Image.new("RGB", (160, 160), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 159, 159), outline="#adb6b9")
    for fragment in strokes:
        points = [(round(159*x), round(159*y)) for x, y in fragment]
        if len(points) == 1:
            draw.point(points[0], fill="#18546b")
        else:
            draw.line(points, fill="#18546b", width=2)
    return image


def _thumbnail(image):
    label = QLabel()
    label.setPixmap(_pixmap(image).scaledToHeight(108, Qt.TransformationMode.SmoothTransformation))
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


class PaperSampleDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("纸面参考采样")
        self.resize(760, 700)
        self.image = None
        self.cells = []
        self.checks = {}
        self.references: dict[str, Strokes] = {}
        layout = QVBoxLayout(self)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages)
        setup = QWidget()
        setup_layout = QVBoxLayout(setup)
        self.pages.addWidget(setup)
        instructions = QLabel("打印 P1 表格，用深色笔在题签对应的格内书写。载入扫描件或照片后，"
                              "按表上方向依次点选四个黑块中心。可用滚轮放大定位。")
        instructions.setWordWrap(True)
        setup_layout.addWidget(instructions)
        actions = QHBoxLayout()
        save = QPushButton("保存 A4 采样表…")
        save.clicked.connect(self._save_form)
        load = QPushButton("打开扫描件或照片…")
        load.clicked.connect(self._choose_photo)
        self.undo = QPushButton("撤销上一个点")
        actions.addWidget(save)
        actions.addWidget(load)
        actions.addWidget(self.undo)
        setup_layout.addLayout(actions)
        self.view = _CornerView()
        self.view.changed.connect(self._update_corners)
        self.undo.clicked.connect(self.view.undo)
        setup_layout.addWidget(self.view, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        setup_layout.addWidget(self.status)
        self.extract = QPushButton("校正并查看字格")
        self.extract.clicked.connect(self._review)
        setup_layout.addWidget(self.extract)

        review = QWidget()
        review_layout = QVBoxLayout(review)
        self.pages.addWidget(review)
        self.review_info = QLabel()
        self.review_info.setWordWrap(True)
        review_layout.addWidget(self.review_info)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("题签", "原图（含题签）", "提取的中心线", "审核"))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(self.table.EditTrigger.NoEditTriggers)
        review_layout.addWidget(self.table)
        bar = QHBoxLayout()
        back = QPushButton("返回定位")
        back.clicked.connect(lambda: self.pages.setCurrentIndex(0))
        bar.addWidget(back)
        self.confirm = QPushButton("采用已核对的字")
        self.confirm.clicked.connect(self._finish)
        self.confirm.setEnabled(False)
        bar.addWidget(self.confirm)
        review_layout.addLayout(bar)
        cancel = QPushButton("关闭")
        cancel.clicked.connect(self.reject)
        layout.addWidget(cancel, alignment=Qt.AlignmentFlag.AlignRight)
        self._update_corners()

    def _save_form(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存采样表", "纸面采样-P1.svg", "SVG (*.svg)")
        if path:
            try:
                Path(path).write_bytes(sheet_svg().encode("utf-8"))
                self.status.setText("采样表已保存。用浏览器按 A4 纵向打印，写好后在此打开照片。")
            except OSError as exc:
                self.status.setText(str(exc))

    def _choose_photo(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开采样照片", "", "图像 (*.jpg *.jpeg *.png *.tif *.tiff *.bmp)")
        if path:
            try:
                self.open_photo(path)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                self.status.setText(f"读取图像失败。{exc}")

    def open_photo(self, path):
        image = load_photo(path)
        self.image = image
        self.view.set_photo(image)
        self.pages.setCurrentIndex(0)

    def _update_corners(self):
        count = len(self.view.corners)
        self.undo.setEnabled(bool(count))
        self.extract.setEnabled(count == 4)
        if self.image is None:
            status = "等待打开 P1 采样表照片。"
        elif count == 4:
            status = "四个点已标记。可以校正，也可以撤销重选。"
        else:
            corner = ("左上", "右上", "右下", "左下")[count]
            status = f"第 {count+1} / 4 点　请点击表格{corner}的黑块中心。"
        self.status.setText(status)

    def _review(self):
        try:
            self.cells = extract_cells(self.image, self.view.corners)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.checks.clear()
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.cells))
        for row, cell in enumerate(self.cells):
            self.table.setRowHeight(row, 114)
            self.table.setItem(row, 0, QTableWidgetItem(f"{cell.number:02d}　{cell.char}"))
            self.table.setCellWidget(row, 1, _thumbnail(cell.labeled_crop))
            self.table.setCellWidget(row, 2, _thumbnail(_centerline_preview(cell.fragments)))
            if cell.fragments:
                check = QCheckBox("靠边，请核对" if cell.near_edge else "已核对")
                self.checks[cell.number] = check
                check.toggled.connect(self._update_selection)
                self.table.setCellWidget(row, 3, check)
            else:
                self.table.setItem(row, 3, QTableWidgetItem("空格，已跳过"))
        self.review_info.setText(f"检测到 {len(self.checks)} 个有墨迹的字格。请对照原图中的编号、"
                                 "题签和手写字，中心线完整且字相符时逐格勾选。")
        self.table.scrollToTop()
        self._update_selection()
        self.pages.setCurrentIndex(1)

    def _update_selection(self):
        count = sum(check.isChecked() for check in self.checks.values())
        self.confirm.setEnabled(count > 0)
        self.confirm.setText(f"采用已核对的字（{count}）")

    def _finish(self):
        self.references = reviewed_references(self.cells, (n for n, c in self.checks.items() if c.isChecked()))
        if self.references:
            self.accept()


def collect_paper_references(parent=None) -> dict[str, Strokes]:
    """Open a modal importer; cancellation always returns an empty mapping."""
    dialog = PaperSampleDialog(parent)
    try:
        return dialog.references if dialog.exec() == QDialog.DialogCode.Accepted else {}
    finally:
        dialog.deleteLater()
