"""Build the Windows x64 application, installer and GitHub source archive."""

import argparse
import hashlib
import importlib.metadata as metadata
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from wordplotter import __version__


APP = "TsukiWriter"
RELEASE = f"{APP}-{__version__}"
EXAMPLES = ("示例.md", "矢量测试图.svg", "左页_表格与矢量图.paperplot")
SOURCE_DIRS = ("docs", "examples", "packaging", "tests", "tools", "wordplotter")
SOURCE_FILES = (
    ".gitignore", ".github/workflows/release-windows.yml", "LICENSE", "README.md", "THIRD_PARTY_NOTICES.md", "requirements.txt",
    "requirements-dev.txt", "requirements-win-build.txt", "启动月书.cmd", "启动纸迹.cmd",
)


def make_icon(target: Path) -> None:
    from PIL import Image
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QGuiApplication([])
    svg = QSvgRenderer(str(ROOT / "wordplotter" / "assets" / "tw-mark.svg"))
    if not svg.isValid():
        raise ValueError("The application icon is not a valid SVG")
    image = QImage(256, 256, QImage.Format.Format_RGBA8888)
    image.fill(0)
    painter = QPainter(image)
    svg.render(painter, QRectF(0, 0, 256, 256))
    painter.end()
    icon = Image.frombytes("RGBA", (256, 256), bytes(image.constBits()))
    icon.save(target, sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
    app.quit()


def freeze(work: Path) -> Path:
    icon = work / "tw.ico"
    make_icon(icon)
    command = [
        sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noconfirm", "--noupx",
        "--name", APP, "--distpath", str(work / "app"), "--workpath", str(work / "pyinstaller"),
        "--specpath", str(work), "--paths", str(ROOT), "--icon", str(icon),
        "--hidden-import", "PySide6.QtSvg", "--collect-binaries", "rdkit",
        "--additional-hooks-dir", str(ROOT / "packaging" / "hooks"),
    ]
    for module in ("PyQt5", "PyQt6", "PySide2", "PySide6.QtNetwork", "IPython", "matplotlib",
                   "pandas", "scipy", "pytest", "tkinter"):
        command.extend(("--exclude-module", module))
    assets = ["wordplotter/assets", "wordplotter/data", "wordplotter/workbench.qss"]
    assets.extend(f"examples/{name}" for name in EXAMPLES)
    for path in assets:
        source = ROOT / path
        destination = path if source.is_dir() else Path(path).parent.as_posix()
        command.extend(("--add-data", f"{source}:{destination}"))
    command.append(str(ROOT / "packaging" / "launcher.py"))
    subprocess.run(command, cwd=ROOT, check=True)
    app_dir = work / "app" / APP
    # Qt's software OpenGL fallback is unused by the raster Qt Widgets preview.
    (app_dir / "_internal" / "PySide6" / "opengl32sw.dll").unlink(missing_ok=True)
    return app_dir


def archive_source(output: Path) -> Path:
    files = [ROOT / name for name in SOURCE_FILES]
    for directory in SOURCE_DIRS:
        for path in (ROOT / directory).rglob("*"):
            relative = path.relative_to(ROOT)
            if path.is_file() and path.suffix.lower() not in {".pyc", ".pyo", ".gfont", ".psf", ".twfont"} and all(
                part != "__pycache__" and not part.startswith(".") for part in relative.parts
            ):
                files.append(path)
    target = output / f"{RELEASE}-source.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file in sorted(files):
            archive.write(file, (Path(RELEASE) / file.relative_to(ROOT)).as_posix())
    return target


def copy_notices(app_dir: Path) -> None:
    """Include the project license and notices from the bundled dependencies."""
    notices = app_dir / "licenses"
    shutil.copy2(ROOT / "LICENSE", app_dir / "LICENSE.txt")
    shutil.copy2(ROOT / "THIRD_PARTY_NOTICES.md", app_dir / "THIRD_PARTY_NOTICES.md")
    shutil.copytree(ROOT / "packaging" / "licenses", notices, dirs_exist_ok=True)
    shutil.copy2(ROOT / "wordplotter" / "data" / "ARPHICPL.TXT", notices)
    shutil.copy2(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python-LICENSE.txt")
    rdkit = metadata.distribution("rdkit")
    for entry in ("rdkit/license.txt", "rdkit/Contrib/license.txt"):
        license_file = rdkit.locate_file(entry)
        if license_file.is_file():
            shutil.copy2(license_file, notices / entry.replace("/", "-"))
    for package in ("PyInstaller", "altgraph", "PySide6", "PySide6_Essentials", "PySide6_Addons", "shiboken6",
                    "python-docx", "lxml", "typing_extensions", "rdkit", "numpy", "pillow"):
        dist = metadata.distribution(package)
        for entry in dist.files or ():
            if ".dist-info" in entry.parts[0] and any(
                part.lower().startswith(("licen", "copying", "notice", "authors")) for part in entry.parts[1:]
            ):
                target = notices.joinpath(package, *entry.parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dist.locate_file(entry), target)


def checksum_files(output: Path, files: list[Path]) -> None:
    lines = []
    for path in files:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        lines.append(f"{digest}  {path.name}\n")
    (output / "SHA256SUMS.txt").write_text("".join(lines), encoding="ascii", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iscc", default=shutil.which("ISCC.exe"), help="Path to Inno Setup 6 ISCC.exe")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--freeze-only", action="store_true", help="Build the application directory only")
    args = parser.parse_args()
    if sysconfig.get_platform() != "win-amd64":
        parser.error("Windows x64 with 64-bit Python is required")
    if not args.freeze_only and not args.iscc:
        parser.error("Pass --iscc or add ISCC.exe to PATH")
    if not re.fullmatch(r"\d+\.\d+\.\d+", __version__):
        parser.error("The installer needs a numeric major.minor.patch version")
    work = ROOT / "build" / "windows"
    work.mkdir(parents=True, exist_ok=True)
    app_dir = freeze(work)
    print(f"Application: {app_dir}", flush=True)
    if args.freeze_only:
        return

    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    copy_notices(app_dir)
    installer = output / f"{RELEASE}-win-x64-setup.exe"
    subprocess.run([
        args.iscc, "/Qp", f"/DAppVersion={__version__}", f"/DAppDir={app_dir}",
        f"/DAppIcon={work / 'tw.ico'}", f"/O{output}", f"/F{installer.stem}",
        str(ROOT / "packaging" / "setup.iss"),
    ], cwd=ROOT, check=True)
    source = archive_source(output)
    checksum_files(output, [installer, source])
    print(f"Installer: {installer}\nSource: {source}", flush=True)


if __name__ == "__main__":
    main()
