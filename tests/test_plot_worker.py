"""Cross-process streaming and pen-up pause regressions. Never open a device."""

import os
import re
import time
from functools import partial
from multiprocessing import get_context
from threading import Event
from unittest.mock import patch

import pytest

from wordplotter import grbl, plot_worker
from wordplotter.model import Page, rotate_page
from test_grbl import FakeSerial, FIRST, HELD, PAGE


class TrackingSerial(FakeSerial):
    """Report the coordinates reached when the buffered moves have drained."""

    def __init__(self, *, first=FIRST, record=None, **kwargs):
        super().__init__(first=first, fragment=4)
        self.position = dict(X=5.0, Y=-5.0, Z=0.0)
        self.record = record

    def write(self, data):
        if data == b"?" and self.polls and not self.held and not self.reports:
            coords = ",".join(str(self.position[k]) for k in "XYZ")
            self.reports.append(f"<Idle|WPos:{coords}|Bf:15,512>")
        previous = len(self.commands)
        result = super().write(data)
        for command in self.commands[previous:]:
            for axis, value in re.findall(r"([XYZ])(-?[0-9.]+)", command):
                self.position[axis] = float(value)
        return result

    def close(self):
        if self.record:
            self.record.write_text("\n".join([str(os.getpid()), *self.commands]), encoding="ascii")
        super().close()


def test_writer_finishes_even_if_supervisor_stops_reading(tmp_path):
    ctx = get_context("spawn")
    page = Page(150, 183, PAGE.strokes * 1200)
    config = grbl.GrblConfig()
    expected = grbl.build_gcode(page, config, (5, -5))
    record = tmp_path / "program.txt"
    updates = []
    phases = []

    def phase(value):
        phases.append(value)
        if value == "running":
            # No reading of progress or completion while the writer runs.
            deadline = time.monotonic() + 10
            while not record.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            assert record.exists()

    cancel = ctx.Event()
    result = plot_worker.stream_page(
        page, config, confirmed=True, cancel=cancel, pause=ctx.Event(),
        on_progress=lambda *args: updates.append(args), on_phase=phase,
        serial_factory=partial(TrackingSerial, record=record),
    )
    assert result.state == "Idle" and not cancel.is_set()
    pid, *lines = record.read_text(encoding="ascii").splitlines()
    assert int(pid) != os.getpid()
    assert lines == list(expected)
    assert phases == ["running"]
    assert updates[-1] == (len(expected), len(expected))
    assert len(updates) < 10


def run(fake, page, **kwargs):
    with patch.object(grbl.time, "monotonic", side_effect=lambda: fake.clock):
        return grbl.stream_page(page, grbl.GrblConfig(), confirmed=True, serial_factory=fake.factory,
                                pause_at_lift=True, **kwargs)


@pytest.mark.parametrize("first", [FIRST, FIRST.replace("15,512", "15,128"), FIRST.replace("|Bf:15,512", "")])
@pytest.mark.parametrize("angle", [0, 180])
def test_repeated_pauses_at_verified_lifts_are_lossless(first, angle):
    page = rotate_page(Page(150, 183, PAGE.strokes * 100), angle)
    expected = grbl.build_gcode(page, grbl.GrblConfig(), (5, -5))
    fake = TrackingSerial(first=first)
    pause = Event()
    acknowledgments = []
    phases = []

    def progress(accepted, total):
        acknowledgments.append(accepted)
        if accepted in (7, 91, 275, 420):
            pause.set()

    def phase(value):
        phases.append(value)
        if value == "parked":
            assert fake.position["Z"] == -.8
            assert not fake.outstanding
            assert len(acknowledgments) == len(fake.commands)
            assert fake.commands[-1].startswith(("G1G90 Z-0.8", "G0 X"))
            fake.clock += 120
            pause.clear()

    assert run(fake, page, pause=pause, on_progress=progress, on_phase=phase).state == "Idle"
    assert phases == ["running"] + ["pausing", "parked", "resuming", "running"] * 4
    assert acknowledgments == list(range(1, len(expected) + 1))
    assert fake.commands == list(expected)
    assert all(control not in fake.writes for control in (b"!", b"~", b"\x18"))


@pytest.mark.parametrize("stop", [True, False])
def test_cancel_or_position_drift_while_parked_never_restarts(stop):
    fake = TrackingSerial()
    pause, cancel = Event(), Event()
    paused_count = []

    def phase(value):
        if value == "parked":
            paused_count.append(len(fake.commands))
            if stop:
                cancel.set()
            else:
                fake.position["Y"] += .1
                pause.clear()

    with pytest.raises(grbl.GrblError) as error:
        run(fake, Page(150, 183, PAGE.strokes * 10), pause=pause, cancel=cancel, on_phase=phase,
            on_progress=lambda *_: pause.set())
    if stop:
        assert isinstance(error.value, grbl.GrblCancelled) and error.value.queue_cleared
        assert b"!" not in fake.writes
    else:
        assert "pause position" in str(error.value)
    assert paused_count == [len(fake.commands)]
    assert b"~" not in fake.writes and b"\x18" not in fake.writes


@pytest.mark.parametrize("move", [False, True])
def test_long_continuous_path_keeps_controller_queue_and_checks_hold_xyz(move):
    points = tuple((1 + i / 20, 1.0) for i in range(600))
    page = Page(150, 183, (points,))
    fake = TrackingSerial()
    pause = Event()
    phases = []

    def phase(value):
        phases.append(value)
        if value == "paused":
            if move:
                fake.reports.append(HELD.replace("6,-6,2", "6.25,-6,2"))
            pause.clear()

    def plot():
        return run(fake, page, pause=pause, on_phase=phase,
                   on_progress=lambda n, _: pause.set() if n == 7 else None)

    if move:
        with pytest.raises(grbl.GrblError, match="pause position"):
            plot()
        assert b"~" not in fake.writes
    else:
        assert plot().state == "Idle"
        assert phases == ["running", "pausing", "paused", "resuming", "running"]
        assert fake.writes.count(b"!") == fake.writes.count(b"~") == 1
        assert fake.commands == list(grbl.build_gcode(page, grbl.GrblConfig(), (5, -5)))


def test_pause_at_last_return_accepts_verified_completion():
    fake = TrackingSerial()
    pause = Event()

    def finish_instead_of_holding(phase):
        if phase == "pausing":
            fake.held = False

    result = run(fake, PAGE, pause=pause, on_phase=finish_instead_of_holding,
                 on_progress=lambda *_: pause.set())
    assert result.state == "Idle"
    assert b"~" not in fake.writes
    assert fake.commands == list(grbl.build_gcode(PAGE, grbl.GrblConfig(), (5, -5)))


def test_pending_acks_survive_native_hold():
    page = Page(150, 183, (tuple((i / 10, 1.) for i in range(350)),))
    fake = TrackingSerial()
    pause = Event()
    deferred = []
    original_write = fake.write

    def write(data):
        length = original_write(data)
        if data == b"~":
            for ack in deferred:
                fake.reply(ack)
        elif fake.commands and not deferred:
            # A planner-full controller acknowledges the rest only after cycle start.
            count = len(fake.outstanding) - 1
            assert count > 0
            del fake.replies[-4 * count:]
            deferred.extend(["ok"] * count)
        return length

    def phase(value):
        if value == "paused":
            assert fake.outstanding
            fake.clock += 180
            pause.clear()

    fake.write = write
    result = run(fake, page, pause=pause, on_phase=phase,
                 on_progress=lambda n, _: pause.set() if n == 1 else None)
    assert result.state == "Idle" and not fake.outstanding
    assert fake.writes.count(b"~") == 1
    assert fake.commands == list(grbl.build_gcode(page, grbl.GrblConfig(), (5, -5)))
