import hashlib
from io import BytesIO
import json
import os
from dataclasses import replace
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from wordplotter import update_dialog, updates
from wordplotter.app import Workbench


DATA = b"installer fixture"
DIGEST = hashlib.sha256(DATA).hexdigest()
RELEASE = updates.Release("0.10.0", len(DATA), DIGEST, 47, 48)


class Response(BytesIO):
    status = 200

    def geturl(self):
        return "https://release-assets.githubusercontent.com/fixture"


def metadata():
    return {"draft": False, "prerelease": False, "tag_name": "v0.10.0", "assets": [
        {"name": RELEASE.filename, "state": "uploaded", "digest": "sha256:" + DIGEST, "size": len(DATA), "id": 47},
        {"name": "SHA256SUMS.txt", "state": "uploaded", "id": 48}]}


def test_release_order_and_required_assets(monkeypatch):
    response = metadata()
    monkeypatch.setattr(updates, "_read_small", lambda url, limit: json.dumps(response).encode())
    assert updates.latest_release("0.9.9") == ("0.10.0", RELEASE)
    response["assets"] = []
    for current in ("0.10.0", "1.0.0"):
        assert updates.latest_release(current) == ("0.10.0", None)
    with pytest.raises(ValueError, match="安装包"):
        updates.latest_release("0.1.0")
    response["prerelease"] = True
    with pytest.raises(ValueError, match="正式版本"):
        updates.latest_release("0.1.0")


def test_download_manifest_cache_and_launch(monkeypatch, tmp_path):
    release = updates.Release(RELEASE.version, len(DATA), None, 47, 48)
    manifest = f"{DIGEST}  {release.filename}\r\n".encode()
    urls = []

    def open_asset(url, **kwargs):
        urls.append(url)
        return Response(manifest if url.endswith("/48") else DATA)

    monkeypatch.setattr(updates, "_open", open_asset)
    received = Mock()
    staged = updates.download_installer(release, tmp_path, Event(), received)
    received.assert_called_once_with(len(DATA), len(DATA))
    assert staged.path.read_bytes() == DATA
    assert urls == [updates._asset_url(48), updates._asset_url(47)]
    assert updates.download_installer(RELEASE, tmp_path, Event(), received) == staged
    assert len(urls) == 2
    installer = Mock()
    monkeypatch.setattr(updates.subprocess, "Popen", installer)
    monkeypatch.setattr(updates.sys, "platform", "win32")
    monkeypatch.setattr(updates.sys, "frozen", True, raising=False)
    monkeypatch.setattr(updates.sys, "executable", str(tmp_path / "月书 程序" / "TsukiWriter.exe"))
    staged.launch()
    assert installer.call_args.args[0] == [str(staged.path), "/NORESTART", f"/DIR={tmp_path / '月书 程序'}"]
    staged.path.write_bytes(b"X" * len(DATA))
    with pytest.raises(ValueError, match="变动"):
        staged.launch()
    assert installer.call_count == 1


@pytest.mark.parametrize("bad", [b"", DATA + b"!", b"X" * len(DATA)])
def test_failed_download_preserves_existing_cache(monkeypatch, tmp_path, bad):
    target = tmp_path / RELEASE.filename
    target.write_bytes(b"previous")
    monkeypatch.setattr(updates, "_open", lambda url, **kwargs: Response(bad))
    with pytest.raises(ValueError):
        updates.download_installer(RELEASE, tmp_path, Event(), Mock())
    assert list(tmp_path.iterdir()) == [target] and target.read_bytes() == b"previous"


def test_cancelled_download_removes_partial_file(monkeypatch, tmp_path):
    cancel = Event()
    monkeypatch.setattr(updates, "_open", lambda url, **kwargs: Response(DATA))
    with pytest.raises(InterruptedError):
        updates.download_installer(RELEASE, tmp_path, cancel, lambda *_: cancel.set())
    assert not list(tmp_path.iterdir())


def test_redirect_outside_github_is_rejected():
    for url in ("http://github.com/path", "https://github.com.example.com/path"):
        with pytest.raises(ValueError):
            updates._GitHubRedirect().redirect_request(None, None, 302, "", {}, url)


def test_resumes_interrupted_response_and_validates_range(monkeypatch, tmp_path):
    ranges = []

    def resume(url, byte_range):
        ranges.append(byte_range)
        if len(ranges) == 1:
            return Response(DATA[:4])
        response = Response(DATA[4:])
        response.status = 206
        response.headers = {"Content-Range": f"bytes 4-{len(DATA)-1}/{len(DATA)}"}
        return response

    monkeypatch.setattr(updates, "_open", resume)
    assert updates.download_installer(RELEASE, tmp_path, Event(), Mock()).path.read_bytes() == DATA
    assert ranges == [f"bytes=0-{len(DATA)-1}", f"bytes=4-{len(DATA)-1}"]


def test_update_dialog_downloads_only_on_request_and_allows_retry(monkeypatch, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    check = Mock(side_effect=[OSError("offline"), (RELEASE.version, RELEASE)])
    monkeypatch.setattr(update_dialog, "latest_release", check)
    monkeypatch.setattr(updates, "_open", lambda url, **kwargs: Response(DATA))
    dialog = update_dialog.UpdateDialog()
    dialog.cache = tmp_path
    dialog.show()

    def wait_for_action(label):
        for _ in range(150):
            if dialog.action.isVisible() and dialog.action.text() == label:
                return
            QTest.qWait(20)
        pytest.fail(dialog.status.text())

    try:
        wait_for_action("重试")
        dialog.action.click()
        wait_for_action("下载更新")
        assert not list(tmp_path.iterdir())
        dialog.action.click()
        wait_for_action("退出月书并安装")
        assert dialog.installer.path.read_bytes() == DATA
        dialog.action.click()
        assert dialog.result() == dialog.DialogCode.Accepted
    finally:
        dialog.close()
        app.processEvents()


def test_busy_and_unsaved_project_can_veto_installation(monkeypatch, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr("wordplotter.app.list_ports", lambda: [])
    window = Workbench(fonts_path=tmp_path)
    installer = Mock()
    window.update_installer = installer
    confirm = Mock(return_value=False)
    monkeypatch.setattr(window, "_can_replace", confirm)
    try:
        for field in ("hardware_job", "export_job", "document_job"):
            setattr(window, field, 1)
            window._update_actions()
            assert not window.update_action.isEnabled()
            event = QCloseEvent()
            window.closeEvent(event)
            assert not event.isAccepted()
            setattr(window, field, None)
        confirm.assert_not_called()
        event = QCloseEvent()
        window.closeEvent(event)
        assert not event.isAccepted()
        installer.launch.assert_not_called()
        confirm.return_value = True
        window.closeEvent(event)
        installer.launch.assert_called_once()
    finally:
        window.update_installer = None
        window.close()
        app.processEvents()


def test_monitor_retries_quietly_and_reports_only_new_candidate(monkeypatch):
    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    check = Mock(side_effect=[OSError("offline"), ("0.10.0", RELEASE), ("0.10.0", RELEASE),
                             ("0.11.0", replace(RELEASE, version="0.11.0"))])
    monkeypatch.setattr(update_dialog, "latest_release", check)
    monitor = update_dialog.UpdateMonitor()
    notices = []
    monitor.changed.connect(notices.append)

    def run_check():
        monitor.check()
        for _ in range(100):
            if not monitor.poll.isActive():
                return
            QTest.qWait(20)
        pytest.fail("Background release check did not finish")

    try:
        run_check()
        assert not notices and monitor.schedule.interval() == monitor.RETRY_INTERVAL_MS
        run_check()
        assert notices == [RELEASE] and monitor.schedule.interval() == monitor.CHECK_INTERVAL_MS
        run_check()
        assert notices == [RELEASE]
        run_check()
        assert notices[-1].version == "0.11.0" and len(notices) == 2
    finally:
        monitor.schedule.stop()
        monitor.poll.stop()
        app.processEvents()


def test_notice_waits_until_idle_and_dismissal_is_per_version(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    monkeypatch.setattr("wordplotter.app.list_ports", lambda: [])
    window = Workbench(fonts_path=tmp_path)
    window.show()
    request = Mock()
    monkeypatch.setattr(window, "_check_updates", request)
    try:
        window.hardware_job = 42
        window.notify_update(RELEASE)
        assert window.update_notice.isHidden()
        window.hardware_job = None
        window._update_actions()
        assert window.update_notice.isVisible()
        window.update_notice.click()
        request.assert_called_once_with(RELEASE)
        window.later_update.click()
        window.notify_update(RELEASE)
        assert window.update_notice.isHidden() and "0.10.0" in window.update_action.text()
        window.notify_update(replace(RELEASE, version="0.11.0"))
        assert window.update_notice.isVisible()
        window.notify_update(None)
        assert window.update_notice.isHidden()
    finally:
        window.hardware_job = None
        window.pool.waitForDone(5000)
        app.processEvents()
        window._mark_saved()
        window.close()
        app.processEvents()


def test_candidate_dialog_waits_for_download_click(monkeypatch):
    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    check = Mock()
    download = Mock()
    monkeypatch.setattr(update_dialog, "latest_release", check)
    monkeypatch.setattr(update_dialog, "download_installer", download)
    dialog = update_dialog.UpdateDialog(candidate=RELEASE)
    try:
        assert "0.10.0" in dialog.status.text()
        assert dialog.action.text() == "下载更新"
        check.assert_not_called()
        download.assert_not_called()
    finally:
        dialog.reject()
        app.processEvents()
