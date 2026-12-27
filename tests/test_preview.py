"""Offscreen coverage for PaperView. No workbench, device or worker required."""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from wordplotter.layout import LayoutSettings
from wordplotter.model import Page, PageItem
from wordplotter.widgets import PaperView


@pytest.fixture
def view():
    app = QApplication.instance() or QApplication([])
    widget = PaperView()
    widget.resize(800, 720)
    widget.show()
    app.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def sample(view, image, x, y):
    pt = view.viewportTransform().map(QPointF(x, y)) * image.devicePixelRatio()
    return image.pixelColor(int(pt.x()), int(pt.y()))


def test_progress_uses_arc_length_and_restores_original_pixels(view):
    page = Page(40, 40, (
        ((5, 8), (35, 8)),
        ((5, 15), (5, 15), (8, 15), (8, 24), (8, 24)),
        ((5, 30), (35, 30)),
    ))
    view.show_page(page)
    original = view.viewport().grab().toImage()
    view.set_writing_progress(1, .5)
    assert view._active.tip == QPointF(8, 18)
    frame = view.viewport().grab().toImage()
    assert sample(view, frame, 10, 8).lightness() < sample(view, original, 10, 8).lightness()
    assert sample(view, frame, 10, 30).lightness() > 165
    assert sample(view, frame, 8, 22).lightness() > 165
    assert sample(view, frame, 8, 16).green() > sample(view, frame, 8, 16).red() + 60
    assert sample(view, frame, 8, 18).red() > 180
    assert sample(view, frame, 8, 18).green() < 120
    view.set_writing_progress(1, 2.0)
    assert view._active.tip == QPointF(8, 24)
    view.set_writing_progress(1, .125)
    assert view._active.tip == QPointF(6.5, 15)
    assert sample(view, view.viewport().grab().toImage(), 8, 16).lightness() > 165
    view.set_writing_progress(1, -.5)
    assert view._active.tip == QPointF(5, 15)
    view.set_writing_progress(99)
    assert view._active is None
    finished = view.viewport().grab().toImage()
    assert sample(view, finished, 10, 30).lightness() < sample(view, original, 10, 30).lightness()
    view.set_writing_progress(None)
    assert original == view.viewport().grab().toImage()


def test_dots_empty_strokes_zero_length_and_page_changes(view):
    view.set_writing_progress(42)
    page = Page(40, 40, ((), ((1, 2),), ((3, 4), (3, 4))))
    view.show_page(page)
    view.set_writing_progress(-1, .2)
    assert view._active.tip is None
    view.set_writing_progress(1, .5)
    assert view._active.tip == QPointF(1, 2)
    view.set_writing_progress(2, 1)
    assert view._active.tip == QPointF(3, 4)
    view.show_page(replace(page, strokes=()))
    assert view._active is view._progress is None
    view.set_writing_progress(0)
    view.show_page(None)
    assert view._progress is None and not view.scene().items()


def test_unchanged_refresh_and_fraction_do_not_rebuild_ink(view, monkeypatch):
    n = view._CHUNK
    page = Page(60, 60, (((1, 5), (2, 6)),) * (n * 3 + 2))
    view.show_page(page)
    view.zoom(1)
    view.set_writing_progress(n + 3, .2)
    active = view._active
    blocks = view._ink_items.copy()
    assert [item.opacity() for item in blocks] == [1, .22, .22, .22]
    assert view._partial.path().elementCount() == 6
    with monkeypatch.context() as patch:
        patch.setattr(view, "_line_path", lambda *a, **kw: pytest.fail("rebuilding ink"))
        view.show_page(page)
        view.set_writing_progress(n + 3, .2)
        view.set_writing_progress(n + 3, .6)
        assert view._active is active
    view.show_page(page, LayoutSettings(lines_per_page=5), grid=True, travel=True)
    assert view._ink_items == blocks and view._active is active
    assert view.zoom_level == 120
    view.show_page(page, preserve_view=False)
    assert view.zoom_level == 100 and not view._travel_items and not view._guide_items
    view.set_writing_progress(len(page.strokes))
    assert all(item.opacity() == 1 for item in blocks)
    view.set_writing_progress(n)
    assert not view._partial.isVisible()
    assert [item.opacity() for item in blocks] == [1, .22, .22, .22]
    view.set_writing_progress(0)
    assert all(item.opacity() == .22 for item in blocks)
    view.set_writing_progress(None)
    assert view._ink_items == blocks


def test_layout_and_travel_across_chunk_boundary(view):
    n = view._CHUNK
    strokes = (((2, 4), (4, 6)),) * n + (((10, 11), (18, 19)),)
    page = Page(40, 40, strokes, items=(PageItem(n - 1, n, "text"),))
    view.set_layout_editing(True)
    view.show_page(page, travel=True)
    view._selected_item = 0
    view._set_drag_preview((3, 2))
    link = view._travel_items[1].path()
    assert (link.elementAt(0).x, link.elementAt(0).y) == (7, 8)
    assert (link.elementAt(1).x, link.elementAt(1).y) == (10, 11)
    assert link.currentPosition() == QPointF(0, 0)
    view._set_drag_preview((0, 0))
    view.set_writing_progress(3, .6)
    assert not view._layout_editing
    view.set_writing_progress(None)
    assert view._layout_editing and view._group_paths[0].path().elementCount() == 2
    # Page equality excludes groups. Reuse must never hide regrouping.
    view.show_page(replace(page, items=(PageItem(0, 2, "text"),)))
    assert view._group_paths[0].path().elementCount() == 4


def test_zoom_reuses_then_refines_and_preserves_scroll(view, monkeypatch):
    page = Page(80, 80, tuple(((5, i / 5), (70, i / 5)) for i in range(1, 390)))
    view.show_page(page)
    view.viewport().grab()
    cache = view._cache
    old_images = [entry[2].cacheKey() for entry in cache._images.values()]
    assert len(old_images) >= 3
    view.zoom(1)
    view.zoom(1)
    view.viewport().grab()
    assert sorted(old_images) == sorted(entry[2].cacheKey() for entry in cache._images.values())

    # Deterministically exhaust the frame budget, then allow refinement to finish.
    view._settle_zoom.stop()
    with monkeypatch.context() as patch:
        patch.setattr("wordplotter.preview.perf_counter", iter(range(100)).__next__)
        view._finish_zoom()
        view.viewport().grab()
        assert cache.refining
    for _ in range(10):
        QApplication.processEvents()
        if not cache.refining:
            break
    assert not cache.refining
    settled = view.viewport().grab().toImage()
    cache.clear()
    assert view.viewport().grab().toImage() == settled
    bar = view.verticalScrollBar()
    bar.setValue((bar.minimum() + bar.maximum()) // 2)
    scroll = bar.value()
    view.show_page(replace(page, strokes=page.strokes[:2]))
    assert view.zoom_level == 144 and bar.value() == scroll
    view.show_page(None)
    assert cache._pixels == 0 and not cache._images
