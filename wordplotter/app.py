import json
import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from multiprocessing import get_context
from multiprocessing.synchronize import Event
from typing import Callable

from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, QSize, QStandardPaths, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QFontDatabase, QGuiApplication, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu, QMenuBar, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSpinBox, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from .font import FONT_PRESETS, glyph
from .font_dialog import FontPreviewDialog, HandwritingDialog, font_edition
from .grbl import GrblCancelled, GrblConfig, PlotPhase, jog_xy, list_ports, query_controller
from .plot_worker import stream_page
from .playback import Timeline
from .recovery import Recovery
from .layout import (
    MAX_LINES_PER_PAGE, Block, DocumentInput, LayoutResult, LayoutSettings, document_summary_text,
    layout_document, parse_text, read_document,
)
from .model import (
    DEFAULT_PEN_LIFT_MM, MAX_PEN_LIFT_MM, Page, Point, VectorShape, limit_page_item_delta, move_page_items, page_travel,
)
from .molecule import DEFAULT_SIZE_MM, MAX_SIZE_MM, MIN_SIZE_MM, molecule_shape
from .project import PageMove, ProjectState, export_pages, load_project, page_layout_key, save_project
from .svg_import import import_svg
from .stroke_fonts import FontLibrary, FontRef, import_font, learn_personal_font, make_font, save_font
from .update_dialog import UpdateDialog
from .vector_editor import VectorEditorDialog
from .vectors import shape_paths
from .widgets import (
    DeviceBadge, DrawingList, ElidedLabel, PaperView, SketchDialog, WorkbenchHeader, action_icon, export_svg,
)


PROJECT_DIR = Path(__file__).resolve().parents[1]
STYLE = Path(__file__).with_name("workbench.qss")
ASSETS = Path(__file__).with_name("assets")
BRAND_ICON = ASSETS / "tw-mark.svg"
FONT_FILE_FILTER = "单线字库 (*.gfont *.psf *.twfont *.jsonl *.txt)"
PAPER_PRESETS = (
    ("15×18.3 cm · 25 行", (150, 183, 25)),
    ("A5 · 148×210 mm", (148, 210, 0)),
    ("A4 · 210×297 mm", (210, 297, 0)),
)
MARGIN_FIELDS = (
    ("左", "margin_left_mm"), ("上", "margin_top_mm"),
    ("右", "margin_right_mm"), ("下", "margin_bottom_mm"),
)


@dataclass(frozen=True)
class PlotJob:
    page: Page
    page_number: int
    config: GrblConfig
    rotation: int = 0


class TaskSignals(QObject):
    complete = Signal(int, str, object)
    failed = Signal(int, str, str)
    progress = Signal(int, int, int)
    phase = Signal(int, str)
    trace = Signal(int, object)


class Task(QRunnable):
    def __init__(self, number: int, kind: str, run: Callable):
        super().__init__()
        self.number, self.kind, self.execute = number, kind, run
        self.signals = TaskSignals()

    @Slot()
    def run(self):
        try:
            def progress(done, total):
                self.signals.progress.emit(self.number, done, total)

            if self.kind == "print":
                result = self.execute(progress, lambda phase: self.signals.phase.emit(self.number, phase),
                                      lambda sample: self.signals.trace.emit(self.number, sample))
            else:
                result = self.execute(progress)
        except GrblCancelled as exc:
            self.signals.failed.emit(self.number, "stopped" if exc.queue_cleared else "cancelled", str(exc))
        except Exception as exc:
            self.signals.failed.emit(self.number, self.kind, str(exc))
        else:
            self.signals.complete.emit(self.number, self.kind, result)


def device_error_text(detail: str) -> str:
    message = detail.lower()
    if "startup blocks are not confirmed empty" in message:
        return "已发送暂停指令。控制器的启动指令未确认是空的，请在机器端清理旧任务。"
    if "could not clear cancelled plot" in message:
        return "未能确认控制器已清空旧任务。请在机器端检查状态，确认空闲后再开始书写。"
    if any(error in message for error in ("getoverlappedresult failed", "writefile failed", "clearcommerror failed")):
        return "串口通信中途失败。请检查机器和 USB 连接，读取设备状态后重新对准纸角。"
    if "access is denied" in message or "permissionerror" in message or "拒绝访问" in message:
        return "串口无法打开，可能正被其他软件占用。请关闭占用串口的程序，再读取设备状态。"
    if "expected grbl idle" in message or "planner is not confirmed empty" in message:
        return "控制器忙碌、暂停或仍有排队指令。请在机器端结束旧任务，再确认状态为 Idle。"
    if "recovery position changed" in message:
        return "定位后笔架坐标发生变化，已取消联动。请重新复位，或手动对准原起点。"
    if "pause position" in message or "offset changed" in message:
        return "停笔坐标或工作原点已变化，已中止续写。请检查设备状态，再重新对位。"
    if "serial writer exited" in message:
        return "串口发送进程意外退出。请先确认设备已停止，再检查控制器状态。"
    if "left the confirmed pause" in message or "confirm pausing" in message or "confirm resuming" in message:
        return "无法确认控制器完成暂停或继续。请检查机器状态后重新对齐纸张。"
    if "alarm" in message or "door:" in message:
        return "控制器报告报警或保护状态。请在机器端检查报警原因。"
    if "waiting for grbl motion to finish" in message:
        return "控制器已接收本页指令，但在预期时间内尚未完成运动。请检查笔架和设备状态。"
    if "timed out" in message or "serial communication" in message or "serial write" in message:
        return "串口通信未完成。请检查设备供电、USB 连接和所选端口，随后点击「读取状态」。"
    if "configured travel" in message or "motion envelope" in message or "expected position" in message:
        return "笔架坐标超出预期范围。请检查纸张方向、对齐位置和实际行程。"
    if "controller reported error:" in message:
        return "控制器拒绝了一条指令。展开详细信息查看控制器返回的错误码。"
    return "控制器未能完成操作。展开详细信息查看返回内容。"


def label(text: str, name: str = "") -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    return widget


def button(text: str, name: str = "", *, icon: QIcon | None = None, hint: str = "") -> QPushButton:
    widget = QPushButton(text)
    if name:
        widget.setObjectName(name)
    if icon is not None:
        widget.setIcon(icon)
        widget.setIconSize(QSize(16, 16))
    if hint:
        widget.setAccessibleName(hint)
        widget.setToolTip(hint)
    return widget


def decimal(value: float, minimum: float, maximum: float, *, suffix=" mm", step=.2) -> QDoubleSpinBox:
    widget = QDoubleSpinBox()
    widget.setDecimals(1)
    widget.setRange(minimum, maximum)
    widget.setSingleStep(step)
    widget.setValue(value)
    widget.setSuffix(suffix)
    return widget


def card(title: str = "") -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("Card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(7)
    if title:
        layout.addWidget(label(title, "CardTitle"))
    return frame, layout


def ui_font() -> str:
    preferred = ("Microsoft YaHei UI", "Microsoft YaHei", "SimSun")
    available = set(QFontDatabase.families())
    if not available.intersection(preferred):
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for filename in ("msyh.ttc", "simsun.ttc"):
            candidate = fonts / filename
            if candidate.is_file() and QFontDatabase.addApplicationFont(str(candidate)) >= 0:
                break
        available = set(QFontDatabase.families())
    return next((family for family in preferred if family in available), "Segoe UI")


def page_corner(page: Page) -> str:
    horizontal, vertical = page.origin_mm
    return ("右" if horizontal > 0 else "左") + ("下" if vertical > 0 else "上")


class Workbench(QMainWindow):
    def __init__(self, *, fonts_path: Path | None = None):
        super().__init__()
        if fonts_path is None:
            data = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
            fonts_path = Path(data) / "TsukiWriter" / "fonts"
        self.recovery_path = Path(fonts_path).parent / "last-writing.json"
        self.font_library = FontLibrary(fonts_path)
        self.font_editions = {}
        self.setWindowTitle("月书 · Tsuki Writer")
        self.brand_icon = QIcon(str(BRAND_ICON))
        self.setWindowIcon(self.brand_icon)
        self.setMinimumSize(960, 570)
        available = self.screen().availableGeometry()
        self.resize(min(1280, available.width() - 16), min(800, available.height() - 40))
        self.setStyleSheet(STYLE.read_text(encoding="utf-8").replace("@UI_FONT@", ui_font()))
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(3)
        self.tasks: dict[int, Task] = {}
        self.sequence = 0
        self.generation = 0
        self.layout_generation = 0
        self.layout_pending = self.preview_dirty = False
        self.document: DocumentInput | None = None
        self.drawings: list[VectorShape] = []
        self.drawing_names: list[str] = []
        self.project_path: Path | None = None
        self.project_dirty = False
        self.document_job: int | None = None
        self.export_job: int | None = None
        self.result: LayoutResult | None = None
        self.base_pages: tuple[Page, ...] = ()
        self.page_keys: tuple[str, ...] = ()
        self.layout_moves: dict[tuple[int, str], dict[int, Point]] = {}
        self.layout_undo: dict[tuple[int, str], list[dict[int, Point]]] = {}
        self.preview_settings: LayoutSettings | None = None
        self.page_index = 0
        self.hardware_job: int | None = None
        self.hardware_kind = ""
        self.cancel: Event | None = None
        self.pause: Event | None = None
        self.plot_phase: str = ""
        self.last_plot: PlotJob | None = None
        self.update_installer = None
        self.available_update = None
        self.dismissed_update = None
        self.timer = QTimer(self)
        self.timer.setInterval(240)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._layout)
        self._compose()
        self._ports()
        self.editor.setPlainText((PROJECT_DIR / "examples" / "示例.md").read_text(encoding="utf-8"))
        self._schedule()
        self._mark_saved()

    def _compose(self):
        top = WorkbenchHeader(ASSETS / "moon-paper.webp")
        menu = QMenuBar(top)
        menu.setNativeMenuBar(False)
        menu.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        files = menu.addMenu("文件(&F)")
        self.open_project_action = self._menu_action(files, "打开项目…", self._open_project, "Ctrl+Shift+O")
        self.save_project_action = self._menu_action(files, "保存项目…", self._save_project, "Ctrl+S")
        self.save_as_action = self._menu_action(files, "项目另存为…", lambda: self._save_project(save_as=True), "Ctrl+Shift+S")
        files.addSeparator()
        self.open_document_action = self._menu_action(files, "导入文档…", self._open, "Ctrl+O")
        self.open_svg_action = self._menu_action(files, "导入 SVG…", self._import_svg)
        files.addSeparator()
        self.batch_svg = self._menu_action(files, "导出全部页面为 SVG…", lambda: self._export_all("svg"))
        self.batch_gcode = self._menu_action(files, "导出全部页面为 G-code…", lambda: self._export_all("gcode"))
        self.export_drawing_action = self._menu_action(files, "导出所选图形为 SVG…", self._export_drawing)
        files.addSeparator()
        self._menu_action(files, "复制 MCP 连接配置…", self._copy_mcp_config)
        help_menu = menu.addMenu("帮助(&H)")
        self.update_action = self._menu_action(help_menu, "检查更新…", self._check_updates)
        central = QWidget()
        central.setObjectName("Root")
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QHBoxLayout(top)
        header.setContentsMargins(20, 16, 20, 16)
        header.setSpacing(10)
        mark = label("", "BrandMark")
        mark.setFixedSize(50, 50)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if self.brand_icon.isNull():
            mark.setText("TW")
        else:
            mark.setPixmap(self.brand_icon.pixmap(QSize(50, 50), self.devicePixelRatioF()))
        header.addWidget(mark)
        identity = QVBoxLayout()
        identity.setSpacing(0)
        brand_line = QHBoxLayout()
        brand_line.setSpacing(6)
        brand_line.addWidget(label("月书", "Brand"))
        brand_line.addWidget(label("TW", "BrandMonogram"), 0, Qt.AlignmentFlag.AlignVCenter)
        identity.addLayout(brand_line)
        identity.addWidget(label("TSUKI WRITER", "Tagline"))
        header.addLayout(identity)
        header.addSpacing(12)
        header.addWidget(menu)
        header.addStretch()
        self.status_badge = DeviceBadge()
        header.addWidget(self.status_badge)
        self.top_write = button("写当前页", "TopWrite", icon=action_icon("play", "#342514", disabled="#b7a68a"))
        self.top_write.clicked.connect(self._print)
        header.addWidget(self.top_write)
        self.top_pause = button("暂停", "TopPause")
        self.top_pause.clicked.connect(self._toggle_pause)
        self.top_pause.hide()
        header.addWidget(self.top_pause)
        self.top_stop = button("停止发送", "Emergency", icon=action_icon("stop", "#ffffff", disabled="#d8aaa0"))
        self.top_stop.clicked.connect(self._stop)
        self.top_stop.hide()
        header.addWidget(self.top_stop)
        outer.addWidget(top)
        workspace = QWidget()
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(12, 12, 12, 10)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(10)
        workspace_layout.addWidget(splitter)
        outer.addWidget(workspace, 1)
        splitter.addWidget(self._document_pane())
        splitter.addWidget(self._preview_pane())
        splitter.addWidget(self._controls_pane())
        for index, stretch in enumerate((0, 1, 0)):
            splitter.setStretchFactor(index, stretch)
        splitter.setSizes([288, 655, 285])
        footer_bar = QFrame()
        footer_bar.setObjectName("FooterBar")
        footer_layout = QHBoxLayout(footer_bar)
        footer_layout.setContentsMargins(16, 5, 16, 5)
        self.footer = ElidedLabel("离线编辑和预览不会打开串口。", "Footer")
        footer_layout.addWidget(self.footer, 1)
        self.update_notice = button("", "Primary")
        self.update_notice.clicked.connect(lambda: self._check_updates(self.available_update))
        self.update_notice.hide()
        footer_layout.addWidget(self.update_notice)
        self.later_update = button("稍后")
        self.later_update.clicked.connect(self._dismiss_update)
        self.later_update.hide()
        footer_layout.addWidget(self.later_update)
        outer.addWidget(footer_bar)
        self.setCentralWidget(central)

    def _menu_action(self, menu, title, callback, shortcut=None):
        action = QAction(title, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(lambda _checked=False: callback())
        menu.addAction(action)
        return action

    def notify_update(self, candidate):
        self.available_update = candidate
        version = candidate.version if candidate is not None else None
        self.update_action.setText(f"检查更新…（{version} 可用）" if version else "检查更新…")
        if candidate:
            self.update_notice.setText(f"发现新版本 v{version} · 查看更新")
        self._refresh_update_notice()

    def _dismiss_update(self):
        if self.available_update is not None:
            self.dismissed_update = self.available_update.version
        self._refresh_update_notice()

    def _refresh_update_notice(self):
        if not hasattr(self, "update_notice"):
            return
        idle = all(job is None for job in (self.hardware_job, self.document_job, self.export_job))
        visible = (idle and self.available_update is not None
                   and self.dismissed_update != self.available_update.version)
        self.update_notice.setVisible(visible)
        self.later_update.setVisible(visible)

    def _check_updates(self, candidate=None):
        if any(job is not None for job in (self.hardware_job, self.document_job, self.export_job)):
            return
        dialog = UpdateDialog(self, candidate=candidate)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.installer is not None:
                self.update_installer = dialog.installer
                self.close()
            elif candidate is not None:
                self._dismiss_update()
        finally:
            self.update_installer = None
            dialog.deleteLater()

    def _copy_mcp_config(self):
        folder = QFileDialog.getExistingDirectory(self, "选择允许 MCP 读写书稿的工作目录")
        if not folder:
            return
        command = Path(sys.executable)
        args = ["--workspace", str(Path(folder).resolve())]
        if getattr(sys, "frozen", False):
            command = command.with_name("TsukiWriter-MCP.exe")
        else:
            if command.name.casefold() == "pythonw.exe":
                command = command.with_name("python.exe")
            args[:0] = [str(PROJECT_DIR / "packaging" / "mcp_launcher.py")]
        entry = {"command": str(command), "args": args}
        config = json.dumps({"mcpServers": {"tsuki-writer": entry}}, ensure_ascii=False, indent=2)
        QGuiApplication.clipboard().setText(config)
        self.footer.setText(f"已复制 MCP 连接配置 · 书稿目录 {folder}")

    def _document_pane(self):
        self.left, layout = card("文稿")
        self.left.setMinimumWidth(238)
        actions = QHBoxLayout()
        open_file = button("导入文档", "ImportButton")
        open_file.clicked.connect(self._open)
        reset_text = button("新建文本")
        reset_text.clicked.connect(self._new_text)
        actions.addWidget(open_file, 1)
        actions.addWidget(reset_text, 1)
        layout.addLayout(actions)
        self.source_name = ElidedLabel("月书功能导览 · 可直接编辑", "Hint")
        layout.addWidget(self.source_name)
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("DocumentEditor")
        self.editor.setAccessibleName("文稿正文")
        self.editor.setMinimumHeight(96)
        self.editor.setPlaceholderText("粘贴文字；用 # 写标题，用 $a^2$ 插入公式。")
        self.editor.textChanged.connect(self._schedule)
        layout.addWidget(self.editor, 1)
        self.convert = button("转换为可编辑文本")
        self.convert.clicked.connect(self._convert_text)
        self.convert.hide()
        layout.addWidget(self.convert)
        layout.addWidget(label("附加图形", "SectionTitle"))
        drawing_bar = QGridLayout()
        drawing_bar.setHorizontalSpacing(6)
        drawing_bar.setVerticalSpacing(5)
        vector = button("矢量绘制")
        vector.clicked.connect(self._vector_editor)
        open_svg = button("导入 SVG")
        open_svg.clicked.connect(self._import_svg)
        basic = button("基础图形")
        basic.clicked.connect(self._basic_shape)
        sketch = button("手绘图形")
        sketch.clicked.connect(self._sketch)
        for index, control in enumerate((vector, open_svg, basic, sketch)):
            drawing_bar.addWidget(control, index // 2, index % 2)
        chemical = button("化学结构…")
        chemical.clicked.connect(self._chemical_structure)
        drawing_bar.addWidget(chemical, 2, 0, 1, 2)
        layout.addLayout(drawing_bar)
        self.drawing_list = DrawingList()
        self.drawing_list.setMinimumHeight(42)
        self.drawing_list.setMaximumHeight(60)
        self.drawing_list.setAccessibleName("附加图形列表")
        self.drawing_list.setToolTip("图形按列表顺序排在文稿之后，可双击编辑。")
        self.drawing_list.currentRowChanged.connect(self._drawing_actions)
        self.drawing_list.itemDoubleClicked.connect(lambda item: self._edit_drawing())
        layout.addWidget(self.drawing_list)
        commands = QHBoxLayout()
        commands.setSpacing(4)
        self.edit_drawing = button("编辑")
        self.edit_drawing.clicked.connect(self._edit_drawing)
        self.up_drawing = button("↑", "IconButton", hint="上移图形")
        self.up_drawing.clicked.connect(lambda: self._move_drawing(-1))
        self.down_drawing = button("↓", "IconButton", hint="下移图形")
        self.down_drawing.clicked.connect(lambda: self._move_drawing(1))
        self.remove_drawing = button("删除图形")
        self.remove_drawing.clicked.connect(self._remove_drawing)
        for control in (self.edit_drawing, self.up_drawing, self.down_drawing, self.remove_drawing):
            commands.addWidget(control)
        layout.addLayout(commands)
        self._drawing_actions()
        self.document_note = label("DOCX / TXT / MD · 公式 $…$ / $$…$$", "Hint")
        self.document_note.setWordWrap(True)
        layout.addWidget(self.document_note)
        return self.left

    def _preview_pane(self):
        center = QFrame()
        center.setObjectName("PreviewPane")
        center.setMinimumWidth(390)
        layout = QVBoxLayout(center)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(13, 9, 12, 9)
        toolbar.setSpacing(5)
        toolbar.addWidget(label("纸面预览", "CardTitle"))
        toolbar.addStretch()
        self.prev_page = button("", "IconButton", icon=action_icon("back"), hint="上一页")
        self.next_page = button("", "IconButton", icon=action_icon("next"), hint="下一页")
        self.prev_page.clicked.connect(lambda: self._navigate(-1))
        self.next_page.clicked.connect(lambda: self._navigate(1))
        self.prev_page.setEnabled(False)
        self.next_page.setEnabled(False)
        self.page_badge = label("— / —", "PageBadge")
        self.page_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_badge.setAccessibleName("页码")
        toolbar.addWidget(self.prev_page)
        toolbar.addWidget(self.page_badge)
        toolbar.addWidget(self.next_page)
        toolbar.addSpacing(5)
        self.drag_layout_button = button("拖动排版", "DragLayout")
        self.drag_layout_button.setCheckable(True)
        self.drag_layout_button.setToolTip("拖动单行文字、图形或表格。再次点击可恢复平移视图。")
        self.drag_layout_button.toggled.connect(self._update_actions)
        toolbar.addWidget(self.drag_layout_button)
        self.export_button = button("导出 SVG")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self._export)
        toolbar.addWidget(self.export_button)
        layout.addLayout(toolbar)
        self.view = PaperView()
        self.view.item_moved.connect(self._move_page_item)
        layout.addWidget(self.view, 1)
        self.timeline = Timeline(self.view)
        layout.addWidget(self.timeline)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(12, 7, 12, 5)
        bottom.setSpacing(5)
        zoom_out = button("", "IconButton", icon=action_icon("minus"), hint="缩小")
        zoom_out.clicked.connect(lambda: self.view.zoom(-1))
        self.fit_button = button("适合页面")
        self.fit_button.setMinimumWidth(76)
        self.fit_button.setToolTip("适合页面。也可按住 Ctrl 滚动缩放。")
        self.fit_button.clicked.connect(self.view.fit_page)
        self.view.zoom_changed.connect(lambda value: self.fit_button.setText("适合页面" if value == 100 else f"{value}%"))
        zoom_in = button("", "IconButton", icon=action_icon("plus"), hint="放大")
        zoom_in.clicked.connect(lambda: self.view.zoom(1))
        self.guides = QCheckBox("边距线")
        self.guides.setChecked(True)
        self.guides.toggled.connect(self._show_page)
        self.line_grid = QCheckBox("行格线")
        self.line_grid.setChecked(True)
        self.line_grid.setEnabled(False)
        self.line_grid.setToolTip("预览格线为行框下沿，字形留白照常。")
        self.line_grid.toggled.connect(self._show_page)
        self.show_travel = QCheckBox("抬笔轨迹")
        self.show_travel.setToolTip("橙色虚线仅供检查抬笔移动，不会出现在绘制或 SVG 中。")
        self.show_travel.toggled.connect(self._show_page)
        bottom.addWidget(self.guides)
        bottom.addWidget(self.line_grid)
        bottom.addWidget(self.show_travel)
        bottom.addStretch()
        for control in (zoom_out, self.fit_button, zoom_in):
            bottom.addWidget(control)
        layout.addLayout(bottom)
        self.layout_edit_bar = QWidget()
        edit_bar = QHBoxLayout(self.layout_edit_bar)
        edit_bar.setContentsMargins(12, 1, 12, 5)
        edit_bar.addWidget(label("拖动文字行、图形或表格", "Hint"), 1)
        self.undo_layout_button = button("撤销拖动")
        self.undo_layout_button.clicked.connect(self._undo_page_move)
        edit_bar.addWidget(self.undo_layout_button)
        self.reset_layout_button = button("还原本页")
        self.reset_layout_button.clicked.connect(self._reset_page_moves)
        edit_bar.addWidget(self.reset_layout_button)
        self.layout_edit_bar.hide()
        layout.addWidget(self.layout_edit_bar)
        self.geometry_note = ElidedLabel("等待排版", "Hint")
        self.geometry_note.setContentsMargins(13, 0, 13, 7)
        layout.addWidget(self.geometry_note)
        return center

    def _controls_pane(self):
        inspector, layout = card()
        inspector.setMinimumWidth(260)
        layout.setContentsMargins(1, 4, 1, 1)
        tabs = QTabWidget()
        tabs.setObjectName("InspectorTabs")
        tabs.tabBar().setExpanding(True)
        tabs.tabBar().setDrawBase(False)
        layout.addWidget(tabs)

        self.settings_card = QWidget()
        settings_layout = QVBoxLayout(self.settings_card)
        settings_layout.setContentsMargins(12, 8, 12, 12)
        settings_layout.setSpacing(8)
        settings_layout.addWidget(label("纸面尺寸与方向", "SectionTitle"))
        settings_layout.addLayout(self._paper_controls())
        settings_layout.addWidget(label("行距与分页", "SectionTitle"))
        settings_layout.addLayout(self._line_controls())
        self.writable_note = label("", "WritableNote")
        self.writable_note.setWordWrap(True)
        self.writable_note.setToolTip("可写区域按原纸方向计算。格线为行框下沿，字形留白照常。")
        settings_layout.addWidget(self.writable_note)
        settings_layout.addWidget(label("字形与间距", "SectionTitle"))
        type_form = QFormLayout()
        type_form.setHorizontalSpacing(9)
        type_form.setVerticalSpacing(5)
        type_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.body_size = decimal(4.4, 1.4, 30)
        self.heading_size = decimal(6.4, 1.4, 40)
        self.letter_gap = decimal(0.25, 0, 8, step=.05)
        self.letter_gap.setDecimals(2)
        self.letter_gap.setValue(.25)
        self.naturalness = QSpinBox()
        self.naturalness.setRange(0, 100)
        self.naturalness.setSuffix(" %")
        self.naturalness.setValue(0)
        self.naturalness.setToolTip("每个字只施加少量旋转、缩放和位移；同一随机种子可复现。")
        self.seed = QSpinBox()
        self.seed.setRange(0, 999999)
        self.seed.setValue(42)
        self.font_preset = QComboBox()
        self.font_preset.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.font_preset.setMinimumContentsLength(6)
        for key, title in FONT_PRESETS:
            self.font_preset.addItem(title, key)
        for reference in self.font_library.entries():
            self.font_preset.addItem(reference.name, reference)
        self._label_font_versions()
        self.font_preset.setToolTip("选择用于排版的笔画字库。")
        self.font_preset.currentIndexChanged.connect(self._schedule)
        font_button = button("管理字库")
        menu = QMenu(font_button)
        menu.addAction("导入成品字库（保留版本）…", self._import_font)
        relink = menu.addAction("重新关联当前字库…", self._relink_font)
        menu.addSeparator()
        menu.addAction("从参考字文件学习风格…", self._build_from_file)
        menu.addAction("从手写样字学习风格…", self._learn_font)
        menu.addAction("从纸面样字学习…", self._learn_paper_font)
        menu.addSeparator()
        rebuild = menu.addAction("从当前字库的参考字重新学习风格（v6）", self._rebuild_font)
        edit_font = menu.addAction("补充训练参考，重新学习…", lambda: self._learn_font(existing=True))
        preview = menu.addAction("字库预览与文档缺字…", self._preview_font)
        export_font = menu.addAction("导出当前字库…", self._export_font)

        def update_font_menu():
            selected = isinstance(self.font_preset.currentData(), FontRef)
            for action in (relink, rebuild, edit_font, preview, export_font):
                action.setEnabled(selected)

        menu.aboutToShow.connect(update_font_menu)
        font_button.setMenu(menu)
        type_form.addRow("笔画字体", self.font_preset)
        type_form.addRow(font_button)
        for name, widget in (("正文字高", self.body_size), ("标题字高", self.heading_size),
                             ("字间距", self.letter_gap), ("自然笔迹", self.naturalness), ("随机种子", self.seed)):
            type_form.addRow(name, widget)
            widget.valueChanged.connect(self._schedule)
        settings_layout.addLayout(type_form)
        self.respect_sizes = QCheckBox("保留 Word 文档中的字号")
        self.respect_sizes.toggled.connect(self._schedule)
        settings_layout.addWidget(self.respect_sizes)
        settings_layout.addStretch(1)
        self._sync_paper_controls(self._layout_settings())

        equipment = self._equipment_pane()
        for pane, title in ((self.settings_card, "纸张与排版"), (equipment, "写字机")):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(pane)
            tabs.addTab(scroll, title)
        self._update_actions()
        return inspector

    def _paper_controls(self):
        self.paper_form = form = QFormLayout()
        form.setHorizontalSpacing(9)
        form.setVerticalSpacing(5)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.paper_preset = QComboBox()
        self.paper_preset.addItem("自定义")
        for name, geometry in PAPER_PRESETS:
            self.paper_preset.addItem(name, geometry)
        self.paper_preset.setToolTip("套用纸宽、纸高和行数模式。可继续手动修改。")
        self.paper_preset.activated.connect(self._apply_paper_preset)
        form.addRow("纸张预设", self.paper_preset)
        self.paper_width = decimal(150, 30, 1000, suffix="", step=5)
        self.paper_height = decimal(183, 30, 1000, suffix="", step=5)
        for control, name in ((self.paper_width, "纸宽"), (self.paper_height, "纸高")):
            control.setAccessibleName(f"{name}（毫米）")
            control.setToolTip(f"{name}（毫米）")
            control.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            control.setMinimumWidth(68)
            control.valueChanged.connect(self._paper_settings_changed)
        size_row = QHBoxLayout()
        size_row.setSpacing(4)
        size_row.addWidget(self.paper_width, 1)
        size_row.addWidget(label("×"))
        size_row.addWidget(self.paper_height, 1)
        form.addRow("尺寸 mm", size_row)
        self.rotation = QComboBox()
        for degrees, title in ((0, "0° · 正向"), (90, "90° · 顺时针"), (180, "180° · 倒转"), (270, "270° · 顺时针")):
            self.rotation.addItem(title, degrees)
        self.rotation.setToolTip("按纸张在机器上的摆放方向旋转文字和图形。")
        self.rotation.currentIndexChanged.connect(self._schedule)
        form.addRow("纸面旋转", self.rotation)
        self.start_corner = QComboBox()
        for name, corner in (("自动（随旋转）", "auto"), ("左上", "top_left"), ("右上", "top_right"),
                             ("右下", "bottom_right"), ("左下", "bottom_left")):
            self.start_corner.addItem(name, corner)
        self.start_corner.setToolTip("选择预览绿点所在的纸角。书写前将抬起的笔尖对准此角。")
        self.start_corner.currentIndexChanged.connect(self._schedule)
        form.addRow("起笔纸角", self.start_corner)
        self.margin_mode = QComboBox()
        self.margin_mode.addItems(("统一", "独立"))
        self.margin_mode.currentIndexChanged.connect(self._paper_settings_changed)
        form.addRow("页边距", self.margin_mode)
        self.margin = decimal(9, 0, 1000, step=1)
        self.margin.setToolTip("统一模式的四边边距，也是独立模式中选择「沿用」时的值。")
        self.margin.valueChanged.connect(self._paper_settings_changed)
        form.addRow("统一值", self.margin)
        self.margin_controls = {}
        self.side_margins = QWidget()
        sides = QGridLayout(self.side_margins)
        sides.setContentsMargins(0, 0, 0, 0)
        sides.setHorizontalSpacing(4)
        sides.setVerticalSpacing(5)
        for index, (direction, field) in enumerate(MARGIN_FIELDS):
            control = decimal(-.1, -.1, 1000, suffix="", step=.1)
            control.setSpecialValueText("沿用")
            control.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            control.setMinimumWidth(68)
            side_label = label(direction)
            side_label.setBuddy(control)
            control.setAccessibleName(f"{direction}边距（毫米）")
            control.valueChanged.connect(self._paper_settings_changed)
            row, column = divmod(index, 2)
            sides.addWidget(side_label, row, column * 2)
            sides.addWidget(control, row, column * 2 + 1)
            sides.setColumnStretch(column * 2 + 1, 1)
            self.margin_controls[field] = control
        form.addRow(self.side_margins)
        return form

    def _line_controls(self):
        self.line_form = form = QFormLayout()
        form.setHorizontalSpacing(9)
        form.setVerticalSpacing(5)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.line_mode = QComboBox()
        self.line_mode.addItems(("手动行间距", "固定每页行数"))
        self.line_mode.currentIndexChanged.connect(self._paper_settings_changed)
        form.addRow("行距方式", self.line_mode)
        self.lines_per_page = QSpinBox()
        self.lines_per_page.setRange(1, MAX_LINES_PER_PAGE)
        self.lines_per_page.setValue(25)
        self.lines_per_page.setToolTip("较高的标题、公式、图形和 Word 表格可以占用多格。")
        self.lines_per_page.valueChanged.connect(self._paper_settings_changed)
        form.addRow("每页行数", self.lines_per_page)
        self.line_gap = decimal(2.2, 0, 18)
        self.line_gap.valueChanged.connect(self._schedule)
        form.addRow("行间距", self.line_gap)
        return form

    def _apply_paper_preset(self, index):
        geometry = self.paper_preset.itemData(index)
        if geometry is None:
            self.paper_width.setFocus()
            self.paper_width.selectAll()
            return
        width, height, rows = geometry
        with (QSignalBlocker(self.paper_width), QSignalBlocker(self.paper_height),
              QSignalBlocker(self.line_mode), QSignalBlocker(self.lines_per_page)):
            self.paper_width.setValue(width)
            self.paper_height.setValue(height)
            self.line_mode.setCurrentIndex(int(rows > 0))
            if rows:
                self.lines_per_page.setValue(rows)
        self._paper_settings_changed()

    def _paper_settings_changed(self, _value=None):
        self._sync_paper_controls(self._layout_settings())
        self._schedule()

    def _sync_paper_controls(self, settings):
        geometry = (settings.width_mm, settings.height_mm, settings.lines_per_page)
        preset_index = next((index for index, (_, preset) in enumerate(PAPER_PRESETS, 1) if preset == geometry), 0)
        self.paper_preset.setCurrentIndex(preset_index)
        self.paper_form.setRowVisible(self.side_margins, self.margin_mode.currentIndex() == 1)
        for widget in self.margin_controls.values():
            widget.setToolTip(f"「沿用」取统一值 {settings.margin_mm:g} mm。")
        fixed_rows = settings.lines_per_page > 0
        self.line_form.setRowVisible(self.lines_per_page, fixed_rows)
        gap_label = self.line_form.labelForField(self.line_gap)
        gap_label.setText("单元格行距" if fixed_rows else "行间距")
        gap_hint = "只调整 Word 表格单元格内的段落和换行间距。" if fixed_rows else ""
        self.line_gap.setToolTip(gap_hint)
        gap_label.setToolTip(gap_hint)
        left, top, right, bottom = settings.margins_mm
        width = settings.width_mm - left - right
        height = settings.height_mm - top - bottom
        if width <= 0 or height <= 0:
            self.writable_note.setText("页边距过大，纸面没有可写区域。")
        else:
            note = f"可写区域 {width:.4g} × {height:.4g} mm"
            if settings.line_pitch_mm is not None:
                note += f"\n格距 {settings.line_pitch_mm:.4g} mm"
            self.writable_note.setText(note)

    def _equipment_pane(self):
        equipment = QWidget()
        equipment_layout = QVBoxLayout(equipment)
        equipment_layout.setContentsMargins(13, 8, 13, 12)
        equipment_layout.setSpacing(7)
        equipment_layout.addWidget(label("串口与速度", "SectionTitle"))
        equipment_form = QFormLayout()
        equipment_form.setHorizontalSpacing(9)
        equipment_form.setVerticalSpacing(5)
        equipment_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.ports = QComboBox()
        self.ports.setEditable(True)
        self.ports.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.ports.setMinimumContentsLength(6)
        self.ports.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.ports.setToolTip("仅列出 Windows 串口；打开和走笔需要显式操作。")
        self.ports.currentTextChanged.connect(self._mark_dirty)
        self.refresh_ports = button("刷新")
        self.refresh_ports.clicked.connect(self._ports)
        port_bar = QHBoxLayout()
        port_bar.addWidget(self.ports, 1)
        port_bar.addWidget(self.refresh_ports)
        equipment_form.addRow("串口", port_bar)
        self.feed = QSpinBox()
        self.feed.setRange(120, 8000)
        self.feed.setValue(4000)
        self.feed.setSingleStep(250)
        self.feed.setSuffix(" mm/min")
        self.feed.valueChanged.connect(self._mark_dirty)
        equipment_form.addRow("书写速度", self.feed)
        self.pen_lift = decimal(DEFAULT_PEN_LIFT_MM, 0, MAX_PEN_LIFT_MM, step=.1)
        self.pen_lift.setToolTip("笔尖移向下一笔时，在对齐时的高度上额外抬高的距离。")
        self.pen_lift.valueChanged.connect(self._mark_dirty)
        equipment_form.addRow("走笔抬高", self.pen_lift)
        equipment_layout.addLayout(equipment_form)
        self.inspect = button("读取状态")
        self.inspect.clicked.connect(self._inspect)
        equipment_layout.addWidget(self.inspect)
        equipment_layout.addSpacing(4)
        equipment_layout.addWidget(label("点动对齐", "SectionTitle"))
        self.jog_enable = QCheckBox("已抬笔，允许 1 mm 点动")
        self.jog_enable.toggled.connect(self._update_actions)
        equipment_layout.addWidget(self.jog_enable)
        jog_bar = QHBoxLayout()
        self.jog_buttons = []
        for arrow, direction, horizontal, vertical in (
            ("←", "左", -1, 0), ("↑", "上", 0, -1), ("↓", "下", 0, 1), ("→", "右", 1, 0),
        ):
            control = button(arrow, "JogButton")
            control.setAccessibleName(f"向{direction}点动 1 mm")
            control.setToolTip("点动 1 mm。上：远离你；下：朝向你。")
            control.clicked.connect(lambda checked=False, x=horizontal, y=vertical: self._jog(x, y))
            jog_bar.addWidget(control)
            self.jog_buttons.append(control)
        equipment_layout.addLayout(jog_bar)
        equipment_layout.addSpacing(4)
        equipment_layout.addWidget(label("书写任务", "SectionTitle"))
        commands = QHBoxLayout()
        self.run_button = button("写当前页", "Primary", icon=action_icon("play", "#ffffff"))
        self.run_button.clicked.connect(self._print)
        commands.addWidget(self.run_button, 1)
        self.rewrite_button = button("复写上次")
        self.rewrite_button.setToolTip("从起点重写本次运行月书时最近确认的书写任务。")
        self.rewrite_button.clicked.connect(self._rewrite)
        commands.addWidget(self.rewrite_button, 1)
        equipment_layout.addLayout(commands)
        self.pause_button = button("暂停")
        self.pause_button.clicked.connect(self._toggle_pause)
        self.stop_button = button("停止发送", "Danger", icon=action_icon("stop", "#9e3a2d"))
        self.stop_button.clicked.connect(self._stop)
        controls = QHBoxLayout()
        controls.addWidget(self.pause_button, 1)
        controls.addWidget(self.stop_button, 1)
        equipment_layout.addLayout(controls)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("书写指令发送进度")
        self.progress.setToolTip("串口接收进度。纸面实时笔迹请看预览下方的进度条。")
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        equipment_layout.addWidget(self.progress)
        self.motion_note = label("未连接。装笔、放纸后，将笔尖对准预览绿点对应的纸角。", "MotionNote")
        self.motion_note.setWordWrap(True)
        equipment_layout.addWidget(self.motion_note)
        equipment_layout.addWidget(label("定位与补写", "SectionTitle"))
        self.recovery = Recovery(self, equipment_layout, self.recovery_path)
        equipment_layout.addStretch(1)
        return equipment

    def _submit(self, kind: str, action: Callable) -> int:
        self.sequence += 1
        task = Task(self.sequence, kind, action)
        connections = Qt.ConnectionType.QueuedConnection
        task.signals.complete.connect(self._completed, connections)
        task.signals.failed.connect(self._failed, connections)
        task.signals.progress.connect(self._progress, connections)
        task.signals.phase.connect(self._plot_phase_changed, connections)
        task.signals.trace.connect(self._trace_received, connections)
        self.tasks[task.number] = task
        self.pool.start(task)
        return task.number

    def _set_project_title(self):
        name = self.project_path.stem if self.project_path else "未命名项目"
        changed = " • 未保存" if self.project_dirty else ""
        self.setWindowTitle(f"月书 · {name}{changed} | TW")

    def _mark_dirty(self, _value=None):
        if not self.project_dirty:
            self.project_dirty = True
            self._set_project_title()

    def _mark_saved(self):
        self.project_dirty = False
        self._set_project_title()

    def _current_project(self) -> ProjectState:
        return ProjectState(
            text=self.editor.toPlainText(), document=self.document, drawings=tuple(self.drawings),
            drawing_names=tuple(self.drawing_names), settings=self._layout_settings(),
            source_label=self.source_name.text(), page_index=self.page_index,
            device_port=self._config().port, feed_mm_min=self.feed.value(),
            pen_lift_mm=self.pen_lift.value(),
            font_ref=self._font_reference(),
            layout_moves=tuple(
                PageMove(page_index, key, item_index, offset)
                for (page_index, key), moves in sorted(self.layout_moves.items())
                for item_index, offset in sorted(moves.items())
            ),
        )

    def _save_project(self, *, save_as=False) -> bool:
        destination = self.project_path
        if save_as or destination is None:
            chosen, _ = QFileDialog.getSaveFileName(self, "保存月书项目", str(destination or "文稿.paperplot"), "月书项目 (*.paperplot)")
            if not chosen:
                return False
            destination = Path(chosen)
            if destination.suffix.casefold() != ".paperplot":
                destination = destination.with_name(destination.name + ".paperplot")
        try:
            save_project(destination, self._current_project())
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "无法保存项目", str(exc))
            return False
        self.project_path = destination
        self._mark_saved()
        self.footer.setText(f"项目已保存：{destination.name}")
        return True

    def _can_replace(self, prompt="替换当前文稿前，要保存修改吗？") -> bool:
        if not self.project_dirty:
            return True
        options = QMessageBox.StandardButton
        answer = QMessageBox.question(self, "项目尚未保存", prompt,
                                      options.Save | options.Discard | options.Cancel, options.Save)
        return answer == options.Discard or (answer == options.Save and self._save_project())

    def _open_project(self):
        chosen, _ = QFileDialog.getOpenFileName(self, "打开月书项目", "", "月书项目 (*.paperplot)")
        if chosen:
            self._open_project_path(Path(chosen))

    def _open_project_path(self, path):
        if not self._can_replace():
            return
        try:
            state = load_project(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "无法打开项目", str(exc))
            return
        self._restore_project(state, path)

    def open_path(self, path, *, startup=False):
        """Open an Explorer/command-line file using the normal import flows."""
        path = Path(path).absolute()
        if not path.is_file():
            QMessageBox.warning(self, "无法打开文件", f"文件不存在或无法访问。\n{path}")
            return
        if any(job is not None for job in (self.hardware_job, self.document_job, self.export_job)):
            QMessageBox.information(self, "月书正在处理任务", "请等待当前任务结束，再打开文件。")
            return
        suffix = path.suffix.casefold()
        if suffix == ".paperplot":
            self._open_project_path(path)
        elif suffix in (".docx", ".txt", ".md"):
            self._open_document_path(path)
        elif suffix in (".svg", ".mol"):
            if startup:
                self._new_text()
            if suffix == ".svg":
                self._import_svg_path(path)
            else:
                self._import_molecule_source(path, DEFAULT_SIZE_MM)
        elif suffix in (".twfont", ".gfont", ".psf", ".jsonl"):
            self._import_font_paths([path])
        else:
            QMessageBox.warning(self, "不支持的文件类型", f"月书无法直接打开 {path.name}。")

    def _restore_project(self, state: ProjectState, path: Path):
        self.project_path = path
        self.document = state.document
        self.layout_moves.clear()
        self.layout_undo.clear()
        for move in state.layout_moves:
            self.layout_moves.setdefault((move.page_index, move.page_key), {})[move.item_index] = move.offset_mm
        self.drag_layout_button.setChecked(False)
        self.drawings = list(state.drawings)
        self.drawing_names = list(state.drawing_names)
        self._refresh_drawings()
        self.editor.setPlainText(state.text)
        self.editor.setReadOnly(self.document is not None)
        self.convert.setVisible(self.document is not None)
        self.source_name.setText(state.source_label or path.name)
        settings = state.settings
        for widget, value in ((self.paper_width, settings.width_mm), (self.paper_height, settings.height_mm),
                              (self.margin, settings.margin_mm), (self.body_size, settings.body_size_mm),
                              (self.heading_size, settings.heading_size_mm), (self.line_gap, settings.line_gap_mm),
                              (self.letter_gap, settings.char_spacing_mm), (self.naturalness, round(settings.naturalness * 100)),
                              (self.seed, settings.seed), (self.feed, state.feed_mm_min), (self.pen_lift, state.pen_lift_mm)):
            widget.setValue(value)
        self.respect_sizes.setChecked(settings.respect_docx_sizes)
        self.rotation.setCurrentIndex(max(0, self.rotation.findData(settings.rotation)))
        self.start_corner.setCurrentIndex(max(0, self.start_corner.findData(settings.start_corner)))
        self._select_font(state.font_ref or settings.font_preset)
        independent_margins = False
        for field, widget in self.margin_controls.items():
            value = getattr(settings, field)
            independent_margins |= value is not None
            widget.setValue(widget.minimum() if value is None else value)
        self.margin_mode.setCurrentIndex(int(independent_margins))
        self.lines_per_page.setValue(settings.lines_per_page or 25)
        self.line_mode.setCurrentIndex(int(settings.lines_per_page > 0))
        self._sync_paper_controls(self._layout_settings())
        self.jog_enable.setChecked(False)
        self.ports.setCurrentText(state.device_port)
        self.page_index = state.page_index
        self.result = None
        self.preview_settings = None
        self._schedule()
        self._show_page()
        self._mark_saved()

    def _open(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入写字文档", "", "写字文档 (*.docx *.txt *.md);;所有文件 (*)")
        if path:
            self._open_document_path(Path(path))

    def _open_document_path(self, path):
        if self._can_replace():
            self.source_name.setText("读取中…")
            self.document_job = self._submit("import", lambda report: (path, read_document(path)))
            self._update_actions()

    def _new_text(self):
        if not self._can_replace():
            return
        self.project_path = None
        self.document = None
        self.layout_moves.clear()
        self.layout_undo.clear()
        self.drag_layout_button.setChecked(False)
        self.drawings.clear()
        self.drawing_names.clear()
        self._refresh_drawings()
        self.source_name.setText("新文稿 · 可直接编辑")
        self.editor.setReadOnly(False)
        self.convert.hide()
        self.editor.clear()
        self.page_index = 0
        self._schedule()
        self._mark_saved()

    def _convert_text(self):
        if self.document and any(block.table is not None or block.drawing is not None for block in self.document.blocks):
            if QMessageBox.question(self, "转换为纯文本", "纯文本不保留 Word 表格线和矢量图。如果要按原结构排版，请继续使用导入模式。仍要转换吗？",
                                   QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                   QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        self.document = None
        self.editor.setReadOnly(False)
        self.convert.hide()
        self.source_name.setText("已转换为可编辑文本")
        self._schedule()

    def _schedule(self):
        self._mark_dirty()
        self.generation += 1
        self.preview_dirty = True
        if hasattr(self, "run_button"):
            self._update_actions()
        self.timer.start()

    def _font_reference(self) -> FontRef | None:
        selection = self.font_preset.currentData()
        return selection if isinstance(selection, FontRef) else None

    def _label_font_versions(self):
        references = {index: self.font_preset.itemData(index) for index in range(len(FONT_PRESETS), self.font_preset.count())}
        for index, reference in references.items():
            edition = self.font_editions.get(reference.key)
            title = " · ".join(filter(None, (reference.name, edition, reference.key[:8])))
            self.font_preset.setItemText(index, title)
            self.font_preset.setItemData(index, f"{title}\n指纹 {reference.key}", Qt.ItemDataRole.ToolTipRole)

    def _select_font(self, selection: FontRef | str):
        if isinstance(selection, FontRef):
            index = next((index for index in range(self.font_preset.count())
                          if self.font_preset.itemData(index) == selection), -1)
            if index < 0:
                self.font_preset.addItem(selection.name, selection)
                index = self.font_preset.count() - 1
                self._label_font_versions()
        else:
            index = max(0, self.font_preset.findData(selection))
        if self.font_preset.currentIndex() == index:
            self._schedule()
        else:
            self.font_preset.setCurrentIndex(index)

    def _build_from_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择用于学习 v6 风格的参考字文件", "", FONT_FILE_FILTER)
        if path:
            self._generate_personal_font(Path(path))

    def _learn_paper_font(self):
        from .paper_dialog import collect_paper_references

        references = collect_paper_references(self)
        if references:
            try:
                source = make_font("我的纸面笔迹", references,
                                   notice="纸面照片提取的无序线段，仅用于学习书写风格。")
            except ValueError as error:
                QMessageBox.warning(self, "无法读取纸面参考字", str(error))
                return
            self._generate_personal_font(source)

    def _generate_personal_font(self, source):
        def generate(report):
            original = import_font(source) if isinstance(source, Path) else source
            font = learn_personal_font(original, progress=report)
            detail = f"训练参考 {len(font.sample_glyphs)} 字 · 可按需生成"
            return self.font_library.add(font), font_edition(font), detail

        self.document_job = self._submit("font_compose", generate)
        self.footer.setText("正在从参考字学习书写风格…")
        self._update_actions()

    def _import_font(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "导入成品字库（保留原版本与指纹）", "", FONT_FILE_FILTER)
        if not paths:
            return
        self._import_font_paths(paths)

    def _import_font_paths(self, paths):
        def load_fonts(report):
            references, failures = [], []
            for filename in paths:
                path = Path(filename)
                try:
                    font = import_font(path)
                    references.append((self.font_library.add(font), font_edition(font)))
                except (OSError, ValueError) as error:
                    failures.append(f"{path.name}\n{error}")
            return references, failures

        self.document_job = self._submit("font_import", load_fonts)
        self.footer.setText(f"正在导入 {len(paths)} 套字库…")
        self._update_actions()

    def _relink_font(self):
        expected = self._font_reference()
        if expected is None:
            return
        filename, _ = QFileDialog.getOpenFileName(self, f"重新关联「{expected.name}」", "", FONT_FILE_FILTER)
        if not filename:
            return

        def match_font(report):
            font = import_font(Path(filename))
            if font.ref.key != expected.key:
                raise ValueError(f"所选文件与「{expected.name}」的笔画版本不同。请选择原字库文件。")
            self.font_library.add(font)

        self.document_job = self._submit("font_relink", match_font)
        self.footer.setText("正在核对项目字库版本…")
        self._update_actions()

    def _finish_font_import(self, references, failures):
        distinct = dict(references)
        self.font_editions.update((ref.key, edition) for ref, edition in distinct.items())
        if distinct:
            known = {self.font_preset.itemData(index) for index in range(self.font_preset.count())}
            for reference in distinct:
                if reference not in known:
                    self.font_preset.addItem(reference.name, reference)
            self._label_font_versions()
            first = next(iter(distinct))
            self._select_font(first)
            self.footer.setText(f"已导入 {len(distinct)} 套成品字库，已选中「{first.name}」 · {distinct[first]}")
        if failures:
            message = f"已导入 {len(distinct)} 套字库，另有 {len(failures)} 个文件无法导入。"
            self.footer.setText(message)
            dialog = QMessageBox(QMessageBox.Icon.Warning, "字库导入结果", message, QMessageBox.StandardButton.Ok, self)
            dialog.setDetailedText("\n\n".join(failures))
            dialog.exec()

    def _chosen_font(self):
        reference = self._font_reference()
        if reference is not None:
            try:
                return self.font_library.load(reference)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "无法打开字库", str(error))
        return None

    def _font_document_text(self):
        document = self.document or parse_text(self.editor.toPlainText())

        def text_spans(blocks):
            for block in blocks:
                if block.table:
                    for cell in block.table.cells:
                        yield from text_spans(cell.blocks)
                else:
                    yield from (span.text for span in block.spans if not span.formula)

        return "\n".join(text_spans(document.blocks))

    def _learn_font(self, *, existing=False, start_character="", missing_characters=()):
        font = self._chosen_font() if existing else None
        if existing and font is None:
            return
        drafts = self.font_library.directory.parent / "handwriting-drafts"
        dialog = HandwritingDialog(self, font, document_text=self._font_document_text(), drafts_path=drafts,
                                   start_character=start_character, missing_characters=missing_characters)
        if dialog.exec():
            self._generate_personal_font(dialog.reference_font)

    def _rebuild_font(self):
        font = self._chosen_font()
        if font is not None:
            self._generate_personal_font(font)

    def _preview_font(self):
        font = self._chosen_font()
        if font is not None:
            dialog = FontPreviewDialog(self, font, self._font_document_text())
            if dialog.exec() and dialog.rewrite_char:
                missing = dialog.missing_characters if dialog.rewrite_char in dialog.missing_characters else ()
                self._learn_font(existing=True, start_character=dialog.rewrite_char, missing_characters=missing)

    def _export_font(self):
        font = self._chosen_font()
        if font is None:
            return
        reference = self._font_reference()
        path, _ = QFileDialog.getSaveFileName(self, "导出笔画字库", f"{reference.name}.twfont", "月书字库 (*.twfont)")
        if path:
            destination = Path(path)
            if destination.suffix.casefold() != ".twfont":
                destination = destination.with_name(destination.name + ".twfont")
            try:
                save_font(destination, font)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "字库导出失败", str(error))
            else:
                self.footer.setText(f"已导出字库「{font.name}」。")

    def _layout_settings(self):
        independent = self.margin_mode.currentIndex() == 1
        margins = {
            field: widget.value() if independent and widget.value() >= 0 else None
            for field, widget in self.margin_controls.items()
        }
        return LayoutSettings(
            width_mm=self.paper_width.value(), height_mm=self.paper_height.value(), margin_mm=self.margin.value(),
            body_size_mm=self.body_size.value(), heading_size_mm=self.heading_size.value(), line_gap_mm=self.line_gap.value(),
            respect_docx_sizes=self.respect_sizes.isChecked(), naturalness=self.naturalness.value() / 100,
            seed=self.seed.value(), char_spacing_mm=self.letter_gap.value(),
            rotation=self.rotation.currentData(), font_preset=self.font_preset.currentData() if not self._font_reference() else "standard",
            lines_per_page=self.lines_per_page.value() if self.line_mode.currentIndex() == 1 else 0,
            start_corner=self.start_corner.currentData(),
            **margins,
        )

    def _layout(self):
        if self.layout_pending:
            self.timer.start()
            return
        settings = self._layout_settings()
        font_reference = self._font_reference()
        source = self.document
        text = self.editor.toPlainText()
        drawings = tuple(Block(drawing=drawing) for drawing in self.drawings)
        self.layout_pending = True
        self.layout_generation = self.generation
        self.footer.setText("正在排版并生成单线笔画…")

        def arrange(report):
            document = source if source is not None else parse_text(text)
            combined = DocumentInput(document.blocks + drawings, document.warnings)
            edition = None
            if font_reference is None:
                provider = lambda char: glyph(char, settings.font_preset)
            else:
                font = self.font_library.load(font_reference)
                edition = font_edition(font)
                provider = font.layout_glyph
            result = layout_document(combined, settings, provider)
            return settings, result, tuple(page_layout_key(page) for page in result.pages), edition

        self._submit("layout", arrange)

    @Slot(int, str, object)
    def _completed(self, number, kind, value):
        self.tasks.pop(number, None)
        if kind == "import":
            self.document_job = None
            self.project_path = None
            self.layout_moves.clear()
            self.layout_undo.clear()
            self.drag_layout_button.setChecked(False)
            path, self.document = value
            self.drawings.clear()
            self.drawing_names.clear()
            self._refresh_drawings()
            self.source_name.setText(path.name)
            self.editor.setPlainText(document_summary_text(self.document))
            self.editor.setReadOnly(True)
            self.convert.show()
            self.page_index = 0
            self._schedule()
        elif kind == "svg":
            self.document_job = None
            path, imported = value
            self._accept_svg(path, imported)
        elif kind == "molecule":
            self.document_job = None
            drawing, name = value
            self._append_drawing(drawing, name)
        elif kind == "font_compose":
            self.document_job = None
            reference, edition, detail = value
            self.font_editions[reference.key] = edition
            self._select_font(reference)
            self.footer.setText(f"已生成「{reference.name}」 · {edition} · {detail}")
        elif kind == "font_import":
            self.document_job = None
            self._finish_font_import(*value)
        elif kind == "font_relink":
            self.document_job = None
            was_dirty = self.project_dirty
            self._schedule()
            if not was_dirty:
                self._mark_saved()
        elif kind == "export":
            self.export_job = None
            destination = value[0].parent if value else ""
            self.footer.setText(f"已导出 {len(value)} 页到 {destination}。没有发送运动指令。")
        elif kind == "layout":
            self.layout_pending = False
            if self.layout_generation != self.generation:
                self.timer.start()
                return
            self.preview_settings, automatic, self.page_keys, edition = value
            if edition and self._font_reference().key not in self.font_editions:
                self.font_editions[self._font_reference().key] = edition
                self._label_font_versions()
            self.base_pages = automatic.pages
            self.result = self._arranged_pages(automatic)
            self.preview_dirty = False
            self.page_index = min(self.page_index, max(0, len(self.result.pages) - 1))
            self._show_page()
            self._warnings(self.result.warnings)
        elif kind in {"inspect", "jog"}:
            self.hardware_job = None
            self.hardware_kind = ""
            self.status_badge.setText(f"控制器 · {value.state}")
            height = f"，工作 Z={value.wpos[2]:.3f} mm" if value.wpos and len(value.wpos) > 2 else ""
            self.motion_note.setText(f"{'点动完成。' if kind == 'jog' else ''}控制器报告 {value.state}{height}。串口已关闭。")
        elif kind in {"home", "seek", "break", "align"}:
            self._clear_hardware_job()
            self.recovery.positioned(kind, value)
        elif kind == "print":
            partial = self.timeline.limit < self.timeline.count
            self.recovery.finish(value)
            self._clear_hardware_job()
            self.status_badge.setText("补写已完成" if partial else "本页已完成")
            self.progress.setValue(100)
            self.motion_note.setText("已回到起点。可复位后拖动进度条补写，或换纸对齐下一页。")
            self.footer.setText("书写已完成，串口已释放。请检查实际笔迹。")
        self._update_actions()

    @Slot(int, str, str)
    def _failed(self, number, kind, detail):
        self.tasks.pop(number, None)
        if kind == "layout":
            self.layout_pending = False
            if self.layout_generation != self.generation:
                self.timer.start()
                return
            self.result = None
            self.preview_settings = None
            self._show_page()
            self.geometry_note.setText("排版失败")
            self.footer.setText(detail)
            self.footer.setToolTip(detail)
        elif kind in {"import", "svg", "molecule", "font_compose", "font_import", "font_relink"}:
            self.document_job = None
            if kind == "import":
                self.source_name.setText("导入失败")
            self.footer.setText(detail)
            title = {"molecule": "化学结构未导入", "font_compose": "手写字库未生成", "font_relink": "字库未关联"}.get(kind, "导入失败")
            QMessageBox.warning(self, title, detail)
        elif kind == "export":
            self.export_job = None
            QMessageBox.warning(self, "导出未完成", detail)
        else:
            motion = self.hardware_kind in {"jog", "print", "home", "break", "seek"}
            if self.hardware_kind == "print":
                self.recovery.finish()
            self.recovery.disarm()
            stopping = self.cancel is not None and self.cancel.is_set()
            self._clear_hardware_job()
            self.footer.setText(detail)
            if kind == "stopped":
                self.status_badge.setText("已停止 · 设备空闲")
                self.motion_note.setText("队列已清空。可回到中断点或复位补写。重新书写整页前请先对准起点和抬笔高度。")
                self.footer.setText("控制器已空闲，串口已释放。")
            elif kind == "cancelled":
                self.status_badge.setText("书写已中止")
                self.motion_note.setText("本次书写在发送笔画前已取消。")
            else:
                self.status_badge.setText("设备未就绪")
                hint = device_error_text(detail)
                self.motion_note.setText(hint)
                title = {"inspect": "读取设备状态失败", "jog": "点动失败", "print": "书写未完成"}.get(kind, "设备操作失败")
                if stopping:
                    title = "停止状态未确认"
                dialog = QMessageBox(QMessageBox.Icon.Warning, title, hint, QMessageBox.StandardButton.Ok, self)
                if motion and "Do not resume queued motion." in detail:
                    dialog.setInformativeText("本次发送已结束。请先在机器端清除旧任务的排队指令，再重新启动书写。")
                dialog.setDetailedText(detail)
                dialog.exec()
        self._update_actions()

    def _clear_hardware_job(self):
        self.hardware_job = None
        self.hardware_kind = ""
        self.cancel = self.pause = None
        self.plot_phase = ""
        if self.recovery.page is not self._page() and self.recovery.job is None:
            self._show_page()

    def _warnings(self, warnings):
        if not warnings:
            self.footer.setText("预览就绪。书写将使用与预览相同的笔画坐标。")
            self.footer.setToolTip("")
            return
        self.footer.setText(f"有 {len(warnings)} 项排版提示 · 将鼠标移到这里查看：{warnings[0]}")
        self.footer.setToolTip("\n".join(warnings))

    def _page(self) -> Page | None:
        if self.result and self.result.pages:
            return self.result.pages[self.page_index]
        return None

    def _arranged_pages(self, automatic: LayoutResult) -> LayoutResult:
        if not self.layout_moves:
            return automatic
        pending = {scope: len(moves) for scope, moves in self.layout_moves.items()}
        pages = []
        for index, (key, page) in enumerate(zip(self.page_keys, automatic.pages, strict=True)):
            scope = (index, key)
            saved = self.layout_moves.get(scope, {})
            moves = {item: offset for item, offset in saved.items() if item < len(page.items)}
            if saved and len(saved) == len(moves):
                pending.pop(scope)
            elif moves:
                pending[scope] -= len(moves)
            pages.append(move_page_items(page, moves) if moves else page)
        warning = ()
        if pending:
            affected = sorted({index + 1 for index, _ in pending})
            page_names = "、".join(map(str, affected[:5])) + (" 等" if len(affected) > 5 else "")
            warning = (f"原第 {page_names} 页的 {sum(pending.values())} 处拖动暂未套用。"
                       "这些位置随项目保存，恢复对应的原排版后可取回。",)
        return replace(automatic, pages=tuple(pages), warnings=warning + automatic.warnings)

    def _layout_edit_scope(self):
        if (self.preview_dirty or self.document_job is not None or self.hardware_job is not None
                or not self.result or not self.result.pages[self.page_index].items):
            return None
        return self.page_index, self.page_keys[self.page_index]

    @Slot(int, float, float)
    def _move_page_item(self, item, dx, dy):
        scope = self._layout_edit_scope()
        if scope is None or not self.drag_layout_button.isChecked():
            return
        original = self.base_pages[scope[0]]
        if not 0 <= item < len(original.items):
            return
        previous = self.layout_moves.get(scope, {})
        x, y = limit_page_item_delta(original, item, *previous.get(item, (0, 0)))
        offset = limit_page_item_delta(original, item, x + dx, y + dy)
        if offset == (x, y):
            return
        moves = previous.copy()
        if offset == (0, 0):
            moves.pop(item, None)
        else:
            moves[item] = offset
        self._set_page_moves(scope, moves)

    def _set_page_moves(self, scope, moves, *, remember=True):
        if remember:
            history = self.layout_undo.setdefault(scope, [])
            history.append(self.layout_moves.get(scope, {}).copy())
            if len(history) > 50:
                del history[0]
        if moves:
            self.layout_moves[scope] = moves
        else:
            self.layout_moves.pop(scope, None)
        index = scope[0]
        pages = list(self.result.pages)
        original = self.base_pages[index]
        offsets = {item: offset for item, offset in moves.items() if item < len(original.items)}
        pages[index] = move_page_items(original, offsets) if offsets else original
        self.result = replace(self.result, pages=tuple(pages))
        self._mark_dirty()
        self._show_page()

    def _undo_page_move(self):
        scope = self._layout_edit_scope()
        if scope is not None and self.layout_undo.get(scope):
            self._set_page_moves(scope, self.layout_undo[scope].pop(), remember=False)

    def _reset_page_moves(self):
        scope = self._layout_edit_scope()
        if scope is not None and self.layout_moves.get(scope):
            self._set_page_moves(scope, {})

    def _show_page(self, *, preserve_view=True):
        page = self._page()
        settings = self.preview_settings
        self.line_grid.setEnabled(page is not None and settings is not None and settings.line_pitch_mm is not None)
        if self.recovery.job and self.recovery.job.page is not page:
            page, settings = self.recovery.job.page, None
        self.view.show_page(
            page, settings, guides=self.guides.isChecked(), grid=self.line_grid.isChecked(),
            travel=self.show_travel.isChecked(), preserve_view=preserve_view,
        )
        count = len(self.result.pages) if self.result else 0
        self.page_badge.setText(f"{self.page_index + 1} / {count}" if count else "— / —")
        note = f"{page.width_mm:g} × {page.height_mm:g} mm  ·  {len(page.strokes)} 笔  ·  起笔：{page_corner(page)}" if page else "没有可预览页面"
        if page:
            positions = self.layout_moves.get((self.page_index, self.page_keys[self.page_index]), {}) if self.page_keys else {}
            adjusted = sum(item < len(page.items) for item in positions)
            if adjusted:
                note += f"  ·  已调整 {adjusted} 处"
        self.geometry_note.setText(note)
        self._update_actions()
        if self.timeline.live or self.timeline.linked or (self.timeline.cursor and not self.drag_layout_button.isChecked()):
            self.timeline.show_cursor(self.timeline.cursor)

    def _navigate(self, direction):
        if self.result and 0 <= self.page_index + direction < len(self.result.pages):
            self.page_index += direction
            self._show_page(preserve_view=False)

    def _update_actions(self):
        busy = self.hardware_job is not None or self.document_job is not None
        self.update_action.setEnabled(not busy and self.export_job is None)
        self._refresh_update_notice()
        count = len(self.result.pages) if self.result else 0
        ready = bool(count and self._page().strokes and not self.preview_dirty)
        edit_scope = self._layout_edit_scope()
        editing = edit_scope is not None and self.drag_layout_button.isChecked()
        self.drag_layout_button.setEnabled(edit_scope is not None)
        self.layout_edit_bar.setVisible(editing)
        self.view.set_layout_editing(editing)
        self.undo_layout_button.setEnabled(editing and bool(self.layout_undo.get(edit_scope)))
        self.reset_layout_button.setEnabled(editing and bool(self.layout_moves.get(edit_scope)))
        self.run_button.setEnabled(ready and not busy)
        self.top_write.setEnabled(ready and not busy)
        self.top_write.setVisible(self.cancel is None)
        self.rewrite_button.setEnabled(not busy and self.last_plot is not None)
        self.inspect.setEnabled(not busy)
        can_stop = self.cancel is not None and not self.cancel.is_set()
        can_pause = can_stop and self.plot_phase in {"running", "paused"}
        self.top_pause.setVisible(self.hardware_kind == "print")
        for control in (self.pause_button, self.top_pause):
            control.setText("继续" if self.plot_phase in {"paused", "resuming"} else "暂停")
            control.setEnabled(can_pause)
        self.stop_button.setEnabled(can_stop)
        self.top_stop.setVisible(self.cancel is not None)
        self.top_stop.setEnabled(can_stop)
        self.ports.setEnabled(not busy)
        self.refresh_ports.setEnabled(not busy)
        self.feed.setEnabled(not busy)
        self.pen_lift.setEnabled(not busy)
        self.jog_enable.setEnabled(not busy)
        for control in self.jog_buttons:
            control.setEnabled(not busy and self.jog_enable.isChecked())
        self.prev_page.setEnabled(self.page_index > 0 and not busy)
        self.next_page.setEnabled(self.page_index + 1 < count and not busy)
        self.export_button.setEnabled(ready)
        for action in (self.open_project_action, self.save_project_action, self.save_as_action,
                       self.open_document_action, self.open_svg_action):
            action.setEnabled(not busy)
        self.batch_svg.setEnabled(bool(count and not self.preview_dirty and self.export_job is None))
        self.batch_gcode.setEnabled(bool(count and not self.preview_dirty and self.export_job is None and not busy))
        self.left.setEnabled(not busy)
        self.settings_card.setEnabled(not busy)
        self.recovery.update()
        if self.timeline.linked:
            self.run_button.setEnabled(False)
            self.top_write.setEnabled(False)
            self.rewrite_button.setEnabled(False)

    def _export(self):
        page = self._page()
        path, _ = QFileDialog.getSaveFileName(self, "保存当前页笔画", f"第{self.page_index + 1}页.svg", "SVG (*.svg)")
        if path and page:
            try:
                export_svg(page, Path(path))
            except OSError as exc:
                QMessageBox.warning(self, "无法保存", str(exc))

    def _export_all(self, kind):
        if not self.result or self.preview_dirty or self.export_job is not None:
            return
        if kind == "gcode" and self.result.warnings and not self._approve_layout_warnings():
            return
        folder = QFileDialog.getExistingDirectory(self, f"选择 {kind.upper()} 导出目录（不覆盖现有页面文件）")
        if folder:
            pages, config = self.result.pages, self._config()
            self.export_job = self._submit("export", lambda report: export_pages(pages, Path(folder), kind, config=config))
            self.footer.setText(f"正在离线导出 {len(pages)} 页…")
            self._update_actions()

    def _append_drawing(self, drawing, name="手绘图形"):
        self.drawings.append(drawing)
        self.drawing_names.append(name)
        self._refresh_drawings(len(self.drawings) - 1)
        self._schedule()

    def _remove_drawing(self):
        index = self.drawing_list.currentRow()
        if 0 <= index < len(self.drawings):
            self.drawings.pop(index)
            self.drawing_names.pop(index)
            self._refresh_drawings(min(index, len(self.drawings) - 1))
            self._schedule()

    def _drawing_actions(self, _row=None):
        index = self.drawing_list.currentRow()
        selected = 0 <= index < len(self.drawings)
        self.edit_drawing.setEnabled(selected)
        self.export_drawing_action.setEnabled(selected)
        self.remove_drawing.setEnabled(selected)
        self.up_drawing.setEnabled(selected and index > 0)
        self.down_drawing.setEnabled(selected and index < len(self.drawings) - 1)

    def _refresh_drawings(self, select=-1):
        self.drawing_list.clear()
        for name, drawing in zip(self.drawing_names, self.drawings):
            self.drawing_list.addItem(f"{name} · {drawing.width_mm:.1f} × {drawing.height_mm:.1f} mm")
        self.drawing_list.setCurrentRow(select)
        self._drawing_actions()

    def _move_drawing(self, offset):
        index = self.drawing_list.currentRow()
        target = index + offset
        if 0 <= index < len(self.drawings) and 0 <= target < len(self.drawings):
            self.drawings[target], self.drawings[index] = self.drawings[index], self.drawings[target]
            self.drawing_names[target], self.drawing_names[index] = self.drawing_names[index], self.drawing_names[target]
            self._refresh_drawings(target)
            self._schedule()

    def _vector_editor(self):
        dialog = VectorEditorDialog(self)
        if dialog.exec():
            self._append_drawing(dialog.drawing(), "矢量图形")

    def _edit_drawing(self):
        index = self.drawing_list.currentRow()
        if 0 <= index < len(self.drawings):
            dialog = VectorEditorDialog(self, initial=self.drawings[index])
            if dialog.exec():
                self.drawings[index] = dialog.drawing()
                self._refresh_drawings(index)
                self._schedule()

    def _export_drawing(self):
        index = self.drawing_list.currentRow()
        if not 0 <= index < len(self.drawings):
            return
        drawing = self.drawings[index]
        path, _ = QFileDialog.getSaveFileName(self, "导出所选图形", "图形.svg", "SVG (*.svg)")
        if path:
            try:
                export_svg(Page(max(.1, drawing.width_mm), max(.1, drawing.height_mm), drawing.strokes), Path(path))
            except OSError as error:
                QMessageBox.warning(self, "无法保存", str(error))
            else:
                self.footer.setText("已导出图形 SVG，可在 Word 中作为图片插入。")

    def _import_svg(self):
        chosen, _ = QFileDialog.getOpenFileName(self, "导入 SVG 矢量图", "", "SVG (*.svg)")
        if not chosen:
            return
        self._import_svg_path(Path(chosen))

    def _import_svg_path(self, path):
        self.document_job = self._submit("svg", lambda report: (path, import_svg(path)))
        self.footer.setText("正在提取 SVG 笔画…")
        self._update_actions()

    def _accept_svg(self, path, imported):
        if imported.warnings:
            message = "部分 SVG 元素或属性未转换为笔画，仍要导入吗？\n\n" + "\n".join(imported.warnings[:8])
            if QMessageBox.question(self, "SVG 导入提示", message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                self.footer.setText("已取消 SVG 导入。")
                return
        self._append_drawing(imported.shape, path.stem)

    def _chemical_structure(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("插入化学结构")
        dialog.resize(430, 210)
        layout = QVBoxLayout(dialog)
        inputs = QTabWidget()
        layout.addWidget(inputs)

        text_page = QWidget()
        text_form = QFormLayout(text_page)
        smiles = QLineEdit()
        smiles.setPlaceholderText("例如 CC(=O)O")
        text_form.addRow("分子 SMILES", smiles)
        inputs.addTab(text_page, "SMILES")

        mol_page = QWidget()
        mol_form = QFormLayout(mol_page)
        mol_file = QLineEdit()
        mol_file.setReadOnly(True)
        browse = button("选择文件…")
        file_row = QHBoxLayout()
        file_row.addWidget(mol_file, 1)
        file_row.addWidget(browse)
        mol_form.addRow("MOL 文件", file_row)
        mol_form.addRow(label("支持 ChemDraw 等工具导出的单分子 MOL。", "Hint"))
        inputs.addTab(mol_page, "MOL 文件")

        def select_mol():
            chosen, _ = QFileDialog.getOpenFileName(dialog, "导入分子", "", "MOL 结构 (*.mol)")
            if chosen:
                mol_file.setText(chosen)

        browse.clicked.connect(select_mol)
        form = QFormLayout()
        size = decimal(DEFAULT_SIZE_MM, MIN_SIZE_MM, MAX_SIZE_MM, step=1)
        form.addRow("结构图最长边", size)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        accept = buttons.button(QDialogButtonBox.StandardButton.Ok)
        accept.setText("加入文稿")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")

        def update_accept(_value=None):
            current = smiles if inputs.currentIndex() == 0 else mol_file
            accept.setEnabled(bool(current.text().strip()))

        inputs.currentChanged.connect(update_accept)
        smiles.textChanged.connect(update_accept)
        mol_file.textChanged.connect(update_accept)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        update_accept()
        smiles.setFocus()
        if not dialog.exec():
            return

        source = smiles.text().strip() if inputs.currentIndex() == 0 else Path(mol_file.text())
        self._import_molecule_source(source, size.value())

    def _import_molecule_source(self, source, longest_edge):
        name = source.stem if isinstance(source, Path) else f"结构图 · {source[:28]}"
        self.document_job = self._submit("molecule", lambda report: (molecule_shape(source, longest_edge), name))
        self.footer.setText("正在生成化学结构笔画…")
        self._update_actions()

    def _basic_shape(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("插入基础图形")
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        shape = QComboBox()
        for title, kind in (("线段", "line"), ("矩形", "rectangle"), ("椭圆", "ellipse"), ("三角形", "triangle")):
            shape.addItem(title, kind)
        width, height = decimal(45, 2, 180), decimal(24, 2, 180)
        form.addRow("图形", shape)
        form.addRow("成品宽", width)
        form.addRow("成品高", height)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec():
            try:
                self._append_drawing(shape_paths(shape.currentData(), width.value(), height.value()), shape.currentText())
            except ValueError as exc:
                QMessageBox.warning(self, "无法插图", str(exc))

    def _sketch(self):
        dialog = SketchDialog(self)
        if dialog.exec():
            self._append_drawing(dialog.drawing())

    def _ports(self):
        wanted = self.ports.currentText().split(" — ", 1)[0] or "COM7"
        with QSignalBlocker(self.ports):
            self.ports.clear()
            for device, description in list_ports():
                self.ports.addItem(device, device)
                self.ports.setItemData(self.ports.count() - 1, description, Qt.ItemDataRole.ToolTipRole)
            match = self.ports.findData(wanted)
            if match >= 0:
                self.ports.setCurrentIndex(match)
            else:
                self.ports.setEditText(wanted)

    def _config(self) -> GrblConfig:
        return GrblConfig(
            port=self.ports.currentText().split(" — ", 1)[0].strip(),
            feed_mm_min=self.feed.value(), pen_lift_mm=self.pen_lift.value(),
        )

    def _inspect(self):
        config = self._config()
        self.hardware_kind = "inspect"
        self.hardware_job = self._submit("inspect", lambda report: query_controller(config))
        self.motion_note.setText("正在读取控制器状态，不发送运动指令。")
        self._update_actions()

    def _jog(self, horizontal, vertical):
        if not self.jog_enable.isChecked() or self.hardware_job is not None:
            return
        config = GrblConfig(port=self._config().port, feed_mm_min=240)
        self.recovery.disarm()
        self.hardware_kind = "jog"
        self.hardware_job = self._submit("jog", lambda report: jog_xy(config, horizontal, vertical, confirmed=True))
        self.motion_note.setText("正在点动 1 mm…")
        self._update_actions()

    def _print(self):
        if self.hardware_job is not None or self.document_job is not None:
            return
        page = self._page()
        if not page or not page.strokes or self.preview_dirty:
            return
        if self.result.warnings and not self._approve_layout_warnings():
            return
        self._start_plot(PlotJob(page, self.page_index + 1, self._config(), self.preview_settings.rotation))

    def _rewrite(self):
        if self.last_plot is not None and self.hardware_job is None and self.document_job is None:
            self._start_plot(self.last_plot, repeat=True)

    def _start_plot(self, job: PlotJob, *, repeat: bool = False):
        page, config = job.page, job.config
        travel = page_travel(page)
        if travel.left + travel.right > config.travel_x_mm or travel.away + travel.toward > config.travel_y_mm:
            QMessageBox.warning(self, "超出已配置行程", "请缩小纸张、调整排版或缩短本页范围。软件不会把超程路径发送到机器。")
            return
        clearance = "、".join(f"{direction}至少 {distance:.1f} mm" for direction, distance in (
            ("向左", travel.left), ("向右", travel.right), ("远离你", travel.away), ("朝你", travel.toward),
        ) if distance > 0)
        vertical_clearance = f"笔尖向上须留出 {config.pen_lift_mm:.1f} mm 走笔空间。" if config.pen_lift_mm else ""
        action = "从起点复写上次任务的" if repeat else "书写"
        confirm = QMessageBox.question(
            self, "确认复写" if repeat else "确认本页书写",
            f"将在 {config.port} {action}第 {job.page_number} 页，共 {len(page.strokes)} 笔。\n\n"
            f"纸面方向为 {job.rotation}°。请按预览摆放纸张，把抬起的笔尖对准绿点所示的纸张{page_corner(page)}角。\n"
            f"软件会以当前笔尖位置作为起点。固定纸张，并确认{clearance}的实际行程内无障碍。"
            f"{vertical_clearance}\n\n"
            "本机无硬限位保护。出问题请使用机器的停止控制或断电。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self._launch_plot(job)

    def _resume_plot(self, sample):
        job = PlotJob(self._page(), self.page_index+1, self._config(), self.preview_settings.rotation)
        self._launch_plot(job, sample)

    def _launch_plot(self, job, resume=None):
        page, config = job.page, job.config
        self.drag_layout_button.setChecked(False)
        self.recovery.begin(job, resume)
        context = get_context("spawn")
        cancel, pause = context.Event(), context.Event()
        self.cancel, self.pause = cancel, pause
        self.last_plot = job
        self.plot_phase = ""
        self.hardware_kind = "print"
        self.hardware_job = self._submit("print", lambda report, phase, trace: stream_page(
            page, config, confirmed=True, cancel=cancel, pause=pause, on_progress=report, on_phase=phase,
            on_trace=trace, resume=resume))
        if self._page() is not page:
            self._show_page()
        self.status_badge.setText("设备检查中")
        self.motion_note.setText("正在读取控制器状态和本次书写起点…")
        self.progress.setValue(0)
        self._update_actions()

    def _approve_layout_warnings(self):
        message = "发现排版提示。请先确认没有缺字、未支持的公式或被忽略的内容。\n\n" + "\n".join(self.result.warnings[:5])
        return QMessageBox.question(self, "确认预览提示", message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    @Slot(int, object)
    def _trace_received(self, number, sample):
        if number == self.hardware_job and self.hardware_kind == "print":
            self.recovery.observe(sample)

    @Slot(int, int, int)
    def _progress(self, number, accepted, total):
        task = self.tasks.get(number)
        if number == self.document_job and task is not None and task.kind == "font_compose":
            self.footer.setText(f"正在生成字库 · {accepted:,} / {total:,}")
            return
        if number != self.hardware_job or not total or self.cancel is None:
            return
        self.progress.setValue(round(100 * accepted / total))
        if self.plot_phase == "running" and not self.cancel.is_set():
            self.motion_note.setText(f"控制器已接收 {accepted} / {total} 条指令。")

    @Slot(int, str)
    def _plot_phase_changed(self, number: int, phase: PlotPhase):
        if number != self.hardware_job or self.cancel is None or self.cancel.is_set():
            return
        if phase == "running":
            self.status_badge.setText("正在书写")
            self.motion_note.setText("正在执行本页书写指令。")
        elif phase == "parked":
            self.status_badge.setText("已暂停")
            self.motion_note.setText("笔已抬起。请保持纸张和笔架位置，继续时将核对坐标。")
            phase = "paused"
        elif phase == "paused":
            self.status_badge.setText("已暂停")
            self.motion_note.setText("已在当前轨迹上停稳，笔尖可能贴着纸面。请保持纸张和笔架位置。")
        self.plot_phase = phase
        if phase == "paused":
            self.timeline.follow(self.timeline.target, animate=False)
        self._update_actions()

    def _toggle_pause(self):
        if self.pause is None or self.cancel is None or self.cancel.is_set():
            return
        if self.plot_phase == "running":
            self.pause.set()
            self.plot_phase = "pausing"
            self.status_badge.setText("正在暂停")
            self.motion_note.setText("等待抬笔或控制器减速停稳。需要中止任务时请点停止发送。")
        elif self.plot_phase == "paused":
            self.pause.clear()
            self.plot_phase = "resuming"
            self.status_badge.setText("正在继续")
            self.motion_note.setText("确认控制器状态后继续本页。")
        self._update_actions()

    def _stop(self):
        if self.cancel is not None and not self.cancel.is_set():
            self.cancel.set()
            self.status_badge.setText("正在停止")
            self.motion_note.setText("等待笔架停稳并清空本次任务。")
            self._update_actions()

    def closeEvent(self, event):
        if self.update_installer is not None:
            if any(job is not None for job in (self.hardware_job, self.document_job, self.export_job)):
                event.ignore()
                return
            if any(window is not self and isinstance(window, Workbench) and window.isVisible()
                   for window in QApplication.topLevelWidgets()):
                QMessageBox.information(self, "关闭其他文稿窗口", "请保存并关闭其他月书窗口，再安装更新。")
                event.ignore()
                return
            if not self._can_replace("退出月书并安装更新前，要保存项目修改吗？"):
                event.ignore()
                return
            try:
                self.update_installer.launch()
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "无法启动安装程序", str(error))
                event.ignore()
                return
            super().closeEvent(event)
            return
        if self.hardware_job is not None or self.document_job is not None:
            if self.cancel:
                self._stop()
            event.ignore()
        elif not self._can_replace():
            event.ignore()
        else:
            super().closeEvent(event)
