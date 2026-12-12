import json
from pathlib import Path
import sys

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QWidget

from wordplotter.app import PROJECT_DIR, Workbench


def test_copy_client_config_uses_selected_workspace_and_correct_launcher(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    assert app.platformName() == "offscreen"
    owner = QWidget()
    owner.footer = QLabel(owner)
    clipboard = QGuiApplication.clipboard()
    folder = tmp_path / "测试 书稿"
    folder.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(folder))
    for frozen in (False, True):
        monkeypatch.setattr(sys, "frozen", frozen, raising=False)
        Workbench._copy_mcp_config(owner)
        entry = json.loads(clipboard.text())["mcpServers"]["tsuki-writer"]
        assert entry["args"][-2:] == ["--workspace", str(folder)]
        if frozen:
            assert Path(entry["command"]) == Path(sys.executable).with_name("TsukiWriter-MCP.exe")
        else:
            assert Path(entry["args"][0]) == PROJECT_DIR / "packaging/mcp_launcher.py"
        assert str(folder) in owner.footer.text()
    before = clipboard.text()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: "")
    Workbench._copy_mcp_config(owner)
    assert clipboard.text() == before
