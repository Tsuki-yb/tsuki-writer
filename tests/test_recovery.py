"""Exercise real GRBL framing with simulated positions only."""

from dataclasses import replace
from functools import partial
from multiprocessing import get_context
from threading import Event
from unittest.mock import patch

import pytest

from test_grbl import FakeSerial, FIRST
from test_plot_worker import TrackingSerial
from wordplotter import grbl, plot_worker
from wordplotter.model import Page, rotate_page
from wordplotter.playback import Bookmark
from wordplotter.tracking import PathTracker, Trace, portion

CONFIG = grbl.GrblConfig()
PAGE = Page(100, 80, (((1., 1.), (11., 1.)), ((12., 2.), (16., 2.), (16., 8.)), ((40., 20.),)))
ORIGIN = (5., -5., 0.)
OFFSET = (-80., -75., 4.)
TRACE = Trace(ORIGIN, OFFSET, (11., -6., 2.), .5, 3)


@pytest.fixture(autouse=True)
def no_device(monkeypatch):
    monkeypatch.setattr(grbl.serial, "Serial", lambda **_: pytest.fail("serial forbidden"))


def fake_at(xyz):
    first = "<Idle|WPos:" + ",".join(map(str, xyz)) + "|Bf:15,512|WCO:-80,-75,4>"
    return TrackingSerial(first=first)


def execute(fake, func, *args, **kwargs):
    with patch.object(grbl.time, "monotonic", side_effect=lambda: fake.clock):
        return func(*args, confirmed=True, serial_factory=fake.factory, **kwargs)


def test_progress_tracks_physical_position_despite_queued_commands():
    tracker = PathTracker(PAGE.strokes, 0, ORIGIN, OFFSET, ORIGIN, -.8, 2)
    assert tracker.observe(ORIGIN, 0, 0, False).cursor == 0
    assert tracker.observe(TRACE.actual, 18, 19, False) == TRACE
    assert tracker.observe((16., -6., -.8), 18, 19, False).cursor == 1
    assert tracker.observe((21., -9., 2.), 18, 19, False).cursor == pytest.approx(1.6)
    assert tracker.observe((21., -13., -.8), 14, 14, True).cursor == 2
    assert tracker.observe(ORIGIN, 19, 19, True).cursor == 3


def test_partial_long_stroke_keeps_absolute_fraction():
    long = (tuple((float(i), 0.) for i in range(5000)),)
    part = portion(long, .45, 1)
    tracker = PathTracker(part, .45, ORIGIN, OFFSET, ORIGIN, -.8, 2)
    assert tracker.observe((3005., -5., 2.), 760, 775, False).cursor == pytest.approx(3000/4999)
    assert portion(PAGE.strokes, 1.4, 2)[0][0] == pytest.approx((16, 2))


def test_stopped_coordinate_is_last_stable_hold_not_last_ack():
    fake = FakeSerial(reports=["<Hold:0|WPos:11,-6,2>", "<Hold:0|WPos:11,-6,2>"])
    fake.reset_report = "<Idle|WPos:11,-6,2|Bf:15,512|WCO:-80,-75,4>"
    cancel = Event()
    seen = []
    with pytest.raises(grbl.GrblCancelled) as stopped:
        execute(fake, grbl.stream_page, PAGE, CONFIG, on_trace=seen.append, cancel=cancel,
                on_progress=lambda *_: cancel.set())
    assert stopped.value.queue_cleared and seen[-1] == TRACE


@pytest.mark.parametrize("target,cursor,expected", [
    ("home", .5, ORIGIN), ("break", .5, (11, -6, -.8)),
    ("seek", 1, (17, -7, -.8)), ("seek", 1.6, (21, -9, -.8)), ("seek", 3, (45, -25, -.8)),
])
def test_positioning_lifts_before_xy_and_never_draws(target, cursor, expected):
    fake = fake_at(TRACE.actual)
    result = execute(fake, grbl.reposition, PAGE, CONFIG, replace(TRACE, cursor=cursor), target=target)
    assert result.wpos == pytest.approx(expected)
    assert fake.commands[2:4] == ["G1G90 Z-0.8F10000"]*2
    assert fake.commands[4].startswith("G90G0 X")
    assert all(" Z2" not in line for line in fake.commands)


def test_resume_after_seek_returns_to_original_xyz_and_stops_at_mark():
    start = (11., -6., -.8)
    sample = replace(TRACE, actual=start, limit=2)
    fake = fake_at(start)
    seen = []
    status = execute(fake, grbl.stream_page, PAGE, CONFIG, resume=sample, on_trace=seen.append)
    assert status.wpos == ORIGIN
    assert seen[0] == sample and seen[-1].cursor == 2
    assert fake.commands[5] == "G0 X11.000Y-6.000F4000"
    assert fake.commands[6] == "G1G90 Z2.0F10000"
    assert sum(" Z2." in line for line in fake.commands) == 2
    assert not any("X45." in line for line in fake.commands)


def test_rotated_page_uses_saved_bottom_right():
    fake = fake_at(ORIGIN)
    result = execute(fake, grbl.reposition, rotate_page(PAGE, 180), CONFIG,
                     replace(TRACE, actual=ORIGIN, cursor=1), target="seek")
    assert result.wpos == pytest.approx((-7, -3, -.8))


@pytest.mark.parametrize("sample", [
    replace(TRACE, offset=(-80., -75., 0.)), replace(TRACE, actual=(12., -6., 2.)),
    replace(TRACE, origin=(400., -5., 0.)), replace(TRACE, cursor=-1),
    replace(TRACE, limit=10), replace(TRACE, actual=(float("nan"), -6., 2.)),
])
def test_untrusted_coordinates_or_ranges_cannot_move(sample):
    for func in (grbl.stream_page, grbl.reposition):
        fake = fake_at(TRACE.actual)
        kwargs = dict(resume=sample) if func == grbl.stream_page else dict(trace=sample, target="seek")
        with pytest.raises(grbl.GrblError):
            execute(fake, func, PAGE, CONFIG, **kwargs)
        assert not fake.commands


def test_requires_confirmation_and_idle_planner():
    fake = TrackingSerial(first=FIRST.replace("15,512", "14,512"))
    with pytest.raises(grbl.GrblError):
        grbl.reposition(PAGE, CONFIG, TRACE, target="home", serial_factory=fake.factory)
    assert not fake.opened
    with pytest.raises(grbl.GrblError):
        execute(fake, grbl.reposition, PAGE, CONFIG, TRACE, target="home")
    assert not fake.commands


def test_cross_process_resume_trace_and_program(tmp_path):
    ctx = get_context("spawn")
    seen = []
    record = tmp_path / "program.txt"
    sample = replace(TRACE, actual=ORIGIN, cursor=1, limit=2)
    plot_worker.stream_page(PAGE, CONFIG, confirmed=True, cancel=ctx.Event(), pause=ctx.Event(),
                            on_progress=lambda *_: None, on_phase=lambda _: None, on_trace=seen.append,
                            resume=sample, serial_factory=partial(TrackingSerial, record=record))
    assert seen[-1] == replace(sample, cursor=2)
    assert record.read_text().count(" Z2.") == 1


def test_atomic_record_round_trip_and_corruption(tmp_path):
    path = tmp_path / "state" / "last-writing.json"
    original = Bookmark("key", "COM7", 1, TRACE)
    original.save(path)
    assert Bookmark.load(path) == original
    for bad in ("{}", "{", "null", "[]" , path.read_text().replace("11.0", "NaN")):
        path.write_text(bad)
        assert Bookmark.load(path) is None
