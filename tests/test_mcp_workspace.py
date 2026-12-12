from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
from threading import Barrier

import pytest

from wordplotter.mcp_workspace import RequestError, Workspace


def junction(link, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("name", ["../out.txt", "share/../a.txt", r"\\localhost\share\a.txt", r"C:local.txt",
                                  "stream:a.txt", "COM1.txt", "NUL.txt", "a.txt. ", "file.exe"])
def test_reject_unsafe_names(tmp_path, name):
    with pytest.raises(RequestError):
        Workspace(tmp_path).file(name, {".txt"})


def test_junction_and_file_links_do_not_cross_boundary(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    private = external / "source.txt"
    private.write_text("private")
    junction(root / "linked", external)
    work = Workspace(root)
    with pytest.raises((RequestError, OSError)), work.input(Path("linked/source.txt"), 2048):
        pytest.fail("read through a linked directory")
    with pytest.raises((RequestError, OSError)), work.outputs([Path("linked/nested/out.svg")]):
        pytest.fail("wrote through a linked directory")
    assert list(external.iterdir()) == [private]
    os.link(private, root / "linked.txt")
    with pytest.raises(RequestError), work.input(Path("linked.txt"), 2048):
        pytest.fail("read a multiply linked input")
    try:
        (root / "leaf.txt").symlink_to(private)
    except OSError:
        return  # Windows developer-mode symlinks may be unavailable.
    with pytest.raises((RequestError, OSError)), work.input(Path("leaf.txt"), 2048):
        pytest.fail("followed a leaf symlink")
    dangling = root / "dangling.svg"
    dangling.symlink_to(external / "missing")
    with pytest.raises(RequestError), work.outputs([Path(dangling.name)]):
        pytest.fail("overwrote a dangling link")


def test_publish_race_is_no_clobber_and_batch_rolls_back(tmp_path):
    work = Workspace(tmp_path)
    path = Path("out.svg")
    barrier = Barrier(2)

    def write(value):
        try:
            with work.outputs([path]) as staging:
                (staging / path.name).write_text(value)
                barrier.wait(timeout=5)
        except FileExistsError:
            return None
        return value

    with ThreadPoolExecutor(2) as pool:
        winners = [value for value in pool.map(write, ("one", "two")) if value]
    assert winners == [(tmp_path / path).read_text()]
    paths = [Path("batch-001.gcode"), Path("batch-002.gcode")]
    with pytest.raises(FileExistsError), work.outputs(paths) as staging:
        for target in paths:
            (staging / target).write_text("ours")
        (tmp_path / paths[1]).write_text("other")
    assert not (tmp_path / paths[0]).exists()
    assert (tmp_path / paths[1]).read_text() == "other"
    assert not list(tmp_path.glob(".tsuki-output-*"))
