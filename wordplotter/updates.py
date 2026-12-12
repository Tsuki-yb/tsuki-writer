"""Check the project's public GitHub release and stage a verified Windows installer."""

import hashlib
from http.client import HTTPException
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


REPOSITORY = "Tsuki-yb/tsuki-writer"
LATEST_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")
_ASSET_HOSTS = {"api.github.com", "github.com", "release-assets.githubusercontent.com",
                "objects.githubusercontent.com", "github-releases.githubusercontent.com"}


def version_parts(version):
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ValueError("无法识别发布版本号。")
    return tuple(map(int, version.split(".")))


class _GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != "https" or dest.netloc.lower() not in _ASSET_HOSTS:
            raise ValueError("下载地址离开了 GitHub 发布服务。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, *, byte_range=None):
    accept = "application/octet-stream" if byte_range or "/releases/assets/" in url else "application/vnd.github+json"
    request = Request(url, headers={"User-Agent": "TsukiWriter-Updater", "Accept-Encoding": "identity", "Accept": accept})
    if byte_range:
        request.add_header("Range", byte_range)
    try:
        return build_opener(_GitHubRedirect()).open(request, timeout=20)
    except HTTPError as error:
        raise ValueError(f"GitHub 返回 HTTP {error.code}，请稍后重试。") from error
    except (URLError, TimeoutError) as error:
        raise ConnectionError("无法连接 GitHub，请检查网络后重试。") from error


def _read_small(url, limit):
    with _open(url) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("GitHub 返回的发布信息过大。")
    return data


@dataclass(frozen=True)
class Release:
    version: str
    size: int
    digest: str | None
    asset_id: int
    checksum_id: int | None

    @property
    def filename(self):
        return f"TsukiWriter-{self.version}-win-x64-setup.exe"


def _asset_url(asset_id):
    return f"https://api.github.com/repos/{REPOSITORY}/releases/assets/{asset_id}"


def latest_release(current):
    """Return the published version and an install candidate only when it is newer."""
    payload = json.loads(_read_small(LATEST_API, 1024 * 1024))
    tag = payload.get("tag_name")
    if (payload.get("draft") is not False or payload.get("prerelease") is not False
            or not isinstance(tag, str) or not tag.startswith("v")):
        raise ValueError("GitHub 尚未提供可识别的正式版本。")
    version = tag[1:]
    if version_parts(version) <= version_parts(current):
        return version, None
    assets = {asset["name"]: asset for asset in payload["assets"] if asset.get("state") == "uploaded"}
    name = f"TsukiWriter-{version}-win-x64-setup.exe"
    if name not in assets:
        raise ValueError(f"正式版 {version} 尚未附带 Windows x64 安装包。")
    asset = assets[name]
    size = asset.get("size")
    if type(size) is not int or not 0 < size <= 1024**3:
        raise ValueError("发布的安装包大小无效。")
    digest = asset.get("digest")
    if digest is not None:
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest):
            raise ValueError("GitHub 发布的安装包摘要格式无效。")
        digest = digest[7:].lower()
    asset_id = asset.get("id")
    if type(asset_id) is not int or asset_id < 1:
        raise ValueError("GitHub 发布的安装包编号无效。")
    checksum_id = assets.get("SHA256SUMS.txt", {}).get("id")
    if type(checksum_id) is not int or checksum_id < 1:
        checksum_id = None
    if not digest and checksum_id is None:
        raise ValueError("发布版本缺少安装包的 SHA-256 校验信息。")
    return version, Release(version, size, digest, asset_id, checksum_id)


def _expected_digest(release):
    if release.digest:
        return release.digest
    manifest = _read_small(_asset_url(release.checksum_id), 64 * 1024).decode("ascii")
    pattern = r"([0-9a-fA-F]{64}) [ *]" + re.escape(release.filename)
    matches = [m[1].lower() for line in manifest.splitlines() if (m := re.fullmatch(pattern, line))]
    if len(matches) != 1:
        raise ValueError("校验清单中缺少唯一匹配的安装包摘要。")
    return matches[0]


def _matches(path, size, digest):
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


@dataclass(frozen=True)
class VerifiedInstaller:
    path: Path
    size: int
    digest: str

    def launch(self):
        if sys.platform != "win32":
            raise ValueError("此安装程序适用于 Windows x64。")
        if not _matches(self.path, self.size, self.digest):
            raise ValueError("安装包已变动，请重新下载。")
        args = [str(self.path), "/NORESTART"]
        if getattr(sys, "frozen", False):
            args.append(f"/DIR={Path(sys.executable).parent}")
        env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        subprocess.Popen(args, cwd=self.path.parent, close_fds=True, env=env)


def _download_bytes(release, output, cancel, report):
    url = _asset_url(release.asset_id)
    digest = hashlib.sha256()
    received = 0
    retries = 0
    while received < release.size:
        if cancel.is_set():
            raise InterruptedError("下载已取消。")
        end = min(received + 4 * 1024**2, release.size) - 1
        try:
            with _open(url, byte_range=f"bytes={received}-{end}") as response:
                if response.status == 206:
                    if response.headers.get("Content-Range") != f"bytes {received}-{end}/{release.size}":
                        raise ValueError("下载分段与安装包大小不一致，请重试。")
                elif response.status == 200 and received == 0:
                    end = release.size - 1
                else:
                    raise ValueError("服务器未返回请求的安装包分段。")
                url = response.geturl()
                while chunk := response.read1(64 * 1024):
                    if cancel.is_set():
                        raise InterruptedError("下载已取消。")
                    received += len(chunk)
                    if received > end + 1:
                        raise ValueError("下载内容超过了发布的安装包大小。")
                    output.write(chunk)
                    digest.update(chunk)
                    report(received, release.size)
                if received != end + 1:
                    raise ConnectionError("安装包下载中断。")
        except InterruptedError:
            raise
        except (ConnectionError, TimeoutError, HTTPException) as error:
            if retries >= 2:
                raise ValueError("安装包下载中断，请检查网络后重试。") from error
            retries += 1
    return digest.hexdigest()


def download_installer(release, cache, cancel, report):
    if cancel.is_set():
        raise InterruptedError("下载已取消。")
    expected = _expected_digest(release)
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / release.filename
    verified = VerifiedInstaller(target, release.size, expected)
    if _matches(target, release.size, expected):
        return verified
    temp = None
    try:
        with NamedTemporaryFile(dir=cache, suffix=".part", delete=False) as output:
            temp = Path(output.name)
            actual = _download_bytes(release, output, cancel, report)
        if cancel.is_set():
            raise InterruptedError("下载已取消。")
        if actual != expected:
            raise ValueError("安装包未通过大小或 SHA-256 校验，请重新下载。")
        os.replace(temp, target)
        return verified
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
