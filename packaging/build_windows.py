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
SOURCE_DIRS = ("docs", "examples", "packaging", "tests", "tools", "wordplotter")
SOURCE_FILES = (
    ".gitignore", ".github/workflows/release-windows.yml", "LICENSE", "README.md", "THIRD_PARTY_NOTICES.md", "requirements.txt",
    "requirements-dev.txt", "requirements-win-build.txt", "requirements-mcp.txt", "启动月书.cmd", "启动纸迹.cmd",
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
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(work / "app"),
        "--workpath", str(work / "pyinstaller"), str(ROOT / "packaging/tsuki_writer.spec"),
    ]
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
            if path.is_file() and path.suffix.lower() not in {".pyc", ".pyo", ".gfont", ".psf", ".twfont", ".twdraft"} and all(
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
    locked = (ROOT / "requirements-win-build.txt").read_text(encoding="utf-8").splitlines()
    packages = {line.split("==", 1)[0] for line in locked if "==" in line}
    # Capture optional dependencies that PyInstaller found in this build environment.
    packages.update((ROOT / "build/windows/bundled-packages.txt").read_text(encoding="utf-8").splitlines())
    for package in sorted(packages):
        dist = metadata.distribution(package)
        for entry in dist.files or ():
            if (entry.parts and ".." not in entry.parts and "__pycache__" not in entry.parts and
                    not entry.is_absolute() and entry.suffix not in {".py", ".pyc", ".pyd"} and
                    (entry.name.lower().startswith(("licen", "copying", "notice", "authors")) or
                     "licenses" in entry.parts)):
                target = notices.joinpath(package, *entry.parts)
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
