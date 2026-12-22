"""Desktop release check and installer download, with network I/O off the GUI thread."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread

from PySide6.QtCore import QObject, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout

from . import __version__
from .updates import download_installer, latest_release


class UpdateMonitor(QObject):
    """Check public releases without occupying the layout or device task pool."""

    changed = Signal(object)
    CHECK_INTERVAL_MS = 30 * 60 * 1000
    RETRY_INTERVAL_MS = 5 * 60 * 1000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.candidate = None
        self.results = SimpleQueue()
        self.schedule = QTimer(self, singleShot=True)
        self.schedule.timeout.connect(self.check)
        self.poll = QTimer(self, interval=200)
        self.poll.timeout.connect(self._read_result)

    def start(self):
        self.schedule.start(3000)

    def check(self):
        if self.poll.isActive():
            return
        self.schedule.stop()
        results = self.results

        def check_release():
            try:
                results.put((True, latest_release(__version__)[1]))
            except Exception:
                # A failed background check is retried quietly. The manual
                # update dialog continues to report diagnostics on request.
                results.put((False, None))

        Thread(target=check_release, name="release-check", daemon=True).start()
        self.poll.start()

    def _read_result(self):
        try:
            success, candidate = self.results.get_nowait()
        except Empty:
            return
        self.poll.stop()
        if success:
            if candidate != self.candidate:
                self.candidate = candidate
                self.changed.emit(candidate)
            self.schedule.start(self.CHECK_INTERVAL_MS)
        else:
            self.schedule.start(self.RETRY_INTERVAL_MS)


class UpdateDialog(QDialog):
    def __init__(self, parent=None, *, candidate=None):
        super().__init__(parent)
        self.setWindowTitle("检查月书更新")
        self.setMinimumWidth(380)
        self.candidate = candidate
        self.installer = None
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="release")
        self.cancel = Event()
        self.progress_values = SimpleQueue()
        self.cache = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericCacheLocation))
        self.cache = self.cache / "TsukiWriter" / "updates"

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"月书 {__version__}  ·  GitHub 正式版"))
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.bar = QProgressBar()
        layout.addWidget(self.bar)
        actions = QHBoxLayout()
        actions.addStretch()
        self.close_button = QPushButton("关闭")
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        self.action = QPushButton()
        self.action.clicked.connect(self._advance)
        actions.addWidget(self.action)
        layout.addLayout(actions)

        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._poll)
        if self.candidate is None:
            self._advance()
        else:
            self.bar.hide()
            self._show_candidate()

    def _show_candidate(self):
        version, size = self.candidate.version, self.candidate.size
        self.status.setText(f"可更新到 {version}。Windows x64 安装包约 {size / 2**20:.1f} MiB。")
        self.action.setText("下载更新")

    def _advance(self):
        if self.installer:
            self.accept()
            return
        self.action.hide()
        self.bar.show()
        self.close_button.setText("取消")
        if self.candidate is None:
            self.status.setText("正在查询 GitHub 上的最新正式版…")
            self.bar.setRange(0, 0)
            self.future = self.executor.submit(latest_release, __version__)
        else:
            self.status.setText(f"正在下载并校验月书 {self.candidate.version}…")
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            values = self.progress_values
            self.future = self.executor.submit(download_installer, self.candidate, self.cache, self.cancel,
                                               lambda done, total: values.put(done * 100 // total))
        self.timer.start()

    def _poll(self):
        while not self.progress_values.empty():
            self.bar.setValue(self.progress_values.get())
        if not self.future.done():
            return
        self.timer.stop()
        self.bar.hide()
        self.close_button.setText("关闭")
        try:
            result = self.future.result()
        except Exception as error:
            self.status.setText(f"更新未完成。{error}")
            self.action.setText("重试")
        else:
            if self.candidate is None:
                version, self.candidate = result
                if self.candidate is None:
                    self.status.setText("当前已是最新正式版。" if version == __version__
                                        else f"当前版本高于 GitHub 正式版 {version}。")
                    return
                self._show_candidate()
            else:
                self.installer = result
                self.status.setText(f"月书 {self.candidate.version} 的安装包已通过 SHA-256 校验。")
                self.action.setText("退出月书并安装")
        self.action.show()

    def done(self, result):
        self.cancel.set()
        self.timer.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)
        super().done(result)
