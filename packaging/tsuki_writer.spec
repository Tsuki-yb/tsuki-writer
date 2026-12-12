"""The desktop app and stdio server share a single installed runtime."""
from pathlib import Path
from importlib.metadata import packages_distributions

from PyInstaller.utils.hooks import collect_dynamic_libs, copy_metadata


root = Path(SPECPATH).parent
data_root = root / "wordplotter/data"
assets = [(str(path), path.parent.relative_to(root).as_posix())
          for path in sorted(data_root.rglob("*"))
          if path.is_file() and path.suffix.lower() in {".gz", ".tsv", ".md", ".txt"}]
assets.extend([
    (str(root / "wordplotter/assets"), "wordplotter/assets"),
    (str(root / "wordplotter/workbench.qss"), "wordplotter"),
])
for name in ("示例.md", "矢量测试图.svg", "左页_表格与矢量图.paperplot", "纸面采样-P1.svg"):
    assets.append((str(root / "examples" / name), "examples"))

analysis = Analysis(
    [str(root / "packaging/launcher.py"), str(root / "packaging/mcp_launcher.py")],
    pathex=[str(root)], binaries=collect_dynamic_libs("rdkit"),
    datas=assets + copy_metadata("mcp"),
    hiddenimports=["PySide6.QtSvg"], hookspath=[str(root / "packaging/hooks")],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6.QtNetwork", "IPython", "matplotlib",
              "pandas", "scipy", "pytest", "tkinter", "torch", "tensorflow", "transformers",
              "uvloop", "trio", "sphinx", "jupyter_client", "notebook", "google", "_pytest"],
)
archive = PYZ(analysis.pure)
owners = packages_distributions()
packages = {pkg for name, _, _ in analysis.pure for pkg in owners.get(name.split(".")[0], ())}
(root / "build/windows/bundled-packages.txt").write_text("\n".join(sorted(packages)), encoding="utf-8")
entries = {"launcher", "mcp_launcher"}
assert entries <= {item[0] for item in analysis.scripts}


def executable(entry, name, console):
    scripts = [item for item in analysis.scripts if item[0] == entry or item[0] not in entries]
    return EXE(archive, scripts, [], name=name, exclude_binaries=True, console=console,
               icon=str(root / "build/windows/tw.ico"), strip=False, upx=False)


desktop = executable("launcher", "TsukiWriter", False)
server = executable("mcp_launcher", "TsukiWriter-MCP", True)
COLLECT(desktop, server, analysis.binaries, analysis.datas, name="TsukiWriter", strip=False, upx=False)
