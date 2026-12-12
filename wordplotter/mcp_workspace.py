"""Confine path-based document readers and publish complete, new output files."""

from __future__ import annotations

import os
import re
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

from .project import _publish_batch


class RequestError(ValueError):
    """A message suitable for returning across the protocol."""


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _open = _kernel.CreateFileW
    _open.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                      wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _open.restype = wintypes.HANDLE
    _close = _kernel.CloseHandle
    _close.argtypes = (wintypes.HANDLE,)
    _close.restype = wintypes.BOOL

    @contextmanager
    def _pin(path: Path):
        # Open the entry itself. Deny write/delete sharing while using its name,
        # including directory junction replacement or retargeting.
        handle = _open(str(path), 0x80, 1, None, 3, 0x02200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = path.lstat()
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise RequestError("路径包含符号链接或重解析点。")
            yield info
        finally:
            _close(handle)


def _check_component(name: str):
    if (name in ("", ".", "..") or name.endswith((" ", ".")) or
            getattr(os.path, "isreserved", lambda _: False)(name) or
            re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or
            re.fullmatch(r"(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])(?:\..*)?",
                         name, re.IGNORECASE)):
        raise RequestError("路径含有不允许的文件名。")


class Workspace:
    def __init__(self, root: Path):
        if PureWindowsPath(root).drive.startswith("\\\\"):
            raise RequestError("请指定本地目录。")
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise RequestError("工作根必须是已存在的目录。")
        self.identity = self.root.stat()

    def file(self, raw: str, suffixes: set[str]) -> Path:
        windows = PureWindowsPath(raw)
        if windows.drive.startswith("\\\\") or (windows.anchor and not Path(raw).is_absolute()):
            raise RequestError("请使用工作根内的本地文件路径。")
        path = Path(raw)
        if path.is_absolute():
            if not path.is_relative_to(self.root):
                raise RequestError("文件路径超出工作根。")
            path = path.relative_to(self.root)
        for name in path.parts:
            _check_component(name)
        if path.suffix.lower() not in suffixes:
            raise RequestError("文件扩展名应为 " + "、".join(sorted(suffixes)) + "。")
        return path

    @contextmanager
    def directory(self, relative: Path, *, create=False):
        """Keep each ancestor pinned while using the resolved directory."""
        with ExitStack() as stack:
            current = self.root
            for index, component in enumerate(("", *relative.parts)):
                if index:
                    _check_component(component)
                    current = current / component
                    if create:
                        current.mkdir(exist_ok=True)
                if os.name == "nt":
                    info = stack.enter_context(_pin(current))
                    if not stat.S_ISDIR(info.st_mode):
                        raise RequestError("路径中的目录无效。")
                else:
                    fd = os.open(current, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    stack.callback(os.close, fd)
                    info = os.fstat(fd)
                    current = Path("/dev/fd") / str(fd)
                if index == 0 and not os.path.samestat(info, self.identity):
                    raise RequestError("工作根已更换，请重启服务。")
            yield current

    @contextmanager
    def input(self, relative: Path, max_bytes: int):
        # Take one bounded snapshot. The original importers can then reopen the
        # same bytes by name, including ZIP readers and importers using suffixes.
        with self.directory(relative.parent) as parent, ExitStack() as stack:
            source = parent / relative.name
            if os.name == "nt":
                stack.enter_context(_pin(source))
                # An 8.3 alias can present a different extension from the real file.
                if source.resolve(strict=True).suffix.lower() != relative.suffix.lower():
                    raise RequestError("请输入文件的完整名称及真实扩展名。")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(source, flags | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise RequestError("输入必须是工作根中的普通独立文件。")
                if info.st_size > max_bytes:
                    raise RequestError("输入文件超过大小限制。")
                data = stream.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise RequestError("输入文件超过大小限制。")
        with TemporaryDirectory(prefix="tsuki-input-") as temp:
            snapshot = Path(temp) / relative.name
            snapshot.write_bytes(data)
            yield snapshot

    @contextmanager
    def outputs(self, paths: list[Path]):
        """Render privately, then publish a single file or a no-clobber batch."""
        parent = paths[0].parent
        if any(p.parent != parent for p in paths):
            raise RequestError("同一批输出必须位于同一目录。")
        with self.directory(parent, create=True) as directory:
            destinations = tuple(directory / p.name for p in paths)
            if any(os.path.lexists(p) for p in destinations):
                raise RequestError("输出文件已存在，请使用新文件名。")
            with TemporaryDirectory(dir=directory, prefix=".tsuki-output-") as temp:
                with self.directory(parent / Path(temp).name) as staging:
                    yield staging
                    _publish_batch(staging, destinations)
