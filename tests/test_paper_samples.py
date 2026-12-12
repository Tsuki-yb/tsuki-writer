"""Synthetic P1 sheets rendered from the deliverable SVG, including its labels."""

import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFontDatabase, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from wordplotter.paper_dialog import PaperSampleDialog, collect_paper_references
from wordplotter.paper_samples import (
    CHARACTERS, MARKS, extract_cells, load_photo, reviewed_references, sheet_svg,
)


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    # Windows' offscreen platform can start with an empty font database.
    if not QFontDatabase.families() and "WINDIR" in os.environ:
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts/msyh.ttc"))
    return application


@pytest.fixture(scope="module")
def blank(app):
    renderer = QSvgRenderer(sheet_svg().encode())
    assert renderer.isValid()
    frame = QImage(1260, 1782, QImage.Format.Format_RGB888)
    frame.fill(Qt.GlobalColor.white)
    with QPainter(frame) as painter:
        renderer.render(painter, QRectF(0, 0, 1260, 1782))
    return Image.frombytes("RGB", (1260, 1782), bytes(frame.constBits())).convert("L")


_CORNERS = np.array(MARKS) * 6


@pytest.fixture(scope="module")
def written(blank):
    page = blank.copy()
    draw = ImageDraw.Draw(page)
    # Write in slots 01, 03 and 30; in particular never close up the gaps.
    draw.line((152, 387, 257, 387), width=5, fill=38)
    draw.line((209, 341, 209, 445), width=5, fill=38)
    draw.ellipse((586, 340, 675, 452), outline=26, width=5)
    draw.line((1005, 1480, 1080, 1574), fill=43, width=5)
    return page


def test_fixed_form_and_blank_gaps(blank):
    path = Path(__file__).resolve().parents[1] / "examples" / "纸面采样-P1.svg"
    assert path.read_text(encoding="utf-8") == sheet_svg()
    cells = extract_cells(blank, _CORNERS)
    assert [(c.number, c.char) for c in cells] == list(enumerate(CHARACTERS, start=1))
    assert len(set(CHARACTERS)) == len(cells) == 30
    assert not any(c.fragments for c in cells)
    assert all(c.labeled_crop.crop((0, 0, c.labeled_crop.width, 52)).getextrema()[0] < 120 for c in cells)


def test_topology_and_numbered_review(written):
    cells = extract_cells(written, _CORNERS)
    observed = [c for c in cells if c.fragments]
    assert [c.number for c in observed] == [1, 3, 30]
    cross, ring, line = observed
    assert len(cross.fragments) == 4
    assert len(ring.fragments) == 1 and ring.fragments[0][0] == ring.fragments[0][-1]
    assert len(line.fragments) == 1
    assert all(.07 < v < .93 for c in observed for path in c.fragments for p in path for v in p)
    assert not any(c.near_edge for c in observed)
    assert reviewed_references(cells, [3, 2, 30]) == {"日": ring.fragments, "清": line.fragments}


def test_perspective_crop_with_desk_gradient_and_camera_noise(written):
    # Generate an independent camera projection and report detected marker
    # locations to the public four-click API in photo coordinates.
    projection = np.array([[.79, .06, 80.], [-.03, .74, 101.], [.00008, -.00007, 1.]])
    inverse = np.linalg.inv(projection)
    photo = written.transform((1350, 1750), Image.Transform.PERSPECTIVE,
                              (inverse / inverse[2, 2]).ravel()[:8], Image.Resampling.BICUBIC, fillcolor=104)
    shade = np.linspace(.65, .98, photo.width)
    noise = np.random.default_rng(12).normal(0., 1.8, (photo.height, photo.width))
    photo = Image.fromarray(np.uint8(np.clip(np.asarray(photo) * shade + noise, 0, 255)))
    homogeneous = np.column_stack((_CORNERS, np.ones(4))) @ projection.T
    clicks = homogeneous[:, :2] / homogeneous[:, 2:]
    cells = extract_cells(photo, clicks)
    assert [c.number for c in cells if c.fragments] == [1, 3, 30]
    for a, b in zip(cells, extract_cells(written, _CORNERS)):
        if a.fragments:
            actual, expected = (np.concatenate(cell.fragments) for cell in (a, b))
            assert np.max(abs(actual.min(axis=0) - expected.min(axis=0))) < .025
            assert np.max(abs(actual.max(axis=0) - expected.max(axis=0))) < .025


def test_reject_wrong_order_missed_mark_or_unreadable_key(blank):
    for clicks in (_CORNERS[::-1], _CORNERS[[2, 3, 0, 1]], _CORNERS + [[28, 0], [0, 0], [0, 0], [0, 0]]):
        with pytest.raises(ValueError):
            extract_cells(blank, clicks)
    modified = blank.copy()
    ImageDraw.Draw(modified).rectangle((450, 1660, 800, 1710), fill=255)
    with pytest.raises(ValueError, match="校验条"):
        extract_cells(modified, _CORNERS)


def test_clipped_ink_is_flagged_and_isolated_dust_is_ignored(blank):
    page = blank.copy()
    pen = ImageDraw.Draw(page)
    pen.line((127, 384, 216, 390), fill=35, width=5)
    pen.point((385, 390), fill=65)
    cells = extract_cells(page, _CORNERS)
    assert cells[0].fragments and cells[0].near_edge
    assert [c.number for c in cells if c.fragments] == [1]


def test_exif_orientation(tmp_path):
    path = tmp_path / "rotated.jpg"
    image = Image.new("RGB", (700, 400))
    metadata = Image.Exif()
    metadata[274] = 6
    image.save(path, exif=metadata)
    assert load_photo(path).size == (400, 700)


def test_dialog_clicks_and_opt_in(app, written, tmp_path, monkeypatch):
    path = tmp_path / "written.png"
    written.save(path)
    dialog = PaperSampleDialog()
    dialog.show()
    app.processEvents()
    try:
        dialog.open_photo(path)
        for x, y in _CORNERS:
            pos = dialog.view.mapFromScene(QPointF(x, y))
            QTest.mouseClick(dialog.view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
        assert dialog.extract.isEnabled()
        dialog.undo.click()
        assert not dialog.extract.isEnabled()
        dialog.view.add_corner(QPointF(*_CORNERS[-1]))
        dialog.extract.click()
        assert dialog.pages.currentIndex() == 1, dialog.status.text()
        assert set(dialog.checks) == {1, 3, 30}
        assert not dialog.confirm.isEnabled()
        dialog.checks[3].click()
        dialog.confirm.click()
        assert dialog.result() == dialog.DialogCode.Accepted
        assert dialog.references.keys() == {"日"}
    finally:
        dialog.close()
    monkeypatch.setattr(PaperSampleDialog, "exec", lambda self: self.DialogCode.Rejected)
    assert collect_paper_references() == {}


def test_dialog_exports_final_form(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    path = tmp_path / "sampling.svg"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), "SVG"))
    dialog = PaperSampleDialog()
    try:
        dialog._save_form()
        assert path.read_bytes() == sheet_svg().encode("utf-8")
        assert dialog.references == {}
    finally:
        dialog.close()


def test_reviewed_references_train_v6_without_copying_ink(written):
    from wordplotter.writer_model import WriterModel

    refs = reviewed_references(extract_cells(written, _CORNERS), [1, 3])
    model = WriterModel.fit(refs)
    assert model.render("日") and model.render("日") != refs["日"]
    assert model.render("朋")
