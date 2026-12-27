"""GRBL 1.1 serial control for the pen plotter."""

import math
import re
import time
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from threading import Event
from typing import Literal

import serial
from serial.tools import list_ports as serial_ports

from .tracking import PathTracker, Trace, portion, tail
from .model import DEFAULT_PEN_LIFT_MM, MAX_PEN_LIFT_MM, Page, Point, Stroke, Strokes


class GrblError(RuntimeError):
    pass


class GrblCancelled(GrblError):
    def __init__(self, message: str, *, queue_cleared: bool = False):
        super().__init__(message)
        self.queue_cleared = queue_cleared


class _GrblRestarted(GrblError):
    pass


@dataclass
class GrblConfig:
    port: str = "COM7"
    baud: int = 115200
    feed_mm_min: float = 4000
    z_feed_mm_min: float = 10000
    pen_up_mm: float = 0.0
    pen_down_mm: float = 2.0
    travel_x_mm: float = 200
    travel_y_mm: float = 200
    buffer_bytes: int = 320
    report_units: Literal["mm", "inch"] = "mm"
    pen_lift_mm: float = DEFAULT_PEN_LIFT_MM


Position = tuple[float, float, float]
Cancel = Callable[[], bool] | Event | None
PlotPhase = Literal["running", "pausing", "paused", "parked", "resuming"]


@dataclass(frozen=True)
class ControllerStatus:
    state: str
    mpos: Position
    wpos: Position


_MAX_WINDOW = 320
_MAX_COMMAND_BYTES = 80
_PLANNER_FREE = 15
_POLL_INTERVAL = 0.2
_ACK_TIMEOUT = 2.4
_STATUS_TIMEOUT = 1.8
_FINISH_TIMEOUT = 30.0
_HOLD_TIMEOUT = 4.0
_MAX_PAUSE_LINES = 48
_MAX_PAUSE_DRAW_SECONDS = .35
_POSITION_TOL = 0.03
_ENVELOPE_TOL = 0.04
_OFFSET_TOL = 0.01


def list_ports() -> list[tuple[str, str]]:
    return [(port.device, port.description) for port in serial_ports.comports()]


def _finite(value: float, label: str) -> float:
    if not math.isfinite(value):
        raise GrblError(f"{label} must be finite.")
    return value


def _positive(value: float, label: str) -> None:
    if _finite(value, label) <= 0:
        raise GrblError(f"{label} must be positive.")


def _xy_number(value: float) -> str:
    formatted = f"{value:.3f}"
    return "0.000" if formatted == "-0.000" else formatted


def _number(value: float, *, decimal: bool = False) -> str:
    formatted = _xy_number(value).rstrip("0").rstrip(".")
    if decimal and "." not in formatted:
        formatted += ".0"
    return formatted


def _pen_positions(config: GrblConfig) -> tuple[float, float, float]:
    reference = float(_xy_number(_finite(config.pen_up_mm, "Pen reference Z")))
    down = float(_xy_number(_finite(config.pen_down_mm, "Pen-down Z")))
    lift = _finite(config.pen_lift_mm, "Pen lift")
    if not 0 <= lift <= MAX_PEN_LIFT_MM:
        raise GrblError(f"Pen lift must be between 0 and {MAX_PEN_LIFT_MM:g} mm.")
    if down <= reference:
        raise GrblError("Pen-down Z must be greater than the pen reference Z at 0.001 mm resolution.")
    return reference, float(_xy_number(reference - lift)), down


def _feed_word(value: float) -> str:
    _positive(value, "Feed rate")
    word = _number(value)
    if word == "0":
        raise GrblError("Feed rate rounds to zero.")
    return f"F{word}"


def _page_strokes(page: Page, config: GrblConfig) -> Strokes:
    _positive(page.width_mm, "Paper width")
    _positive(page.height_mm, "Paper height")
    _positive(config.travel_x_mm, "X travel")
    _positive(config.travel_y_mm, "Y travel")
    origin_x, origin_y = page.origin_mm
    if origin_x not in (0, page.width_mm) or origin_y not in (0, page.height_mm):
        raise GrblError("The plotting origin must be a corner of the physical page.")
    strokes = tuple(stroke for stroke in page.strokes if stroke)
    for index, stroke in enumerate(strokes, 1):
        for x, y in stroke:
            _finite(x, "Point X")
            _finite(y, "Point Y")
            if not (0 <= x <= page.width_mm and 0 <= y <= page.height_mm
                    and abs(x - origin_x) <= config.travel_x_mm and abs(y - origin_y) <= config.travel_y_mm):
                raise GrblError(f"Stroke {index} has a point outside the paper or configured travel: ({x}, {y}).")
    return tuple(tuple((x - origin_x, y - origin_y) for x, y in stroke) for stroke in strokes)


# Command count -> (raised work position, incoming stroke). Counts include
# commands already in the controller, even if their ok is still in flight.
_Lifts = dict[int, tuple[Position, Stroke]]


def _next_lift(lifts: _Lifts, sent: int, feed: float) -> tuple[int, Position] | None:
    # Bound extra drawing after a pause request. Long paths use GRBL feed hold.
    for stop in range(sent, sent + _MAX_PAUSE_LINES + 1):
        if stop in lifts:
            position, stroke = lifts[stop]
            remaining = stop - sent  # includes the final pen-up command
            if remaining > 1:
                points = stroke[-remaining:]
                distance = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
                if distance > feed * _MAX_PAUSE_DRAW_SECONDS / 60:
                    return None
            return stop, position
    return None


def _page_program(strokes: Strokes, config: GrblConfig, origin_xy: Point,
                  lifts: _Lifts | None = None) -> tuple[str, ...]:
    ox, oy = origin_xy
    _finite(ox, "Origin X")
    _finite(oy, "Origin Y")
    reference, up, down = _pen_positions(config)
    feed = _feed_word(config.feed_mm_min)
    z_feed = _feed_word(config.z_feed_mm_min)
    pen_up = f"G1G90 Z{_number(up, decimal=True)}{z_feed}"
    pen_down = f"G1G90 Z{_number(down, decimal=True)}{z_feed}"

    def xy(point: Point) -> str:
        x = _finite(ox + point[0], "Work X")
        y = _finite(oy - point[1], "Work Y")
        return f"X{_xy_number(x)}Y{_xy_number(y)}"

    def record_lift(point: Point, stroke: Stroke = ()) -> None:
        if lifts is not None:
            lifts[len(lines)] = ((ox + point[0], oy - point[1], up), stroke)

    lines = ["G21", "G90", feed, pen_up, pen_up]
    record_lift((0, 0))
    for stroke in strokes:
        lines.append(f"G0 {xy(stroke[0])}{feed}")
        record_lift(stroke[0])
        lines.append(pen_down)
        lines.extend(f"G1 {xy(point)}{feed}" for point in stroke[1:])
        lines.append(pen_up)
        record_lift(stroke[-1], stroke)
    lines.append(f"G90G0 {xy((0, 0))}")
    if up != reference:
        lines.append(f"G1G90 Z{_number(reference, decimal=True)}{z_feed}")
    return tuple(lines)


def build_gcode(page: Page, config: GrblConfig, origin_xy: Point = (0, 0)) -> tuple[str, ...]:
    """Build the vendor-style program in work coordinates, in millimeters."""
    return _page_program(_page_strokes(page, config), config, origin_xy)


@dataclass(frozen=True)
class _Report:
    state: str
    mpos: Position | None
    wpos: Position | None
    wco: Position | None
    buffer: tuple[int, int] | None


def _position(value: str, label: str, scale: float) -> Position:
    try:
        x, y, z = (float(part) * scale for part in value.split(","))
    except ValueError as exc:
        raise GrblError(f"Invalid GRBL {label}: {value!r}.") from exc
    return _finite(x, label), _finite(y, label), _finite(z, label)


def _parse_report(message: str, scale: float) -> _Report:
    state, *entries = message[1:-1].split("|")
    if not re.fullmatch(r"[A-Za-z]+(?::[0-9]+)?", state):
        raise GrblError(f"Invalid GRBL state: {message!r}.")
    fields = {}
    for entry in entries:
        name, separator, value = entry.partition(":")
        if not separator or name in fields:
            raise GrblError(f"Invalid GRBL status field: {entry!r}.")
        fields[name] = value
    positions = {
        name: _position(fields[name], name, scale) if name in fields else None
        for name in ("MPos", "WPos", "WCO")
    }
    if positions["MPos"] is None and positions["WPos"] is None:
        raise GrblError(f"GRBL reported no position: {message!r}.")
    buffer = None
    if "Bf" in fields:
        if not re.fullmatch(r"[0-9]+,[0-9]+", fields["Bf"]):
            raise GrblError(f"Invalid GRBL buffer status: {fields['Bf']!r}.")
        planner, rx = map(int, fields["Bf"].split(","))
        buffer = planner, rx
    return _Report(state, positions["MPos"], positions["WPos"], positions["WCO"], buffer)


def _add(a: Position, b: Position) -> Position:
    return a[0] + b[0], a[1] + b[1], a[2] + b[2]


def _subtract(a: Position, b: Position) -> Position:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _near(a: Position, b: Position, tolerance: float = _POSITION_TOL) -> bool:
    return all(abs(delta) <= tolerance for delta in _subtract(a, b))


def _status(report: _Report, offset: Position) -> ControllerStatus:
    if report.wco is not None and not _near(report.wco, offset, _OFFSET_TOL):
        raise GrblError("GRBL work coordinate offset changed during motion.")
    mpos, wpos = report.mpos, report.wpos
    if mpos is None:
        mpos = _add(wpos, offset)
    elif wpos is None:
        wpos = _subtract(mpos, offset)
    elif not _near(_subtract(mpos, wpos), offset, _OFFSET_TOL):
        raise GrblError("GRBL reported inconsistent machine and work positions.")
    if not all(math.isfinite(value) for value in (*mpos, *wpos)):
        raise GrblError("GRBL calculated position is out of range.")
    return ControllerStatus(report.state, mpos, wpos)


def _check_cancel(cancel: Cancel) -> None:
    if cancel is None:
        return
    requested = cancel() if callable(cancel) else cancel.is_set()
    if requested:
        raise GrblCancelled("Plot cancelled.")


class _Link:
    def __init__(self, port: serial.Serial):
        self.port = port
        self.incoming = bytearray()

    def send(self, data: bytes) -> None:
        if self.port.write(data) != len(data):
            raise GrblError("Incomplete GRBL serial write.")

    def _pop_message(self) -> str | None:
        while self.incoming:
            end = self.incoming.find(b"\n")
            if self.incoming.startswith(b"<"):
                closing = self.incoming.find(b">")
                if closing >= 0 and (end < 0 or closing < end):
                    end = closing
            if end < 0:
                if len(self.incoming) > 4096:
                    raise GrblError("Unterminated GRBL response.")
                return None
            raw = self.incoming[:end + 1].strip()
            del self.incoming[:end + 1]
            if raw:
                message = raw.decode("ascii")
                if message.lower().startswith("grbl "):
                    raise _GrblRestarted(f"Controller reported {message}.")
                if message.lower().startswith(("error:", "alarm:")):
                    raise GrblError(f"Controller reported {message}.")
                if message.startswith("<") and not message.endswith(">"):
                    raise GrblError(f"Unterminated GRBL status: {message!r}.")
                return message
        return None

    def read(self, *, wait: bool) -> str | None:
        message = self._pop_message()
        while message is None:
            size = min(self.port.in_waiting, 4096)
            if not size and not wait:
                break
            data = self.port.read(size or 1)
            if not data:
                break
            self.incoming.extend(data)
            message = self._pop_message()
            wait = False
        return message

    def request(self, command: bytes, cancel: Cancel = None) -> list[str]:
        _check_cancel(cancel)
        self.send(command)
        deadline = time.monotonic() + _STATUS_TIMEOUT
        replies = []
        while time.monotonic() < deadline:
            _check_cancel(cancel)
            message = self.read(wait=True)
            if message is None:
                continue
            if command == b"?" and message.startswith("<"):
                return [message]
            if command != b"?" and message == "ok":
                return replies
            if message == "ok":
                raise GrblError("Unexpected GRBL acknowledgment before motion.")
            if not message.startswith("<"):
                replies.append(message)
        raise GrblError(f"Timed out waiting for GRBL {command.decode('ascii').strip()}.")


@contextmanager
def _connect(config: GrblConfig, serial_factory=None):
    if not config.port or not isinstance(config.baud, int) or config.baud <= 0:
        raise GrblError("A serial port and positive baud rate are required.")
    factory = serial.Serial if serial_factory is None else serial_factory
    try:
        port = factory(port=None, baudrate=config.baud, timeout=0.02, write_timeout=0.5)
        try:
            port.port = config.port
            port.dtr = False
            port.rts = False
            port.open()
            yield _Link(port)
        finally:
            with suppress(OSError):
                port.close()
    except (OSError, ValueError) as exc:
        raise GrblError(f"GRBL serial communication on {config.port}: {exc}") from exc


def _parser_modes(link: _Link, cancel: Cancel) -> set[str]:
    for message in link.request(b"$G\n", cancel):
        if message.startswith("[GC:") and message.endswith("]"):
            return set(message[4:-1].split())
    raise GrblError("Cannot verify GRBL parser modes ($G).")


def _offset_from_parameters(link: _Link, scale: float, modes: set[str], cancel: Cancel) -> Position:
    systems = modes.intersection({"G54", "G55", "G56", "G57", "G58", "G59"})
    if len(systems) != 1:
        raise GrblError("Cannot verify the active GRBL work coordinate system.")
    system = systems.pop()
    values = {}
    for message in link.request(b"$#\n", cancel):
        if message.startswith("[") and message.endswith("]"):
            key, _, value = message[1:-1].partition(":")
            values[key] = value
    try:
        fixture = _position(values[system], system, scale)
        g92 = _position(values["G92"], "G92", scale)
        tlo = _finite(float(values["TLO"]) * scale, "TLO")
    except (KeyError, ValueError) as exc:
        raise GrblError(f"Cannot verify GRBL work offsets ({system}, G92, TLO).") from exc
    return _add(_add(fixture, g92), (0.0, 0.0, tlo))


def _check_idle(report: _Report) -> None:
    if report.state != "Idle":
        raise GrblError(f"Expected GRBL Idle, got {report.state}.")
    if report.buffer is not None and report.buffer[0] != _PLANNER_FREE:
        raise GrblError(f"GRBL planner is not confirmed empty ({report.buffer[0]} blocks free).")


def _initial_status(
    link: _Link, scale: float, cancel: Cancel = None, *, for_motion: bool = False,
) -> tuple[ControllerStatus, Position, tuple[int, int] | None]:
    message, = link.request(b"?", cancel)
    report = _parse_report(message, scale)
    if for_motion:
        _check_idle(report)
    offset = report.wco
    if offset is None and report.mpos is not None and report.wpos is not None:
        offset = _subtract(report.mpos, report.wpos)
    if for_motion or offset is None:
        modes = _parser_modes(link, cancel)
        if for_motion and not {"G94", "M5", "M9"}.issubset(modes):
            raise GrblError("Motion requires GRBL modes G94, M5 and M9.")
        if offset is None:
            offset = _offset_from_parameters(link, scale, modes, cancel)
    return _status(report, offset), offset, report.buffer


def _report_scale(config: GrblConfig) -> float:
    # The vendor controller reports millimeters even with $13=1.
    if config.report_units == "mm":
        return 1.0
    if config.report_units == "inch":
        return 25.4
    raise GrblError("Report units must be 'mm' or 'inch'.")


def query_controller(config: GrblConfig) -> ControllerStatus:
    """Read the current controller state and machine/work positions in mm."""
    scale = _report_scale(config)
    with _connect(config) as link:
        status, _, _ = _initial_status(link, scale)
        return status


def read_reference(config: GrblConfig, *, cancel=None, serial_factory=None) -> ControllerStatus:
    """Record a manually aligned paper corner only on an idle, empty planner."""
    with _connect(config, serial_factory) as link:
        status, _, _ = _initial_status(link, _report_scale(config), cancel, for_motion=True)
        return status


def _window(config: GrblConfig) -> int:
    if type(config.buffer_bytes) is not int or config.buffer_bytes <= 0:
        raise GrblError("The serial window must be a positive integer number of bytes.")
    return min(config.buffer_bytes, _MAX_WINDOW)


def _encode(lines: tuple[str, ...], window: int) -> tuple[bytes, ...]:
    commands = tuple(f"{line}\n".encode("ascii") for line in lines)
    if any(len(command) > min(window, _MAX_COMMAND_BYTES) for command in commands):
        raise GrblError("A G-code command exceeds the available serial window or GRBL line limit.")
    return commands


@dataclass(frozen=True)
class _Motion:
    offset: Position
    scale: float
    start: Position
    end: Position
    low: Position
    high: Position
    running_state: str = "Run"

    def check(self, report: _Report, *, holding: bool = False) -> ControllerStatus:
        states = ("Idle", self.running_state, "Hold:0", "Hold:1") if holding else ("Idle", self.running_state)
        if report.state not in states:
            raise GrblError(f"Unexpected GRBL state during motion: {report.state}.")
        status = _status(report, self.offset)
        delta = _subtract(status.mpos, self.start)
        if any(
            not lo - _ENVELOPE_TOL <= value <= hi + _ENVELOPE_TOL
            for lo, value, hi in zip(self.low, delta, self.high)
        ):
            raise GrblError(f"GRBL position outside the motion envelope: {status.mpos}.")
        return status


def _clear_cancelled_plot(link: _Link, scale: float, *, startup_empty: bool) -> _Report:
    link.send(b"!")
    if not startup_empty:
        raise GrblError("Feed hold sent. GRBL startup blocks are not confirmed empty. Reset skipped.")

    deadline = time.monotonic() + _HOLD_TIMEOUT
    next_poll = 0.0
    held = False
    while (now := time.monotonic()) < deadline:
        if now >= next_poll:
            link.send(b"?")
            next_poll = now + _POLL_INTERVAL
        message = link.read(wait=True)
        if message is not None and message.startswith("<"):
            held_report = _parse_report(message, scale)
            state = held_report.state
            if state == "Hold:0" and held:
                break
            if state not in ("Idle", "Run", "Hold:0", "Hold:1"):
                raise GrblError(f"Unexpected GRBL state while stopping: {state}.")
            held = state == "Hold:0"
    else:
        raise GrblError("Timed out waiting for GRBL to stop. Reset skipped.")

    link.send(b"\x18")
    deadline = time.monotonic() + _STATUS_TIMEOUT
    while time.monotonic() < deadline:
        try:
            link.read(wait=True)
        except _GrblRestarted:
            break
    else:
        raise GrblError("Timed out waiting for the GRBL reset banner.")

    message, = link.request(b"?")
    _check_idle(_parse_report(message, scale))
    return held_report


def _send_program(
    link: _Link,
    commands: tuple[bytes, ...],
    window: int,
    motion: _Motion,
    *,
    serial_buffer: tuple[int, int] | None,
    cancel: Cancel = None,
    on_progress: Callable[[int, int], None] | None = None,
    pause: Event | None = None,
    on_phase: Callable[[PlotPhase], None] | None = None,
    startup_empty: bool = False,
    lifts: _Lifts | None = None,
    feed: float = 0,
    on_status: Callable[[ControllerStatus, int, int, bool], None] | None = None,
) -> ControllerStatus:
    # With no Bf report, use the one-line-at-a-time GRBL protocol.
    reported_rx = serial_buffer[1] if serial_buffer is not None else None
    if reported_rx is not None:
        window = min(window, reported_rx)
    if any(len(command) > window for command in commands):
        raise GrblError("A G-code command exceeds the controller's reported RX space.")

    pending: deque[int] = deque()
    sent = accepted = occupied = 0
    total = len(commands)
    started = time.monotonic()
    next_poll = started + _POLL_INTERVAL
    last_ack = started
    poll_sent = None
    polled_after_acks = False
    motion_sent = False
    message = None
    completion = None
    phase: PlotPhase = "running"
    polled_phase = phase
    phase_deadline = None
    resume_ready = False
    resume_poll = False
    stop_at = total
    park_position = None
    held_position = None

    def set_phase(value: PlotPhase) -> None:
        nonlocal phase, phase_deadline, next_poll, resume_ready
        phase = value
        now = time.monotonic()
        waiting_for_hold = phase == "pausing" and park_position is None
        phase_deadline = now + _HOLD_TIMEOUT if waiting_for_hold or phase == "resuming" else None
        next_poll = now if phase == "resuming" else now + _POLL_INTERVAL
        resume_ready = False
        if on_phase is not None:
            on_phase(phase)

    try:
        set_phase("running")
        while True:
            _check_cancel(cancel)
            if message is None:
                message = link.read(wait=False)
            while message is not None:
                _check_cancel(cancel)
                if message == "ok":
                    if not pending:
                        raise GrblError("Unexpected GRBL acknowledgment during motion.")
                    occupied -= pending.popleft()
                    accepted += 1
                    last_ack = time.monotonic()
                    if on_progress is not None:
                        on_progress(accepted, total)
                elif message.startswith("<"):
                    report = _parse_report(message, motion.scale)
                    holding = phase != "running" and motion_sent and park_position is None
                    status = motion.check(report, holding=holding)
                    if on_status is not None:
                        verified_idle = (status.state == "Idle" and poll_sent is not None
                                         and polled_phase == phase and polled_after_acks)
                        on_status(status, accepted, sent, verified_idle)
                    if completion is not None and status.state != "Idle":
                        raise GrblError("GRBL reported motion after reaching Idle at the destination.")
                    if phase in ("paused", "parked"):
                        if status.state != ("Hold:0" if holding else "Idle"):
                            raise GrblError(f"GRBL left the confirmed pause: {status.state}.")
                        if not _near(status.mpos, held_position):
                            raise GrblError("GRBL pause position changed.")
                        if not holding:
                            _check_idle(report)
                    current_poll = poll_sent is not None and polled_phase == phase
                    if poll_sent is not None:
                        poll_sent = None
                    if current_poll:
                        if phase == "pausing" and park_position is not None:
                            if polled_after_acks and status.state == "Idle":
                                _check_idle(report)
                                if not _near(status.wpos, park_position):
                                    raise GrblError("GRBL did not reach the planned pause position.")
                                held_position = status.mpos
                                set_phase("parked")
                        elif phase == "pausing" and status.state == "Hold:0":
                            held_position = status.mpos
                            set_phase("paused")
                        elif phase in ("paused", "parked"):
                            resume_ready = resume_poll and not pause.is_set()
                        elif phase == "resuming" and status.state in ("Idle", motion.running_state):
                            last_ack = time.monotonic()
                            set_phase("running")
                        elif phase in ("running", "pausing") and polled_after_acks and status.state == "Idle":
                            # The final return can finish before a late hold takes effect.
                            _check_idle(report)
                            if not _near(status.mpos, motion.end):
                                raise GrblError(f"GRBL stopped away from the expected position: {status.mpos}.")
                            completion = status
                _check_cancel(cancel)
                message = link.read(wait=False)

            if completion is not None:
                return completion

            if phase == "running" and pause is not None and pause.is_set():
                _check_cancel(cancel)
                if motion_sent:
                    lift = _next_lift(lifts, sent, feed) if lifts else None
                    if lift is not None:
                        stop_at, park_position = lift
                    else:
                        link.send(b"!")
                    set_phase("pausing")
                else:
                    held_position = motion.start
                    set_phase("paused")
            elif phase in ("paused", "parked") and not pause.is_set():
                if not resume_ready:
                    # A reply already in flight when Continue was pressed cannot
                    # certify the current XYZ or the controller's hold state.
                    next_poll = 0.0
                else:
                    _check_cancel(cancel)
                    if phase == "paused" and motion_sent:
                        link.send(b"~")
                        set_phase("resuming")
                    else:
                        stop_at, park_position = total, None
                        last_ack = time.monotonic()
                        set_phase("resuming")
                        set_phase("running")

            now = time.monotonic()
            draining = phase == "pausing" and park_position is not None
            if phase == "running" or draining:
                if pending and now - last_ack >= _ACK_TIMEOUT:
                    raise GrblError("Timed out waiting for GRBL acknowledgments.")
                if accepted == stop_at and now - last_ack >= _FINISH_TIMEOUT:
                    raise GrblError("Timed out waiting for GRBL motion to finish.")
            if phase_deadline is not None and now >= phase_deadline:
                raise GrblError(f"Timed out waiting for GRBL to confirm {phase}.")
            if poll_sent is not None and now - poll_sent >= _STATUS_TIMEOUT:
                raise GrblError("Timed out waiting for GRBL motion status.")
            if poll_sent is None and now >= next_poll:
                link.send(b"?")
                poll_sent = now
                next_poll = now + _POLL_INTERVAL
                polled_after_acks = accepted == stop_at
                polled_phase = phase
                resume_poll = phase in ("paused", "parked") and not pause.is_set()

            if not draining and (phase != "running" or (pause is not None and pause.is_set())):
                message = link.read(wait=True)
                continue

            chunk = bytearray()
            while sent < stop_at and (reported_rx is not None or not pending):
                command = commands[sent]
                if occupied + len(command) > window:
                    break
                pending.append(len(command))
                occupied += len(command)
                chunk.extend(command)
                sent += 1
            if chunk:
                _check_cancel(cancel)
                if not motion_sent:
                    last_ack = time.monotonic()
                motion_sent = True
                link.send(bytes(chunk))
            message = link.read(wait=True)
    except GrblCancelled as exc:
        if phase == "parked":
            raise GrblCancelled("Stopped at confirmed pen lift.", queue_cleared=True) from exc
        if not motion_sent:
            raise
        try:
            held = _clear_cancelled_plot(link, motion.scale, startup_empty=startup_empty)
            if on_status is not None:
                on_status(motion.check(held, holding=True), accepted, sent, False)
        except GrblError as stop_error:
            raise GrblError(f"Could not clear cancelled plot: {stop_error}") from stop_error
        raise GrblCancelled("Plot stopped. Controller Idle and previous queue cleared.", queue_cleared=True) from exc
    except BaseException as exc:
        if not motion_sent:
            raise
        try:
            link.send(b"!")
            result = "Feed hold sent. Do not resume queued motion."
        except Exception as hold_error:
            result = f"Feed hold could not be sent ({hold_error}). Do not resume queued motion."
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise type(exc)(result) from exc
        raise GrblError(f"{exc} {result}") from exc


def stream_page(
    page: Page,
    config: GrblConfig,
    *,
    confirmed: bool = False,
    cancel: Cancel = None,
    on_progress: Callable[[int, int], None] | None = None,
    pause: Event | None = None,
    on_phase: Callable[[PlotPhase], None] | None = None,
    serial_factory=None,
    pause_at_lift: bool = False,
    on_trace: Callable[[Trace], None] | None = None,
    resume: Trace | None = None,
) -> ControllerStatus:
    """Plot from the confirmed pen-up XYZ. Progress counts accepted G-code lines.

    The desktop requests pause_at_lift to stop on a nearby raised waypoint.
    Direct callers retain immediate feed hold as the default.
    """
    if confirmed is not True:
        raise GrblError("Confirm the pen is aligned and the plot area is clear before streaming.")
    _check_cancel(cancel)
    config = replace(config)
    window = _window(config)
    scale = _report_scale(config)
    strokes = _page_strokes(page, config)
    if not strokes:
        raise GrblError("The page has no strokes to stream.")
    _encode(_page_program(strokes, config, (0, 0)), window)
    configured_reference, _, configured_down = _pen_positions(config)
    start = 0.0
    if resume is not None:
        start = resume.cursor
        try:
            strokes = portion(strokes, start, resume.limit)
        except ValueError as exc:
            raise GrblError("Invalid stroke range for recovery.") from exc

    with _connect(config, serial_factory) as link:
        initial, offset, buffer = _initial_status(link, scale, cancel, for_motion=True)
        if resume is not None:
            _check_recovery(page, config, resume, initial, offset, locked=True)
        origin = resume.origin if resume is not None else initial.wpos
        x, y, z = origin
        config = replace(config, pen_up_mm=z, pen_down_mm=z + (configured_down - configured_reference))
        reference, up, down = _pen_positions(config)
        end = (float(_xy_number(x)), float(_xy_number(y)), reference)
        motion = _bounds(initial, offset, scale, end, origin, strokes, up, down)
        lifts = {} if pause_at_lift and pause is not None else None
        commands = _encode(_page_program(strokes, config, (x, y), lifts), window)
        if lifts is not None:
            lifts[5] = ((*initial.wpos[:2], up), ())
        startup_empty = cancel is not None and set(link.request(b"$N\n", cancel)) == {"$N0=", "$N1="}
        observe = None
        if on_trace is not None:
            tracker = PathTracker(strokes, start, origin, offset, initial.wpos, up, down)

            def observe(status, accepted, sent, verified_idle=False):
                on_trace(tracker.observe(status.wpos, accepted, sent, verified_idle))

            observe(initial, 0, 0)
        return _send_program(
            link, commands, window, motion, serial_buffer=buffer, cancel=cancel, on_progress=on_progress,
            pause=pause, on_phase=on_phase, startup_empty=startup_empty, lifts=lifts, feed=config.feed_mm_min,
            on_status=observe,
        )


def _bounds(initial, offset, scale, end, origin, strokes, up, down):
    x, y, _ = origin
    a, b, c = initial.wpos
    low = [min(a, end[0]), min(b, end[1]), min(c, end[2], up)]
    high = [max(a, end[0]), max(b, end[1]), max(c, end[2], down)]
    for stroke in strokes:
        for dx, dy in stroke:
            low[0], high[0] = min(low[0], x+dx), max(high[0], x+dx)
            low[1], high[1] = min(low[1], y-dy), max(high[1], y-dy)
    return _Motion(offset, scale, initial.mpos, _add(end, offset),
                   _subtract(low, initial.wpos), _subtract(high, initial.wpos))


def _check_recovery(page, config, trace, initial, offset, *, locked):
    if not all(math.isfinite(v) for v in (*trace.origin, *trace.offset, *trace.actual)):
        raise GrblError("Invalid recovery position.")
    if not _near(trace.offset, offset, _OFFSET_TOL):
        raise GrblError("Recovery offset changed.")
    if locked and not _near(trace.actual, initial.wpos):
        raise GrblError("Recovery position changed.")
    ox, oy, oz = trace.origin
    ref, _, down = _pen_positions(config)
    for x, y, z in (initial.wpos, trace.actual):
        dx, dy = x - ox, oy - y
        px, py = dx + page.origin_mm[0], dy + page.origin_mm[1]
        tol = _ENVELOPE_TOL
        if not (-tol <= px <= page.width_mm + tol and -tol <= py <= page.height_mm + tol
                and abs(dx) <= config.travel_x_mm + tol and abs(dy) <= config.travel_y_mm + tol
                and -MAX_PEN_LIFT_MM - tol <= z - oz <= down - ref + tol):
            raise GrblError("Recovery position outside the motion envelope.")


def reposition(page: Page, config: GrblConfig, trace: Trace, *, target: Literal["home", "break", "seek"],
               confirmed=False, cancel=None, serial_factory=None) -> ControllerStatus:
    """Return to the reference corner or position above ink. Never lower onto paper."""
    if confirmed is not True or target not in ("home", "break", "seek"):
        raise GrblError("Confirm the recovery move first.")
    _check_cancel(cancel)
    strokes = _page_strokes(page, config)
    if not strokes or not 0 <= trace.cursor <= trace.limit <= len(strokes):
        raise GrblError("Invalid stroke range for recovery.")
    scale, window = _report_scale(config), _window(config)
    ox, oy, oz = trace.origin
    ref, _, down = _pen_positions(config)
    reference, up, _ = _pen_positions(replace(config, pen_up_mm=oz, pen_down_mm=oz + down - ref))
    if target == "home":
        x, y = ox, oy
    elif target == "break":
        x, y = trace.actual[:2]
    else:
        i = int(trace.cursor)
        dx, dy = (tail(strokes[i], trace.cursor-i)[0] if i < len(strokes) else strokes[-1][-1])
        x, y = ox+dx, oy-dy
    zfeed = _feed_word(config.z_feed_mm_min)
    lift = f"G1G90 Z{_number(up, decimal=True)}{zfeed}"
    lines = ["G21", "G90", lift, lift, f"G90G0 X{_xy_number(x)}Y{_xy_number(y)}"]
    if target == "home" and reference != up:
        lines.append(f"G1G90 Z{_number(reference, decimal=True)}{zfeed}")
    end = (x, y, reference if target == "home" else up)
    commands = _encode(tuple(lines), window)
    with _connect(config, serial_factory) as link:
        initial, offset, buffer = _initial_status(link, scale, cancel, for_motion=True)
        _check_recovery(page, config, trace, initial, offset, locked=target == "seek")
        motion = _bounds(initial, offset, scale, end, trace.origin, (), up, end[2])
        startup_empty = cancel is not None and set(link.request(b"$N\n", cancel)) == {"$N0=", "$N1="}
        return _send_program(link, commands, window, motion, serial_buffer=buffer, cancel=cancel,
                             startup_empty=startup_empty)


def jog_xy(config: GrblConfig, dx_mm: float, dy_mm: float, *, confirmed: bool = False) -> ControllerStatus:
    """Jog up to 5 mm per axis in paper coordinates with the pen raised."""
    if confirmed is not True:
        raise GrblError("Confirm clearance for the pen-up jog before moving.")
    config = replace(config)
    _positive(config.travel_x_mm, "X travel")
    _positive(config.travel_y_mm, "Y travel")
    for delta, travel, axis in ((dx_mm, config.travel_x_mm, "X"), (dy_mm, config.travel_y_mm, "Y")):
        if abs(_finite(delta, f"Jog {axis}")) > min(5.0, travel):
            raise GrblError(f"Jog {axis} exceeds 5 mm or configured travel.")
    dx, dy = float(_xy_number(dx_mm)), float(_xy_number(-dy_mm))
    if dx == dy == 0:
        raise GrblError("The jog must move at least 0.001 mm.")
    window = _window(config)
    scale = _report_scale(config)
    feed = _feed_word(config.feed_mm_min)
    commands = _encode((f"$J=G91 G21 X{_xy_number(dx)}Y{_xy_number(dy)}{feed}",), window)
    with _connect(config) as link:
        initial, offset, buffer = _initial_status(link, scale, for_motion=True)
        motion = _Motion(
            offset, scale, initial.mpos, _add(initial.mpos, (dx, dy, 0.0)),
            (min(0.0, dx), min(0.0, dy), 0.0),
            (max(0.0, dx), max(0.0, dy), 0.0), "Jog",
        )
        return _send_program(link, commands, window, motion, serial_buffer=buffer)
