import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from . import __version__
from .app import Workbench
from .update_dialog import UpdateMonitor


def open_windows(paths, monitor):
    """Explorer may supply several quoted paths in a single invocation."""
    windows = []
    for path in paths or (None,):
        window = Workbench()
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        monitor.changed.connect(window.notify_update)
        if monitor.candidate is not None:
            window.notify_update(monitor.candidate)
        window.show()
        if path is not None:
            window.open_path(path, startup=True)
        windows.append(window)
    return windows


def main():
    if sys.argv[1:2] == ["--self-test"] and len(sys.argv) == 3:
        from .selftest import run

        return run(Path(sys.argv[2]))

    app = QApplication(sys.argv)
    app.setApplicationName("Tsuki Writer")
    app.setApplicationVersion(__version__)
    app.setApplicationDisplayName("月书 · TW")
    monitor = UpdateMonitor(app)
    windows = open_windows(app.arguments()[1:], monitor)
    monitor.start()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
