import unittest
from collections import deque
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from wordplotter import grbl
from wordplotter.model import Page, rotate_page


FIRST = "<Idle|MPos:-75,-80,4|Bf:15,512|WCO:-80,-75,4>"
FINAL = "<Idle|MPos:-75,-80,4|Bf:15,512>"
RUNNING = "<Run|WPos:6,-6,2|Bf:0,20>"
HELD = "<Hold:0|WPos:6,-6,2|Bf:0,20>"
RESET_IDLE = "<Idle|MPos:-74,-81,6|Bf:15,512|WCO:-80,-75,4>"
STARTUP = "$N0=\r\n$N1="
MODES = "[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F4000 S0]"
PAGE = Page(210, 297, (((0.493, 2.032), (0.557, 2.191), (1.1, 3.2)),))


class FakeSerial:
    def __init__(self, first=FIRST, *, reports=(), expected_lines=0, fragment=7):
        self.port = None
        self.dtr = self.rts = True
        self.opened = self.closed = False
        self.first = first
        self.reports = deque(reports)
        self.expected_lines = expected_lines
        self.fragment = fragment
        self.writes = []
        self.commands = []
        self.polls = []
        self.replies = bytearray()
        self.read_line = bytearray()
        self.outstanding = deque()
        self.peak = 0
        self.clock = 0.0
        self.modes = MODES
        self.params = "[G54:-81,-77,1]\r\n[G92:1,2,1]\r\n[TLO:2]"
        self.settings = "$13=1"
        self.response = "ok"
        self.held = False
        self.startup = STARTUP
        self.reset_banner = "Grbl 1.1f.20240527 ['$' for help]"
        self.reset_report = RESET_IDLE
        self.after_reset = False
        self.session_start = 0

    def factory(self, *, port, baudrate, timeout, write_timeout):
        assert port is None and (not self.opened or self.closed)
        assert baudrate == 115200 and timeout > 0 and write_timeout > 0
        return self

    def open(self):
        assert self.port == "COM7" and self.dtr is False and self.rts is False
        self.opened = True
        self.closed = False
        self.session_start = len(self.polls)

    def close(self):
        self.closed = True

    def reply(self, message):
        if message is not None:
            self.replies.extend(f"{message}\r\n".encode("ascii"))

    def write(self, data):
        assert self.opened and not self.closed
        assert isinstance(data, bytes)
        self.writes.append(data)
        if data == b"?":
            self.polls.append((self.clock, len(self.commands)))
            if self.after_reset:
                self.after_reset = False
                self.reply(self.reset_report)
            elif len(self.polls) == self.session_start + 1:
                self.reply(self.first)
            elif self.reports:
                self.reply(self.reports.popleft())
            elif self.held:
                self.reply(HELD)
            else:
                self.reply(RUNNING if len(self.commands) < self.expected_lines else FINAL)
        elif data in (b"$G\n", b"$#\n", b"$$\n", b"$N\n"):
            self.reply({b"$G\n": self.modes, b"$#\n": self.params, b"$$\n": self.settings, b"$N\n": self.startup}[data])
            self.reply("ok")
        elif data == b"\x18":
            assert self.held
            self.held = False
            self.outstanding.clear()
            self.reply(self.reset_banner)
            self.first = self.reset_report
            self.after_reset = True
        elif data in (b"!", b"~"):
            self.held = data == b"!"
        else:
            assert data.endswith(b"\n")
            for command in data.decode("ascii").splitlines():
                self.commands.append(command)
                self.outstanding.append(len(command) + 1)
                self.peak = max(self.peak, sum(self.outstanding))
                self.reply(self.response)
        return len(data)

    @property
    def in_waiting(self):
        return len(self.replies)

    def read(self, size):
        count = min(size, self.fragment, len(self.replies))
        self.clock += 0.005 if count else 0.02
        data = bytes(self.replies[:count])
        del self.replies[:count]
        for byte in data:
            if byte == 10:
                if self.read_line.strip() == b"ok" and self.outstanding:
                    self.outstanding.popleft()
                self.read_line.clear()
            else:
                self.read_line.append(byte)
        return data


class GrblTests(unittest.TestCase):
    def setUp(self):
        self.config = grbl.GrblConfig()
        # Even a test that forgets to inject a port must never reach hardware.
        no_hardware = patch.object(grbl.serial, "Serial", side_effect=AssertionError("Real serial forbidden"))
        no_hardware.start()
        self.addCleanup(no_hardware.stop)

    def stream(self, fake, page=PAGE, **kwargs):
        with patch.object(grbl.time, "monotonic", side_effect=lambda: fake.clock):
            return grbl.stream_page(page, self.config, confirmed=True, serial_factory=fake.factory, **kwargs)

    def query(self, fake):
        with patch.object(grbl.serial, "Serial", side_effect=fake.factory):
            with patch.object(grbl.time, "monotonic", side_effect=lambda: fake.clock):
                return grbl.query_controller(self.config)

    def jog(self, fake, dx, dy):
        with patch.object(grbl.serial, "Serial", side_effect=fake.factory):
            with patch.object(grbl.time, "monotonic", side_effect=lambda: fake.clock):
                return grbl.jog_xy(self.config, dx, dy, confirmed=True)

    def test_list_ports(self):
        devices = [SimpleNamespace(device="COM7", description="USB-SERIAL CH340")]
        with patch.object(grbl.serial_ports, "comports", return_value=devices):
            self.assertEqual(grbl.list_ports(), [("COM7", "USB-SERIAL CH340")])

    def test_build_vendor_sequence_with_work_origin(self):
        self.config.pen_lift_mm = 0
        self.assertEqual(grbl.build_gcode(PAGE, self.config, (5, -5)), (
            "G21", "G90", "F4000", "G1G90 Z0.0F10000", "G1G90 Z0.0F10000",
            "G0 X5.493Y-7.032F4000", "G1G90 Z2.0F10000", "G1 X5.557Y-7.191F4000",
            "G1 X6.100Y-8.200F4000", "G1G90 Z0.0F10000", "G90G0 X5.000Y-5.000",
        ))

    def test_confirmation_cancel_and_full_page_validation_precede_port_open(self):
        factory = Mock(side_effect=AssertionError("Must validate before opening"))
        with self.assertRaisesRegex(grbl.GrblError, "Confirm"):
            grbl.stream_page(PAGE, self.config, serial_factory=factory)
        cancel = Event()
        cancel.set()
        with self.assertRaises(grbl.GrblCancelled):
            grbl.stream_page(PAGE, self.config, confirmed=True, cancel=cancel, serial_factory=factory)
        for point in ((201, 4), (1, -0.01), (1, 11), (float("nan"), 1), (1, float("inf"))):
            with self.subTest(point=point):
                bad = Page(210, 10, PAGE.strokes + ((point,),))
                with self.assertRaises(grbl.GrblError):
                    grbl.stream_page(bad, self.config, confirmed=True, serial_factory=factory)
        factory.assert_not_called()

    def test_stream_from_right_bottom_observes_negative_x_and_positive_y(self):
        page = rotate_page(PAGE, 180)
        code = grbl.build_gcode(page, self.config, (5, -5))
        fake = FakeSerial(reports=("<Run|WPos:4,-3,2|Bf:0,20>", FINAL), expected_lines=len(code))
        status = self.stream(fake, page)
        self.assertIn("G0 X4.507Y-2.968F4000", fake.commands)
        self.assertEqual(tuple(fake.commands), code)
        self.assertEqual(status.mpos, (-75, -80, 4))

    def test_query_uses_vendor_millimeters_even_when_firmware_setting_is_one(self):
        for first in (FIRST, "<Idle|MPos:-75,-80,4|Bf:15,512>"):
            with self.subTest(first=first):
                fake = FakeSerial(first)
                self.assertEqual(fake.settings, "$13=1")
                self.assertEqual(self.config.report_units, "mm")
                status = self.query(fake)
                self.assertEqual(status, grbl.ControllerStatus("Idle", (-75, -80, 4), (5, -5, 0)))
                expected = [b"?"] if first == FIRST else [b"?", b"$G\n", b"$#\n"]
                self.assertEqual(fake.writes, expected)
                self.assertTrue(fake.closed)

    def test_query_explicit_inches_and_work_position_status(self):
        fake = FakeSerial("<Hold:0|WPos:0.5,-0.25,0|WCO:1,2,3>")
        self.config.report_units = "inch"
        status = self.query(fake)
        self.assertEqual(status.state, "Hold:0")
        for actual, expected in zip(status.mpos, (38.1, 44.45, 76.2)):
            self.assertAlmostEqual(actual, expected)
        self.assertEqual(status.wpos, (12.7, -6.35, 0))

    def test_preflight_checks_idle_planner_and_modes(self):
        for frame, message in (
            (FIRST.replace("Idle", "Run"), "Expected GRBL Idle"),
            (FIRST.replace("Idle", "Hold:0"), "Expected GRBL Idle"),
            (FIRST.replace("15,512", "14,512"), "planner"),
            (FIRST.replace("15,512", "15,8"), "reported RX space"),
            (FIRST.replace("15,512", "15,oops"), "buffer status"),
        ):
            with self.subTest(frame=frame):
                fake = FakeSerial(frame)
                with self.assertRaisesRegex(grbl.GrblError, message):
                    self.stream(fake)
                self.assertFalse(fake.commands)
                self.assertNotIn(b"!", fake.writes)
                self.assertNotIn(b"~", fake.writes)
                self.assertTrue(fake.closed)
        fake = FakeSerial()
        fake.modes = MODES.replace("G94", "G93")
        with self.assertRaisesRegex(grbl.GrblError, "G94"):
            self.stream(fake)
        self.assertFalse(fake.commands)

    def test_plot_uses_confirmed_pen_up_height_with_nonzero_work_offset(self):
        initial = "<Idle|MPos:0,0,0|Bf:15,512|WCO:17.494,-12.838,2>"
        for lift, above in ((0.8, "-2.8"), (1.5, "-3.5")):
            with self.subTest(lift=lift):
                if lift != 0.8:
                    self.config.pen_lift_mm = lift
                fake = FakeSerial(initial, reports=[f"<Run|MPos:1,-2,{-lift}>", "<Idle|MPos:0,0,0|Bf:15,512>"])
                status = self.stream(fake)
                up = f"G1G90 Z{above}F10000"
                heights = [line for line in fake.commands if " Z" in line]
                self.assertEqual(heights, [up, up, "G1G90 Z0.0F10000", up, "G1G90 Z-2.0F10000"])
                self.assertEqual(status.wpos, (-17.494, 12.838, -2.0))
                self.assertEqual(fake.commands[-2:], ["G90G0 X-17.494Y12.838", "G1G90 Z-2.0F10000"])
                self.assertNotIn(b"!", fake.writes)

    def test_stream_interleaves_status_limits_bytes_and_completes(self):
        page = Page(210, 297, PAGE.strokes * 30)
        expected = list(grbl.build_gcode(page, self.config, (5, -5)))
        self.config.buffer_bytes = 999
        for rx, limit in ((512, 320), (128, 128)):
            with self.subTest(rx=rx):
                fake = FakeSerial(FIRST.replace("15,512", f"15,{rx}"), expected_lines=len(expected), fragment=3)
                progress = []
                status = self.stream(fake, page, on_progress=lambda n, total: progress.append((n, total)))
                self.assertEqual(fake.commands, expected)
                self.assertEqual(progress, [(n, len(expected)) for n in range(1, len(expected) + 1)])
                self.assertGreater(fake.peak, limit - 30)
                self.assertLessEqual(fake.peak, limit)
                self.assertTrue(any(0 < sent < len(expected) for _, sent in fake.polls))
                for (prior, _), (later, _) in zip(fake.polls[1:], fake.polls[2:]):
                    self.assertGreaterEqual(later - prior, 0.2 - 1e-9)
                self.assertEqual(fake.polls[-1][1], len(expected))
                self.assertEqual(status, grbl.ControllerStatus("Idle", (-75, -80, 4), (5, -5, 0)))
                self.assertTrue(fake.closed)
                self.assertNotIn(b"$$\n", fake.writes)
                self.assertNotIn(b"!", fake.writes)

    def test_stream_without_buffer_report_and_with_offset_queries(self):
        fake = FakeSerial("<Idle|MPos:-75,-80,4>", reports=[RUNNING, FINAL])
        self.assertEqual(self.stream(fake).state, "Idle")
        self.assertEqual(fake.writes[:3], [b"?", b"$G\n", b"$#\n"])
        expected = grbl.build_gcode(PAGE, self.config, (5, -5))
        self.assertEqual(fake.commands, list(expected))
        self.assertEqual(fake.peak, max(map(len, expected)) + 1)
        self.assertGreaterEqual(len(fake.polls), 3)
        # The same millimeter offset is used throughout, even in WPos-only reports.
        self.assertEqual(fake.settings, "$13=1")

    def test_cancel_waits_for_hold_clears_queue_and_allows_next_page(self):
        cancel = Event()
        fake = FakeSerial(reports=[HELD.replace("Hold:0", "Hold:1"), HELD, HELD])
        with self.assertRaises(grbl.GrblCancelled) as stopped:
            self.stream(fake, Page(210, 297, PAGE.strokes * 20), cancel=cancel,
                        on_progress=lambda *_: cancel.set())
        self.assertTrue(stopped.exception.queue_cleared)
        self.assertEqual(fake.writes[:3], [b"?", b"$G\n", b"$N\n"])
        self.assertEqual(fake.writes[4:], [b"!", b"?", b"?", b"?", b"\x18", b"?"])
        self.assertTrue(fake.closed)
        self.assertFalse(fake.outstanding)
        last_command = len(fake.commands)
        fake.reports.append(RESET_IDLE)
        self.assertEqual(self.stream(fake).mpos, (-74, -81, 6))
        self.assertEqual(fake.commands[last_command + 3], "G1G90 Z1.2F10000")
        self.assertEqual(fake.writes.count(b"\x18"), 1)
        self.assertNotIn(b"~", fake.writes)

    def test_stop_requires_blank_startup_lines_and_confirmed_hold(self):
        for fake, message in (
            (FakeSerial(reports=[HELD.replace("Hold:0", "Hold:1")] * 25), "waiting for GRBL to stop"),
            (FakeSerial(reports=[HELD, RUNNING, HELD.replace("Hold:0", "Door:0")]), "Door:0"),
        ):
            with self.subTest(message=message):
                cancel = Event()
                with self.assertRaisesRegex(grbl.GrblError, message):
                    self.stream(fake, cancel=cancel, on_progress=lambda *_: cancel.set())
                self.assertIn(b"!", fake.writes)
                self.assertNotIn(b"\x18", fake.writes)
                self.assertNotIn(b"~", fake.writes)
        fake = FakeSerial()
        fake.startup = "$N0=G0 X10\r\n$N1="
        cancel = Event()
        with self.assertRaisesRegex(grbl.GrblError, "startup blocks"):
            self.stream(fake, cancel=cancel, on_progress=lambda *_: cancel.set())
        self.assertEqual(fake.writes[-1], b"!")
        self.assertNotIn(b"\x18", fake.writes)

    def test_reset_failure_does_not_unlock_or_resume(self):
        for banner, report, message in (
            (None, RESET_IDLE, "reset banner"),
            ("Grbl 1.1f", RESET_IDLE.replace("Idle", "Alarm"), "got Alarm"),
            ("Grbl 1.1f", RESET_IDLE.replace("15,512", "0,512"), "planner"),
        ):
            with self.subTest(message=message):
                cancel = Event()
                fake = FakeSerial()
                fake.reset_banner = banner
                fake.reset_report = report
                with self.assertRaisesRegex(grbl.GrblError, message):
                    self.stream(fake, cancel=cancel, on_progress=lambda *_: cancel.set())
                self.assertEqual(fake.writes.count(b"\x18"), 1)
                self.assertNotIn(b"$X\n", fake.writes)
                self.assertNotIn(b"~", fake.writes)

    def test_pause_waits_for_hold_zero_and_survives_a_long_pause(self):
        pause = Event()
        phases = []
        page = Page(210, 297, PAGE.strokes * 20)
        expected = grbl.build_gcode(page, self.config, (5, -5))
        fake = FakeSerial(reports=[HELD.replace("Hold:0", "Hold:1"), HELD], expected_lines=len(expected))
        phase_times = {}
        read = fake.read

        def record_read(size):
            if phases and phases[-1] == "paused" and fake.clock - phase_times["paused"] > 35:
                pause.clear()
            return read(size)

        def phase_changed(phase):
            phases.append(phase)
            phase_times[phase] = fake.clock
            if phase == "paused":
                self.assertEqual(len(fake.polls), 3)

        def progress(accepted, _total):
            if accepted == 1:
                pause.set()

        fake.read = record_read
        self.assertEqual(self.stream(fake, page, pause=pause, on_phase=phase_changed, on_progress=progress).state, "Idle")
        self.assertEqual(phases, ["running", "pausing", "paused", "resuming", "running"])
        hold, resume = fake.writes.index(b"!"), fake.writes.index(b"~")
        self.assertTrue(all(write == b"?" for write in fake.writes[hold + 1:resume]))
        self.assertGreater(phase_times["resuming"] - phase_times["paused"], 35)
        self.assertEqual(fake.commands, list(expected))

    def test_pause_before_first_write_needs_no_controller_resume(self):
        pause = Event()
        pause.set()
        fake = FakeSerial()

        def phase_changed(phase):
            if phase == "paused":
                self.assertFalse(fake.commands)
                pause.clear()

        self.assertEqual(self.stream(fake, pause=pause, on_phase=phase_changed).state, "Idle")
        self.assertNotIn(b"!", fake.writes)
        self.assertNotIn(b"~", fake.writes)

    def test_stop_or_lost_hold_does_not_resume_queued_motion(self):
        for stop, reports, error in (
            (True, [HELD], grbl.GrblCancelled),
            (False, [HELD, HELD.replace("Hold:0", "Door:0")], grbl.GrblError),
            (False, [HELD, RUNNING], grbl.GrblError),
        ):
            with self.subTest(stop=stop, reports=reports):
                pause, cancel = Event(), Event()
                fake = FakeSerial(reports=reports)

                def phase_changed(phase):
                    if phase == "paused":
                        pause.clear()
                        if stop:
                            cancel.set()

                with self.assertRaises(error):
                    self.stream(fake, pause=pause, cancel=cancel, on_phase=phase_changed,
                                on_progress=lambda *_: pause.set())
                self.assertNotIn(b"~", fake.writes)
                if stop:
                    self.assertEqual(fake.writes[-2:], [b"\x18", b"?"])
                else:
                    self.assertEqual(fake.writes[-1], b"!")
                self.assertTrue(fake.closed)

    def test_motion_error_alarm_reset_or_ack_timeout_sends_hold(self):
        for response, message in (
            ("error:33", "error:33"), ("ALARM:1", "ALARM:1"),
            ("Grbl 1.1h ['$' for help]", "Grbl 1.1h"), (None, "acknowledgments"),
        ):
            with self.subTest(response=response):
                fake = FakeSerial()
                fake.response = response
                with self.assertRaisesRegex(grbl.GrblError, message):
                    self.stream(fake)
                self.assertEqual(fake.writes[-1], b"!")
                self.assertTrue(fake.closed)

    def test_status_failures_hold_after_all_acks(self):
        for report, message in (
            (RUNNING.replace("Run", "Door:1"), "Door:1"),
            (HELD, "Hold:0"),
            (RUNNING.replace("6,-6,2", "6,-6,3"), "motion envelope"),
            (RUNNING.replace("6,-6,2", "6,-6,-0.9"), "motion envelope"),
            (RUNNING.replace("6,-6,2", "4.9,-6,2"), "motion envelope"),
            (RUNNING.replace("6,-6,2", "6,-4.9,2"), "motion envelope"),
            (RUNNING.replace("Bf:0,20", "WCO:-80,-75,5"), "offset changed"),
            (FINAL.replace("-75,-80,4", "-74.5,-80,4"), "expected position"),
            (FINAL + "\r\nALARM:1", "ALARM:1"),
            (None, "motion status"),
        ):
            with self.subTest(report=report):
                fake = FakeSerial(reports=[report])
                with self.assertRaisesRegex(grbl.GrblError, message):
                    self.stream(fake)
                self.assertEqual(fake.writes[-1], b"!")

    def test_jog_is_paper_down_confirmed_and_pen_up_only(self):
        with self.assertRaisesRegex(grbl.GrblError, "Confirm"):
            grbl.jog_xy(self.config, 1, 1)
        with self.assertRaisesRegex(grbl.GrblError, "5 mm"):
            grbl.jog_xy(self.config, 5.01, 0, confirmed=True)
        fake = FakeSerial(FIRST.replace("-80,4", "-80,2"),
                          reports=["<Jog|MPos:-74,-81,2>", "<Idle|MPos:-73,-85,2|Bf:15,512>"])
        self.assertEqual(self.jog(fake, 2, 5).mpos, (-73, -85, 2))
        self.assertEqual(fake.commands, ["$J=G91 G21 X2.000Y-5.000F4000"])


if __name__ == "__main__":
    unittest.main()
