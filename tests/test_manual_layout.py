import json
import os
import re
from dataclasses import replace
from time import monotonic
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest
from docx import Document
from docx.oxml import parse_xml

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QGraphicsPathItem

from wordplotter import grbl
from wordplotter.font import glyph
from wordplotter.layout import Block, LayoutSettings, layout_document, parse_text, read_document
from wordplotter.model import Page, PageItem, VectorShape, limit_page_item_delta, move_page_items, rotate_page
from wordplotter.project import PageMove, ProjectState, load_project, page_layout_key, save_project


DRAWING = VectorShape(24, 14, (((0, 0), (24, 0), (24, 14)), ((4, 4), (17, 11))))
SVG = "{http://www.w3.org/2000/svg}"


def item_strokes(page, index):
    item = page.items[index]
    return page.strokes[item.start:item.stop]


def points(strokes):
    return [point for stroke in strokes for point in stroke]


def assert_translation(before, after, offsets):
    assert (after.width_mm, after.height_mm, after.origin_mm) == (
        before.width_mm, before.height_mm, before.origin_mm
    )
    assert after.items == before.items
    assert len(after.strokes) == len(before.strokes)
    expected = {}
    for index, (dx, dy) in offsets.items():
        item = before.items[index]
        for stroke_index in range(item.start, item.stop):
            expected[stroke_index] = tuple((x + dx, y + dy) for x, y in before.strokes[stroke_index])
    for index, (actual, original) in enumerate(zip(after.strokes, before.strokes, strict=True)):
        if index not in expected:
            assert actual == original
            continue
        wanted = expected[index]
        assert len(actual) == len(wanted)
        for point, expected_point in zip(actual, wanted, strict=True):
            assert point == pytest.approx(expected_point, abs=1e-9, rel=0)


def assert_partition(page):
    assert isinstance(page.items, tuple)
    assert all(isinstance(item, PageItem) and item.start < item.stop for item in page.items)
    assert [i for item in page.items for i in range(item.start, item.stop)] == list(range(len(page.strokes)))


@pytest.fixture
def mixed_document(tmp_path):
    path = tmp_path / "mixed.docx"
    word = Document()
    paragraph = word.add_paragraph("Before ")
    paragraph._p.append(parse_xml("""
        <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
          <m:f><m:num><m:r><m:t>1</m:t></m:r></m:num>
               <m:den><m:r><m:t>2</m:t></m:r></m:den></m:f>
        </m:oMath>
    """))
    paragraph.add_run(" after")
    table = word.add_table(rows=2, cols=2)
    table.rows[0].cells[0].merge(table.rows[0].cells[1]).text = "Header"
    table.cell(1, 0).text = "Left"
    table.cell(1, 1).text = "Right"
    word.add_page_break()
    word.add_paragraph("Next page")
    word.save(path)
    document = read_document(path)
    assert document.warnings == ()
    assert any(span.formula for span in document.blocks[0].spans)
    assert document.blocks[1].table is not None
    return replace(document, blocks=(document.blocks[0], Block(drawing=DRAWING), *document.blocks[1:]))


def test_formula_line_drawing_and_word_table_are_each_a_rigid_group(mixed_document):
    settings = LayoutSettings()
    result = layout_document(mixed_document, settings, glyph)
    first, second = result.pages
    assert result.warnings == ()
    assert [item.kind for item in first.items] == ["text", "drawing", "table"]
    assert [item.kind for item in second.items] == ["text"]
    assert_partition(first)
    assert_partition(second)
    assert len(item_strokes(first, 1)) == len(DRAWING.strokes)
    formula_line, drawing, table, *_ = mixed_document.blocks
    for index, block in enumerate((formula_line, drawing, table)):
        isolated, = layout_document(replace(mixed_document, blocks=(block,)), settings, glyph).pages
        assert len(item_strokes(first, index)) == len(isolated.strokes)
        source = item_strokes(first, index)
        ox, oy = source[0][0]
        ix, iy = isolated.strokes[0][0]
        for laid_out, standalone in zip(points(source), points(isolated.strokes), strict=True):
            assert laid_out == pytest.approx((standalone[0] + ox - ix, standalone[1] + oy - iy))
        assert_translation(first, move_page_items(first, {index: (4, 5)}), {index: (4, 5)})


def test_long_table_fragments_are_page_local_and_manual_move_does_not_reflow(mixed_document):
    table_block = next(block for block in mixed_document.blocks if block.table is not None)
    table = table_block.table
    cells = tuple(replace(cell, row=2 * pair + cell.row) for pair in range(5) for cell in table.cells)
    table_block = replace(table_block, table=replace(table, row_count=10, cells=cells, header_rows=1))
    document = replace(mixed_document, blocks=(table_block,))
    settings = LayoutSettings(width_mm=70, height_mm=25, margin_mm=2, body_size_mm=3)
    pages = layout_document(document, settings, glyph).pages
    assert len(pages) > 1
    for page in pages:
        assert_partition(page)
        assert page.items == (PageItem(0, len(page.strokes), "table"),)
        assert_translation(page, move_page_items(page, {0: (1, 0)}), {0: (1, 0)})


def test_wrapped_paragraph_creates_individually_movable_visible_lines():
    document = parse_text("One Two Three Four\n\nEnd")
    settings = LayoutSettings(width_mm=32, height_mm=90, margin_mm=5, body_size_mm=6)
    page, = layout_document(document, settings, glyph).pages
    assert_partition(page)
    assert len(page.items) > 2
    assert all(item.kind == "text" for item in page.items)
    line_bounds = []
    for index in range(len(page.items)):
        ys = [y for _, y in points(item_strokes(page, index))]
        line_bounds.append((min(ys), max(ys)))
    assert all(above[1] < below[0] for above, below in zip(line_bounds, line_bounds[1:]))
    assert_translation(page, move_page_items(page, {1: (0, 3)}), {1: (0, 3)})


def test_base_page_fingerprint_includes_group_boundaries_and_paper_geometry():
    strokes = (((5, 8), (23, 20)), ((12, 8), (37, 25)))
    page = Page(60, 80, strokes, items=(PageItem(0, 1, "text"), PageItem(1, 2, "drawing")))
    key = page_layout_key(page)
    assert key == page_layout_key(replace(page))
    variants = (
        replace(page, items=(PageItem(0, 2, "text"),)),
        replace(page, items=(PageItem(0, 1, "drawing"), page.items[1])),
        replace(page, width_mm=61),
        replace(page, origin_mm=(60, 0)),
    )
    assert all(page_layout_key(variant) != key for variant in variants)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_model_clamps_whole_group_in_rotated_physical_coordinates(rotation):
    strokes = (((5, 8), (23, 20)), ((12, 8), (37, 25)), ((41, 31), (50, 42)))
    original = Page(60, 80, strokes, items=(PageItem(0, 2, "drawing"), PageItem(2, 3, "text")))
    page = rotate_page(original, rotation)
    assert page.items == original.items
    assert_translation(page, move_page_items(page, {0: (2, -3)}), {0: (2, -3)})
    for sx, sy in ((1, -1), (-1, 1)):
        requested = (sx * 500, sy * 500)
        delta = limit_page_item_delta(page, 0, *requested)
        moved = move_page_items(page, {0: requested})
        assert_translation(page, moved, {0: delta})
        x, y = zip(*points(item_strokes(moved, 0)))
        assert (max(x) if sx > 0 else min(x)) == pytest.approx(page.width_mm if sx > 0 else 0)
        assert (max(y) if sy > 0 else min(y)) == pytest.approx(page.height_mm if sy > 0 else 0)
        assert all(0 <= x <= page.width_mm and 0 <= y <= page.height_mm for x, y in points(moved.strokes))


@pytest.fixture
def workbench(monkeypatch):
    from wordplotter import app

    def unexpected_serial(*args, **kwargs):
        pytest.fail("Manual layout QA must not open a serial port")

    monkeypatch.setattr(grbl.serial, "Serial", unexpected_serial)
    monkeypatch.setattr(app, "list_ports", lambda: [])
    monkeypatch.setattr(app, "query_controller", unexpected_serial)
    monkeypatch.setattr(app, "stream_page", unexpected_serial)
    application = QApplication.instance() or QApplication([])
    windows = []

    def create():
        window = app.Workbench()
        windows.append(window)
        window.show()
        return window

    yield create
    for window in reversed(windows):
        assert window.pool.waitForDone(5000)
        application.processEvents()
        window._mark_saved()
        window.close()
    application.processEvents()


def wait_until(predicate):
    deadline = monotonic() + 5
    while not predicate():
        if monotonic() >= deadline:
            pytest.fail("Workbench did not settle within five seconds")
        QTest.qWait(10)


def settle(window):
    wait_until(lambda: window.result is not None and not window.preview_dirty)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_qt_drag_uses_rendered_scene_delta_and_clamps_to_paper(workbench, tmp_path, rotation):
    window = workbench()
    state = ProjectState("Before\nAfter", None, (DRAWING,), ("Sketch",), LayoutSettings(rotation=rotation))
    window._restore_project(state, tmp_path / "drag.paperplot")
    settle(window)
    base = window._page()
    view = window.view
    viewport = view.viewport()
    item = next(i for i, item in enumerate(base.items) if item.kind == "drawing")
    vertex = max(points(item_strokes(base, item)), key=lambda point: point[0])
    spy = QSignalSpy(view.item_moved)
    button = Qt.MouseButton.LeftButton

    def drag(source, target, *, cancel=False):
        start = view.mapFromScene(QPointF(*source))
        stop = view.mapFromScene(QPointF(*target))
        assert viewport.rect().contains(start) and viewport.rect().contains(stop)
        delta = view.mapToScene(stop) - view.mapToScene(start)
        QTest.mousePress(viewport, button, pos=start)
        QTest.mouseMove(viewport, stop)
        if cancel:
            QTest.keyClick(view, Qt.Key.Key_Escape)
        QTest.mouseRelease(viewport, button, pos=stop)
        return delta.x(), delta.y()

    target = vertex[0] + 12, vertex[1] + 8
    drag(vertex, target)
    assert spy.count() == 0
    assert window._page() is base

    window.drag_layout_button.click()
    view.zoom(1)
    view.centerOn(QPointF(*vertex))
    drag(vertex, target, cancel=True)
    assert spy.count() == 0
    assert window._page() is base

    dx, dy = drag(vertex, target)
    assert spy.count() == 1
    assert spy.at(0) == pytest.approx([item, dx, dy])
    assert_translation(base, window._page(), {item: (dx, dy)})
    assert window.view.current_page is window.result.pages[0] is window._page()
    window.undo_layout_button.click()
    assert window._page() == base

    view.fit_page()
    edge_dx, edge_dy = drag(vertex, (base.width_mm + 4, vertex[1] + 6))
    assert spy.count() == 2
    boundary_delta = base.width_mm - vertex[0]
    assert edge_dx > boundary_delta
    assert spy.at(1) == pytest.approx([item, boundary_delta, edge_dy])
    moved = window._page()
    assert_translation(base, moved, {item: (boundary_delta, edge_dy)})
    assert max(x for x, _ in points(item_strokes(moved, item))) == pytest.approx(base.width_mm)

    first = item_strokes(base, item)[0][0]
    ink = next(path for path in view.scene().items() if isinstance(path, QGraphicsPathItem)
               and path.path().elementCount() == len(points(item_strokes(base, item))))
    endpoint = ink.path().elementAt(0)
    rendered = ink.mapToScene(QPointF(endpoint.x, endpoint.y))
    assert (rendered.x(), rendered.y()) == pytest.approx((first[0] + boundary_delta, first[1] + edge_dy))

    at_edge = (base.width_mm, vertex[1] + edge_dy)
    back_dx, back_dy = drag(at_edge, (at_edge[0] - 7, at_edge[1]))
    assert spy.count() == 3
    assert_translation(moved, window._page(), {item: (back_dx, back_dy)})


def test_undo_and_reset_are_page_local_and_reflow_matches_entire_base_page(workbench):
    window = workbench()
    source = "Same\nTail\fSame\nTail"
    window.naturalness.setValue(0)
    window.editor.setPlainText(source)
    settle(window)
    first, second = window.result.pages
    key = page_layout_key(first)
    assert key == page_layout_key(second)
    window.drag_layout_button.click()
    window._move_page_item(0, 4, 5)
    window._move_page_item(0, -1, 2)
    assert_translation(first, window._page(), {0: (3, 7)})
    assert window.result.pages[1] == second
    window.next_page.click()
    assert not window.undo_layout_button.isEnabled()
    assert not window.reset_layout_button.isEnabled()
    window._move_page_item(0, 7, 1)
    second_moved = window._page()
    assert_translation(second, second_moved, {0: (7, 1)})
    window.prev_page.click()
    window.undo_layout_button.click()
    first_moved = window._page()
    assert_translation(first, first_moved, {0: (4, 5)})
    window.reset_layout_button.click()
    assert window._page() == first
    assert window.result.pages[1] == second_moved
    window.undo_layout_button.click()
    assert window._page() == first_moved

    window.editor.setPlainText("Same\nChanged\fSame\nTail")
    settle(window)
    reflowed = window._page()
    assert item_strokes(reflowed, 0) == item_strokes(first, 0)
    assert page_layout_key(reflowed) != key
    assert window.result.pages[1] == second_moved
    assert window.result.warnings

    window.editor.setPlainText("New\fSame\nTail\fSame\nTail")
    settle(window)
    assert window.result.pages[1] == second_moved
    assert window.result.pages[2] == second
    window.editor.setPlainText(source)
    settle(window)
    assert window.result.pages == (first_moved, second_moved)


def test_save_reopen_preview_svg_gcode_and_plot_share_moved_page(workbench, mixed_document, tmp_path, monkeypatch):
    path = tmp_path / "moved.paperplot"
    window = workbench()
    state = ProjectState("", mixed_document, (), (), LayoutSettings(rotation=90))
    window._restore_project(state, path)
    settle(window)
    base = window._page()
    window.drag_layout_button.click()
    window._move_page_item(2, -6, 4)
    moved = window._page()
    assert_translation(base, moved, {2: (-6, 4)})
    expected_moves = (PageMove(0, page_layout_key(base), 2, (-6, 4)),)
    assert window._current_project().layout_moves == expected_moves
    assert window.project_dirty
    assert window._save_project()
    assert load_project(path).layout_moves == expected_moves
    (tmp_path / "mixed.docx").unlink()

    reopened = workbench()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    reopened.open_project_action.trigger()
    settle(reopened)
    assert reopened._current_project().layout_moves == expected_moves
    assert reopened._page() == moved
    assert reopened._page().items == moved.items
    assert reopened.view.current_page is reopened.result.pages[0] is reopened._page()

    current_svg = tmp_path / "current.svg"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(current_svg), ""))
    reopened.export_button.click()
    batch_svg = tmp_path / "svg"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(batch_svg))
    reopened.batch_svg.trigger()
    wait_until(lambda: reopened.export_job is None)
    assert current_svg.read_bytes() == (batch_svg / "page-001.svg").read_bytes()
    tree = ET.parse(current_svg)
    svg_strokes = []
    for path in tree.iter(SVG + "path"):
        commands = path.attrib["d"].split()
        assert commands[::3] == ["M", *(["L"] * (len(commands) // 3 - 1))]
        svg_strokes.append(list(zip(map(float, commands[1::3]), map(float, commands[2::3]), strict=True)))
    assert list(map(len, svg_strokes)) == list(map(len, moved.strokes))
    for exported, expected in zip(points(svg_strokes), points(moved.strokes), strict=True):
        assert exported == pytest.approx(expected, abs=.00051, rel=0)

    batch_gcode = tmp_path / "gcode"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(batch_gcode))
    reopened.batch_gcode.trigger()
    wait_until(lambda: reopened.export_job is None)
    assert (batch_gcode / "page-002.gcode").is_file()
    lines = (batch_gcode / "page-001.gcode").read_text(encoding="ascii").splitlines()
    coordinates = [tuple(map(float, found.groups())) for line in lines
                   if (found := re.match(r"G[01] X(-?[\d.]+)Y(-?[\d.]+)F", line))]
    origin_x, origin_y = moved.origin_mm
    for (x, y), (paper_x, paper_y) in zip(coordinates, points(moved.strokes), strict=True):
        assert (x, y) == pytest.approx((paper_x - origin_x, origin_y - paper_y), abs=.00051, rel=0)

    start = Mock()
    monkeypatch.setattr(reopened, "_start_plot", start)
    reopened.run_button.click()
    start.assert_called_once()
    assert start.call_args.args[0].page is reopened._page()


@pytest.mark.parametrize("version", [1, 2])
def test_older_projects_without_moves_load_with_no_offsets(tmp_path, version):
    path = tmp_path / "old.paperplot"
    state = ProjectState("Before\nAfter", None, (), (), LayoutSettings())
    save_project(path, state)
    data = json.loads(path.read_bytes())
    data["version"] = version
    data.pop("layout_moves")
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_project(path) == state
