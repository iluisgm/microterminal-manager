"""Supervises one service: spawn, capture, stop, and report honest status.

Design notes that came out of measurement rather than assumption:

  * The WinPTY backend is chosen explicitly.  On the ConPTY backend a written
    ``\\x03`` is swallowed and the child never sees SIGINT, so "Stop" would
    always have to escalate to a hard kill.
  * ``read()`` blocks with no timeout, so it lives on its own daemon thread and
    signals back to the GUI thread.
  * Stopping is a timer-driven state machine, never a sleep loop -- a blocking
    stop would freeze the window for the whole grace period.
  * "Stopped" is only reported once the port is actually free.  A wrapper
    process can exit while its child keeps the socket bound, and PID liveness
    alone would call that success.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import winpty
from PySide6.QtCore import QObject, QTimer, Signal

from . import winproc
from .ansi import ANSI_RE
from .config import LOG_DIR, Service

STOPPED = "stopped"
STARTING = "starting"
RUNNING = "running"
STOPPING = "stopping"
CRASHED = "crashed"
ADOPTED = "adopted"

MAX_LOG_BYTES = 5 * 1024 * 1024


class _Reader(threading.Thread):
    """Blocking pty reads, isolated from the GUI thread."""

    def __init__(self, pty, on_text, on_eof):
        super().__init__(daemon=True, name="mtm-reader")
        self._pty, self._on_text, self._on_eof = pty, on_text, on_eof
        self._stop = False

    def run(self) -> None:
        try:
            while not self._stop:
                chunk = self._pty.read()
                if not chunk:
                    if not self._pty.isalive():
                        break
                    continue
                self._on_text(chunk)
        except Exception:
            pass  # EOFError/WinptyError on child exit is the normal path
        finally:
            self._on_eof()

    def cancel(self) -> None:
        self._stop = True


class ServiceRunner(QObject):
    output = Signal(str)
    state_changed = Signal(str)
    countdown = Signal(int)  # seconds left before a pending stop/restart; 0 = none

    def __init__(self, service: Service, parent=None):
        super().__init__(parent)
        self.service = service
        self.state = STOPPED
        self.pid: int | None = None
        self.started_at: float | None = None

        self._pty = None
        self._job = None
        self._reader: _Reader | None = None
        self._stop_deadline: float | None = None
        self._log = None

        self._answered_batch_prompt = False

        self._poll = QTimer(self)
        self._poll.setInterval(1000)
        self._poll.timeout.connect(self._tick)

        self.pending: str | None = None   # "stop" or "restart" while counting down
        self.seconds_left = 0
        self._countdown = QTimer(self)
        self._countdown.setInterval(1000)
        self._countdown.timeout.connect(self._countdown_tick)

        # Queued (emitted from the reader thread), so this runs on the GUI
        # thread and can safely write back to the pty.
        self.output.connect(self._watch_for_batch_prompt)

    def _watch_for_batch_prompt(self, text: str) -> None:
        """Answer cmd.exe's 'Terminate batch job (Y/N)?' automatically.

        A .bat has to run under `cmd.exe /c`, and cmd intercepts Ctrl+C with
        that prompt.  Unanswered it blocks until the grace period expires and
        the tree kill takes over, so every .bat would stop the hard way.
        """
        if self.state != STOPPING or self._answered_batch_prompt:
            return
        if "Terminate batch job" not in text:
            return
        self._answered_batch_prompt = True
        try:
            self._pty.write("Y\r")
            self._note("answered cmd.exe's 'Terminate batch job' prompt with Y.")
        except Exception:
            pass

    # ------------------------------------------------------------------ state
    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.state_changed.emit(state)

    def is_active(self) -> bool:
        return self.state in (STARTING, RUNNING, STOPPING, ADOPTED)

    def uptime(self) -> str:
        if not self.started_at or self.state not in (RUNNING, ADOPTED):
            return ""
        secs = int(time.time() - self.started_at)
        h, m = divmod(secs // 60, 60)
        return f"{h}h {m}m" if h else f"{m}m {secs % 60}s"

    # ------------------------------------------------------------------ output
    def _on_child_text(self, text: str) -> None:
        """Output from the service itself, as opposed to MTM's own notes.

        winpty opens every session with its own `\\x1b[0m\\x1b[0K`, so "did the
        child print anything" has to ignore pure escape sequences -- otherwise a
        completely silent service looks like it produced output.
        """
        if not self._saw_output and ANSI_RE.sub("", text).strip():
            self._saw_output = True
        self._emit(text)

    def _emit(self, text: str) -> None:
        self.output.emit(text)
        if self._log:
            try:
                self._log.write(text)
                self._log.flush()
            except Exception:
                pass

    def _note(self, text: str) -> None:
        self._emit(f"\x1b[90m[mtm] {text}\x1b[0m\r\n")

    def _open_log(self) -> None:
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            path = LOG_DIR / f"{self.service.id}.log"
            if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
                path.unlink()
            self._log = path.open("a", encoding="utf-8", errors="replace")
        except Exception:
            self._log = None

    # ------------------------------------------------------------------- start
    def start(self) -> None:
        if self.is_active():
            return
        svc = self.service

        # Adopt rather than double-start.  This is what prevents a second copy
        # if some other autostart path (a scheduled task, another shortcut)
        # beats MTM to the port.
        if winproc.port_in_use(svc.port):
            owner = winproc.pid_on_port(svc.port)
            self.pid = owner
            self.started_at = time.time()
            self._note(
                f"port {svc.port} is already held by "
                f"{winproc.describe_pid(owner) if owner else 'another process'} - "
                f"adopting it instead of starting a second copy."
            )
            self._set_state(ADOPTED)
            self._poll.start()
            return

        self._set_state(STARTING)
        self._answered_batch_prompt = False
        self._saw_output = False
        self._quiet_notice_at = 0.0
        self._open_log()
        self._note(f"starting: {' '.join(svc.argv)}")
        self._note(f"cwd: {svc.cwd}")

        if not Path(svc.cwd).is_dir():
            self._note(f"working directory does not exist: {svc.cwd}")
            self._set_state(CRASHED)
            return

        try:
            self._pty = winpty.PtyProcess.spawn(
                svc.argv,
                cwd=svc.cwd,
                env=svc.resolved_env(),   # full env, never the bare delta
                dimensions=(50, 200),
                backend=winpty.Backend.WinPTY,
            )
        except Exception as exc:
            self._note(f"failed to start: {type(exc).__name__}: {exc}")
            self._set_state(CRASHED)
            return

        self.pid = self._pty.pid
        self.started_at = time.time()

        # Assign to the job immediately: anything spawned in the gap escapes it.
        self._job = winproc.create_kill_on_close_job()
        if not winproc.assign_to_job(self._job, self.pid):
            winproc.close_handle(self._job)
            self._job = None
            self._note("job object unavailable; Stop will fall back to taskkill /T.")

        self._reader = _Reader(self._pty, self._on_child_text, lambda: None)
        self._reader.start()
        self._set_state(RUNNING)
        self._poll.start()

    # --------------------------------------------------------------- countdown
    def request_stop(self) -> None:
        self._request("stop")

    def request_restart(self) -> None:
        self._request("restart")

    def _request(self, action: str) -> None:
        """Stop/Restart as the buttons ask for it: after the service's countdown.

        The countdown sends nothing to the process -- not even Ctrl+C, which
        would interrupt whatever it is in the middle of -- so cancelling it
        leaves the service exactly as it was.
        """
        if self.pending:
            return
        delay = self.service.stop_countdown_s
        if delay <= 0 or self.state != RUNNING:
            (self.stop if action == "stop" else self.restart)()
            return
        self.pending, self.seconds_left = action, delay
        self._note(f"{action} in {delay}s - press Cancel to keep it running.")
        self.countdown.emit(delay)
        self._countdown.start()

    def cancel_pending(self) -> None:
        if not self.pending:
            return
        self._note(f"{self.pending} cancelled - still running.")
        self._clear_pending()

    def _clear_pending(self) -> None:
        self._countdown.stop()
        self.pending, self.seconds_left = None, 0
        self.countdown.emit(0)

    def _countdown_tick(self) -> None:
        if self.state != RUNNING:
            # It exited on its own meanwhile; there is nothing left to stop.
            self._clear_pending()
            return
        self.seconds_left -= 1
        if self.seconds_left > 0:
            self.countdown.emit(self.seconds_left)
            return
        action = self.pending
        self._clear_pending()
        (self.stop if action == "stop" else self.restart)()

    # -------------------------------------------------------------------- stop
    def stop(self) -> None:
        if self.state == ADOPTED:
            # We did not spawn it, so we do not own its lifetime.
            self._note("adopted process - not stopping something MTM did not start.")
            return
        if not self._pty or self.state in (STOPPED, CRASHED):
            return
        self._set_state(STOPPING)
        self._note("sending Ctrl+C...")
        try:
            self._pty.sendintr()
        except Exception as exc:
            self._note(f"could not send Ctrl+C: {exc}")
        self._stop_deadline = time.time() + self.service.stop_grace_ms / 1000
        self._poll.start()

    def _force_stop(self) -> None:
        self._note("did not exit in time - terminating process tree.")
        killed = winproc.terminate_job(self._job) if self._job else False
        if not killed and self.pid:
            killed = winproc.taskkill_tree(self.pid)
        if not killed:
            self._note("tree kill failed; the process may still be running.")

    def restart(self) -> None:
        if self.state == ADOPTED:
            # stop() refuses to touch an adopted process, so arming a pending
            # restart here would fire later when the owner's own terminal exits.
            self._note("adopted process - restart it where you started it.")
            return
        if self.is_active():
            self._restart_pending = True
            self.stop()
        else:
            self.start()

    # -------------------------------------------------------------------- poll
    def _tick(self) -> None:
        alive = self._pty.isalive() if self._pty else winproc.process_alive(self.pid)

        if self.state == ADOPTED:
            if not winproc.port_in_use(self.service.port):
                self._note("adopted process released its port.")
                self._finish(STOPPED)
            return

        if self.state == STOPPING:
            if alive and self._stop_deadline and time.time() > self._stop_deadline:
                self._force_stop()
                self._stop_deadline = None
                return
            if alive:
                return
            # Process is gone -- but the port is the honest test.
            if winproc.port_in_use(self.service.port):
                self._note(
                    f"process exited but port {self.service.port} is still held; "
                    "killing the rest of the tree."
                )
                self._force_stop()
                return
            self._note("stopped cleanly.")
            self._finish(STOPPED)
            return

        # A started-but-silent service reads as broken. Say what is actually
        # known instead of leaving the pane blank -- at boot, OneDrive
        # hydrating a file can hold up a service's first output for minutes.
        if self.state == RUNNING and alive and not self._saw_output:
            waited = time.time() - (self.started_at or time.time())
            if waited > 15 and time.time() - self._quiet_notice_at > 30:
                self._quiet_notice_at = time.time()
                listening = winproc.port_in_use(self.service.port)
                if listening:
                    self._note(
                        f"running (PID {self.pid}) and listening on port {self.service.port}, "
                        f"but it has not printed anything yet after {int(waited)}s - "
                        "it is up, just quiet."
                    )
                else:
                    self._note(
                        f"running (PID {self.pid}) but no output after {int(waited)}s"
                        + (f" and port {self.service.port} is not open yet"
                           if self.service.port else "")
                        + ". Still starting - files stored in OneDrive can take a while "
                          "to load after a reboot."
                    )

        if self.state in (RUNNING, STARTING) and not alive:
            code = getattr(self._pty, "exitstatus", None)
            self._note(f"process exited unexpectedly (exit code {code}).")
            self._finish(STOPPED if code == 0 else CRASHED)

    def _finish(self, state: str) -> None:
        self._poll.stop()
        self._stop_deadline = None
        if self._reader:
            self._reader.cancel()
            self._reader = None
        if self._pty:
            try:
                self._pty.close()
            except Exception:
                pass
            self._pty = None
        if self._job:
            winproc.close_handle(self._job)
            self._job = None
        if self._log:
            try:
                self._log.close()
            except Exception:
                pass
            self._log = None
        self.pid = None
        self.started_at = None
        self._set_state(state)

        if getattr(self, "_restart_pending", False):
            self._restart_pending = False
            QTimer.singleShot(600, self.start)

    def shutdown(self) -> None:
        """Called when the app quits: take owned children down with us."""
        self._countdown.stop()
        if self.state == ADOPTED or not self._pty:
            return
        try:
            self._pty.sendintr()
        except Exception:
            pass
        deadline = time.time() + 3
        while time.time() < deadline and self._pty and self._pty.isalive():
            time.sleep(0.15)
        if self._pty and self._pty.isalive():
            if self._job:
                winproc.terminate_job(self._job)
            elif self.pid:
                winproc.taskkill_tree(self.pid)
