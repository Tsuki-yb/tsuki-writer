import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from . import __version__
from .app import Workbench


def main():
    if sys.argv[1:2] == ["--self-test"] and len(sys.argv) == 3:
        from .selftest import run

        return run(Path(sys.argv[2]))

    app = QApplication(sys.argv)
    app.setApplicationName("Tsuki Writer")
    app.setApplicationVersion(__version__)
    app.setApplicationDisplayName("月书 · TW")
    window = Workbench()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
