"""Run the serial loop independently of Qt, including when its window is obscured."""

import multiprocessing as mp
import sys
import time

from . import grbl


def _configure_writer_thread():
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentThread.restype = wintypes.HANDLE
    thread = kernel.GetCurrentThread()
    kernel.SetThreadPriority.argtypes = (wintypes.HANDLE, ctypes.c_int)
    kernel.SetThreadPriority(thread, 1)  # THREAD_PRIORITY_ABOVE_NORMAL
    # Only this process runs the serial job. Windows releases the execution
    # request when its main thread exits, including on serial failure.
    kernel.SetThreadExecutionState.argtypes = (wintypes.DWORD,)
    kernel.SetThreadExecutionState(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    if hasattr(kernel, "SetThreadInformation"):
        # ThreadPowerThrottling: explicitly opt the writer out of EcoQoS.
        state = (wintypes.DWORD * 3)(1, 1, 0)  # Version, ControlMask, StateMask
        kernel.SetThreadInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        kernel.SetThreadInformation(thread, 3, state, ctypes.sizeof(state))


def _write_page(page, config, cancel, pause, progress, connection, serial_factory, sample, resume):
    parent = mp.parent_process()
    next_check = 0.0

    def cancelled():
        nonlocal next_check
        if cancel.is_set():
            return True
        now = time.monotonic()
        if now >= next_check:
            next_check = now + .1
            if not parent.is_alive():
                return True
        return False

    def acknowledge(done, total):
        # One writer, one reader. The total is fixed for the whole page.
        progress[1] = total
        progress[0] = done

    def publish(trace):
        # A single overwriteable snapshot keeps slow or hidden windows out of
        # the serial loop. Odd sequence numbers denote an incomplete write.
        sample[0] += 1
        sample[1:] = (*trace.origin, *trace.offset, *trace.actual, trace.cursor, trace.limit)
        sample[0] += 1

    with connection:
        try:
            _configure_writer_thread()
            status = grbl.stream_page(
                page, config, confirmed=True, cancel=cancelled, pause=pause, pause_at_lift=True,
                on_progress=acknowledge, on_phase=lambda phase: connection.send(("phase", phase)),
                serial_factory=serial_factory, resume=resume,
                on_trace=publish if sample is not None else None,
            )
        except grbl.GrblCancelled as exc:
            connection.send(("cancelled", (str(exc), exc.queue_cleared)))
        except Exception as exc:
            connection.send(("error", str(exc)))
        else:
            connection.send(("done", status))


def stream_page(page, config, *, confirmed, cancel, pause, on_progress, on_phase, serial_factory=None,
                on_trace=None, resume=None):
    """Supervise a single writer. Only transitions and the result go over the pipe."""
    if confirmed is not True:
        raise grbl.GrblError("Confirm the pen is aligned before streaming.")
    ctx = mp.get_context("spawn")
    progress = ctx.RawArray("i", 2)
    sample = ctx.RawArray("d", 12) if on_trace is not None else None
    sequence = 0

    def notify():
        nonlocal sequence
        if sample is None:
            return
        version = int(sample[0])
        if version == sequence or version % 2:
            return
        values = tuple(sample[1:])
        if version == sample[0]:
            sequence = version
            on_trace(grbl.Trace(values[:3], values[3:6], values[6:9], values[9], int(values[10])))

    receive, send = ctx.Pipe(duplex=False)
    writer = ctx.Process(
        target=_write_page, name="TsukiWriter-Serial",
        args=(page, config, cancel, pause, progress, send, serial_factory, sample, resume),
    )
    with receive:
        try:
            writer.start()
        finally:
            send.close()
        last = 0
        finished = False
        try:
            while True:
                ready = receive.poll(.075)
                message = receive.recv() if ready else None
                notify()
                accepted = progress[0]
                if accepted != last:
                    on_progress(accepted, progress[1])
                    last = accepted
                if message is None:
                    continue
                kind, value = message
                if kind == "phase":
                    on_phase(value)
                    continue
                finished = True
                if kind == "done":
                    return value
                if kind == "cancelled":
                    raise grbl.GrblCancelled(value[0], queue_cleared=value[1])
                raise grbl.GrblError(value)
        except EOFError as exc:
            notify()
            raise grbl.GrblError("Serial writer exited unexpectedly. Check the controller before restarting.") from exc
        finally:
            if not finished and writer.is_alive():
                cancel.set()
            writer.join()
            writer.close()
