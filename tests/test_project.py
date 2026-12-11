import json
import os
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from wordplotter import grbl, project
from wordplotter.layout import Block, DocumentInput, LayoutSettings, Span
from wordplotter.model import Page, VectorShape
from wordplotter.project import PageMove, ProjectState, export_pages, load_project, save_project


@pytest.fixture
def state(tmp_path):
    line = VectorShape(18.5, 0, (((0, 0), (18.5, 0)),))
    sketch = VectorShape(5, 10, (((-0.25, 2), (5, 10)), ((5, 0), (1, 3))))
    return ProjectState(
        text='# 纸迹\n公式 $x^2$\f下一页 "[{\\]"',
        document=DocumentInput((
            Block((Span("标题", 7.5),), "heading"),
            Block((Span("正文 "), Span(r"\frac{1}{2}", formula=True))),
            Block(drawing=sketch),
            Block(role="page_break"),
            Block(),
        ), ("Word tables were omitted.",)),
        drawings=(line, sketch),
        drawing_names=("横线", "草图"),
        settings=LayoutSettings(143, 186, 8.5, 4.8, 7, 3, .4, .32, 11, True),
        source_label=str(tmp_path / "missing-original.docx"),
        page_index=1,
        device_port="COM12",
        feed_mm_min=2600,
    )


@pytest.mark.parametrize("structured", [True, False])
def test_project_round_trip(tmp_path, state, structured):
    if not structured:
        state = ProjectState(state.text, None, (), (), LayoutSettings())
    margins = replace(state.settings, margin_left_mm=6, margin_top_mm=12.5,
                      margin_right_mm=8, margin_bottom_mm=11, lines_per_page=25, start_corner="bottom_right")
    state = replace(state, pen_lift_mm=1.6, settings=margins)
    path = tmp_path / "试写.paperplot"
    save_project(path, state)
    raw = path.read_text(encoding="utf-8")
    assert "纸迹" in raw
    assert json.loads(raw)["version"] == 2
    moved = tmp_path / "moved.paperplot"
    path.rename(moved)
    assert load_project(moved) == state


def test_loads_legacy_project_without_new_fields(tmp_path, state):
    path = tmp_path / "legacy.paperplot"
    save_project(path, state)
    document = json.loads(path.read_bytes())
    document["version"] = 1
    document.pop("pen_lift_mm")
    document.pop("layout_moves")
    for block in document["document"]["blocks"]:
        block.pop("table")
        block.pop("alignment")
    document["settings"].pop("rotation")
    document["settings"].pop("font_preset")
    document["settings"].pop("start_corner")
    for field in ("margin_left_mm", "margin_top_mm", "margin_right_mm", "margin_bottom_mm", "lines_per_page"):
        document["settings"].pop(field)
    path.write_text(json.dumps(document), encoding="utf-8")
    assert load_project(path) == state


def test_layout_moves_round_trip_with_their_page_and_item_identity(tmp_path, state):
    moves = (PageMove(0, "a" * 64, 2, (1.25, -4)), PageMove(1, "b" * 64, 2, (0, 3.5)))
    arranged = replace(state, layout_moves=moves)
    target = tmp_path / "arranged.paperplot"
    save_project(target, arranged)
    assert load_project(target) == arranged
    with pytest.raises(ValueError, match="duplicates a page item move"):
        save_project(target, replace(arranged, layout_moves=(moves[0], moves[0])))
    assert load_project(target) == arranged


@pytest.mark.parametrize(("raw", "message"), [
    (b'{"version":', "Invalid project JSON"),
    (b"\xff", "Invalid project JSON"),
    (b"[]", "must contain an object"),
    (b"{}", "Expected project version 1"),
    (b'{"version":true}', "Expected project version 1"),
    (b'{"version":3}', "Expected project version 1"),
    (b'{"version":1,"version":2}', "Duplicate field"),
    (b'{"version":1,"text":NaN}', "Invalid JSON number"),
    (b"[" * 25 + b"]" * 25, "nesting depth"),
])
def test_load_rejects_corrupt_json(tmp_path, raw, message):
    path = tmp_path / "bad.paperplot"
    path.write_bytes(raw)
    with pytest.raises(ValueError, match=message):
        load_project(path)


@pytest.mark.parametrize(("field", "value", "message"), [
    (("document",), "external.docx", r"document must be an object"),
    (("document", "blocks", 0, "spans", 0, "formula"), 1, r"formula must be a boolean"),
    (("document", "blocks", 0, "spans", 0, "size_mm"), 10**400, r"size_mm must be a finite number"),
    (("drawings", 0, "strokes", 0, 0), [1, 2, 3], "must have two coordinates"),
    (("drawing_names",), ["only one"], "one name for each drawing"),
    (("settings", "width_mm"), True, r"width_mm must be a finite number"),
    (("settings", "width_mm"), 5, "positive printable dimensions"),
    (("settings", "margin_left_mm"), 143, "positive printable dimensions"),
    (("settings", "margin_bottom_mm"), -1, "margin_bottom_mm must be nonnegative"),
    (("settings", "lines_per_page"), False, "lines_per_page must be an integer"),
    (("settings", "lines_per_page"), 201, "lines_per_page must be at most"),
    (("settings", "start_corner"), "center", "start_corner is not supported"),
    (("settings", "height_mm"), float("inf"), r"height_mm must be a finite number"),
    (("settings", "naturalness"), 1e308, r"naturalness must be between 0 and 1"),
    (("text",), "\ud800", "invalid Unicode"),
    (("page_index",), -1, "page_index must be an integer"),
    (("feed_mm_min",), 0, "feed_mm_min must be an integer"),
    (("pen_lift_mm",), -1, "pen_lift_mm must be between"),
    (("pen_lift_mm",), 3.1, "pen_lift_mm must be between"),
    (("layout_moves",), [{"page_index": 0, "page_key": "bad", "item_index": 0, "offset_mm": [0, 1]}],
     "page_key must identify"),
    (("armed",), True, "unknown fields"),
])
def test_load_rejects_invalid_project_fields(tmp_path, state, field, value, message):
    path = tmp_path / "bad.paperplot"
    save_project(path, state)
    data = json.loads(path.read_bytes())
    parent = data
    for part in field[:-1]:
        parent = parent[part]
    parent[field[-1]] = value
    raw = json.dumps(data).replace("Infinity", "1e999")
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_project(path)


def test_project_limits_apply_to_save_and_load(tmp_path, state, monkeypatch):
    path = tmp_path / "limits.paperplot"
    save_project(path, state)
    original = path.read_bytes()
    with monkeypatch.context() as limits:
        limits.setitem(project._LIMITS, "points", 8)
        with pytest.raises(ValueError, match="limit of 8 points"):
            save_project(path, state)
        with pytest.raises(ValueError, match="limit of 8 points"):
            load_project(path)
    with monkeypatch.context() as limits:
        limits.setitem(project._LIMITS, "text bytes", len(state.text))
        with pytest.raises(ValueError, match="text bytes"):
            save_project(path, state)
        with pytest.raises(ValueError, match="text bytes"):
            load_project(path)
    monkeypatch.setattr(project, "_MAX_PROJECT_BYTES", len(original) - 1)
    with pytest.raises(ValueError, match="byte limit"):
        save_project(path, state)
    with pytest.raises(ValueError, match="byte limit"):
        load_project(path)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_load_bounds_json_structure_before_decoding(tmp_path, monkeypatch):
    path = tmp_path / "too-many-values.paperplot"
    path.write_bytes(b'{"version":1,"drawings":[0,0,0,0,0,0,0,0]}')
    monkeypatch.setattr(project, "_MAX_JSON_MARKS", 10)
    with pytest.raises(ValueError, match="structure limit"):
        load_project(path)


def test_save_preserves_previous_project_on_failure(tmp_path, state, monkeypatch):
    path = tmp_path / "current.paperplot"
    save_project(path, state)
    invalid = replace(state, settings=replace(state.settings, naturalness=float("nan")))
    with pytest.raises(ValueError, match="naturalness must be a finite number"):
        save_project(path, invalid)

    def blocked_replace(source, target):
        assert source.parent == target.parent
        raise PermissionError("destination in use")

    with monkeypatch.context() as save:
        save.setattr(project.os, "replace", blocked_replace)
        with pytest.raises(PermissionError, match="destination in use"):
            save_project(path, replace(state, text="changed"))

    assert load_project(path) == state
    assert list(tmp_path.iterdir()) == [path]
    changed = replace(state, text="changed")
    save_project(path, changed)
    assert load_project(path) == changed


PAGES = (
    Page(150, 183, (((1.25, 2.375), (3.5, 4.75), (6, 7)),)),
    Page(125, 160, (((8, 9), (10, 11)),)),
)


def test_svg_batch_preserves_page_geometry_and_includes_blank_pages(tmp_path):
    folder = tmp_path / "svg"
    blank = Page(150, 183, ())
    files = export_pages(iter((*PAGES, blank)), folder, "svg")
    assert files == tuple(folder / f"page-{number:03d}.svg" for number in (1, 2, 3))
    first, second, third = (ET.parse(path).getroot() for path in files)
    namespace = "{http://www.w3.org/2000/svg}"
    assert first.attrib["width"] == "150mm"
    assert first.attrib["viewBox"] == "0 0 150 183"
    assert first.find(f".//{namespace}path").attrib["d"] == "M 1.250 2.375 L 3.500 4.750 L 6.000 7.000"
    assert second.attrib["height"] == "160mm"
    assert second.find(f".//{namespace}path").attrib["d"] == "M 8.000 9.000 L 10.000 11.000"
    assert third.findall(f".//{namespace}path") == []
    assert set(folder.iterdir()) == set(files)


@pytest.mark.parametrize("config", [None, grbl.GrblConfig(feed_mm_min=1900, pen_down_mm=2.5, pen_lift_mm=1.3)])
def test_gcode_batch_matches_existing_builder(tmp_path, config, monkeypatch):
    def unexpected_serial(*args, **kwargs):
        pytest.fail("Batch output opened a serial port")

    monkeypatch.setattr(grbl.serial, "Serial", unexpected_serial)
    files = export_pages(PAGES, tmp_path, "gcode", config)
    assert files == (tmp_path / "page-001.gcode", tmp_path / "page-002.gcode")
    expected_config = config or grbl.GrblConfig()
    for page, path in zip(PAGES, files):
        expected = "\n".join(grbl.build_gcode(page, expected_config)) + "\n"
        assert path.read_bytes() == expected.encode("ascii")


def test_batch_checks_all_pages_before_creating_output(tmp_path):
    nonfinite = Page(150, 183, (((0, 0), (float("inf"), 2)),))
    with pytest.raises(ValueError, match="Page 2 point X must be a finite number"):
        export_pages((*PAGES[:1], nonfinite), tmp_path, "svg")
    assert list(tmp_path.iterdir()) == []

    out_of_travel = Page(250, 183, (((0, 0), (210, 2)),))
    with pytest.raises(grbl.GrblError, match="outside the paper or configured travel"):
        export_pages((*PAGES[:1], out_of_travel), tmp_path, "gcode")
    assert list(tmp_path.iterdir()) == []


def test_batch_refuses_an_existing_filename(tmp_path):
    existing = tmp_path / "page-002.svg"
    existing.write_bytes(b"keep me")
    with pytest.raises(FileExistsError) as failure:
        export_pages(PAGES, tmp_path, "svg")
    assert Path(failure.value.filename) == existing
    assert existing.read_bytes() == b"keep me"
    assert list(tmp_path.iterdir()) == [existing]


def test_batch_preserves_file_created_during_publication(tmp_path, monkeypatch):
    existing = tmp_path / "page-002.gcode"
    owner, name = (Path, "rename") if os.name == "nt" else (os, "link")
    publish = getattr(owner, name)

    def publish_with_collision(source, target):
        if target == existing:
            existing.write_bytes(b"created by another writer")
        return publish(source, target)

    monkeypatch.setattr(owner, name, publish_with_collision)
    with pytest.raises(FileExistsError):
        export_pages(PAGES, tmp_path, "gcode")
    assert existing.read_bytes() == b"created by another writer"
    assert list(tmp_path.iterdir()) == [existing]


def test_empty_batch_and_unknown_kind(tmp_path):
    folder = tmp_path / "empty"
    assert export_pages((), folder, "svg") == ()
    with pytest.raises(ValueError, match="Export kind"):
        export_pages(PAGES, folder, "pdf")
    assert not folder.exists()
