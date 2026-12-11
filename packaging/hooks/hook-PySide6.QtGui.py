"""Keep the image and Windows platform plugins used by this Qt Widgets app."""

from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies


hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
binaries = [(source, destination) for source, destination in binaries if Path(source).name.lower() in {
    "qico.dll", "qjpeg.dll", "qoffscreen.dll", "qsvg.dll", "qsvgicon.dll", "qwebp.dll", "qwindows.dll",
}]
