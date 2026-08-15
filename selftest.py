"""Headless check of the real machinery: config, ANSI rendering, start/stop.

Drives an actual ServiceRunner against a throwaway service on a spare port, so
the start -> capture -> Ctrl+C -> port-released path is exercised end to end
without touching any real service in your own config.
"""
from __future__ import annotations

import os
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QTextEdit

from mtm import winproc
from mtm.ansi import AnsiRenderer
from mtm.config import PYTHON, Config, Service
from mtm.runner import ADOPTED, CRASHED, RUNNING, STOPPED, ServiceRunner

FAILURES: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}{(' -- ' + detail) if detail else ''}")
    if not ok:
        FAILURES.append(label)


app = QApplication(sys.argv)

# ---------------------------------------------------------------- 1. config
print("\n1. Config")
cfg = Config.load()
check("at least one service defined", len(cfg.services) >= 1, f"{len(cfg.services)}")
ids = [s.id for s in cfg.services]
check("ids are unique", len(ids) == len(set(ids)), str(ids))
for svc in cfg.services:
    check(f"{svc.id}: argv is non-empty", bool(svc.argv), str(svc.argv))
    check(f"{svc.id}: cwd is set", bool(svc.cwd), str(svc.cwd))

probe = Service(id="probe", name="Probe", argv=[PYTHON], cwd=str(Path.home()),
                 env={"PROBE_MARKER": "1"})
env = probe.resolved_env()
check("env is merged, not replaced", "PATH" in env and env.get("PROBE_MARKER") == "1",
      f"{len(env)} vars")

# ------------------------------------------------------------------ 2. ANSI
print("\n2. ANSI renderer")
edit = QTextEdit()
r = AnsiRenderer(edit)
r.feed("\x1b[32mgreen\x1b[0m plain\r\n")
check("colour stripped from text", edit.toPlainText().startswith("green plain"),
      repr(edit.toPlainText()))
edit.clear(); r = AnsiRenderer(edit)
r.feed("progress 10%\rprogress 99%")
check("carriage return overwrites in place", edit.toPlainText() == "progress 99%",
      repr(edit.toPlainText()))
edit.clear(); r = AnsiRenderer(edit)
r.feed("\x1b[0m\x1b[0KCHILD-UP\x1b[0K\x1b[?25l\r\n")   # the exact bytes from the smoke test
check("real captured escape sequence renders clean", edit.toPlainText().strip() == "CHILD-UP",
      repr(edit.toPlainText()))
edit.clear(); r = AnsiRenderer(edit)
r.feed("keep\x1b]0;window title\x07 this")
check("OSC title dropped", edit.toPlainText() == "keep this", repr(edit.toPlainText()))

# ------------------------------------------------------------------ 3. ports
print("\n3. Port probe")
import socket
check("unused port reads free", not winproc.port_in_use(5998))

holder = socket.socket(); holder.bind(("127.0.0.1", 5998)); holder.listen(1)
check("loopback-bound port reads in-use", winproc.port_in_use(5998))
holder.close()
check("released port reads free again", not winproc.port_in_use(5998))

# Regression: a service that binds 0.0.0.0 must still be detected by a
# bind("127.0.0.1") probe -- Windows allows both bindings at once, so the
# naive check would misread it as free and let MTM start a second copy.
wildcard = socket.socket(); wildcard.bind(("0.0.0.0", 5998)); wildcard.listen(1)
check("0.0.0.0-bound port is detected", winproc.port_in_use(5998))
check("0.0.0.0-bound port reports its owner", winproc.pid_on_port(5998) == os.getpid(),
      f"{winproc.pid_on_port(5998)} vs self {os.getpid()}")
wildcard.close()
check("wildcard port free after close", not winproc.port_in_use(5998))

# ------------------------------------------- 4. live start/stop of a runner
print("\n4. Live start -> capture -> stop (throwaway service, port 5997)")
script = Path(__file__).parent / "_selftest_service.py"
script.write_text(textwrap.dedent("""
    import socket, sys, time
    s = socket.socket(); s.bind(("127.0.0.1", 5997)); s.listen(1)
    print("SELFTEST-SERVICE-UP", flush=True)
    try:
        time.sleep(300)
    except KeyboardInterrupt:
        print("SELFTEST-CLEAN-EXIT", flush=True); s.close(); sys.exit(0)
"""), encoding="utf-8")

svc = Service(id="selftest", name="Self test", argv=[PYTHON, "-u", str(script)],
              cwd=str(script.parent), port=5997, stop_grace_ms=6000)
runner = ServiceRunner(svc)
captured: list[str] = []
states: list[str] = []
runner.output.connect(captured.append)
runner.state_changed.connect(states.append)

phase = {"n": 0}


def drive() -> None:
    text = "".join(captured)
    if phase["n"] == 0 and "SELFTEST-SERVICE-UP" in text:
        phase["n"] = 1
        check("service reached RUNNING", runner.state == RUNNING, runner.state)
        check("stdout captured through the pty", True)
        check("port is held while running", winproc.port_in_use(5997))
        runner.stop()
    elif phase["n"] == 1 and runner.state == STOPPED:
        phase["n"] = 2
        check("graceful Ctrl+C reached the child", "SELFTEST-CLEAN-EXIT" in text)
        check("port released after stop", not winproc.port_in_use(5997))
        check("no hard kill was needed", "terminating process tree" not in text)
        check("state sequence sane", states[0] == "starting" and states[-1] == STOPPED, str(states))
        QTimer.singleShot(200, adoption_test)


def adoption_test() -> None:
    """A port already held must be adopted, never double-started."""
    print("\n5. Adoption guard (port already in use)")
    blocker = socket.socket(); blocker.bind(("127.0.0.1", 5997)); blocker.listen(1)
    r2 = ServiceRunner(svc)
    notes: list[str] = []
    r2.output.connect(notes.append)
    r2.start()
    check("adopts instead of spawning a second copy", r2.state == ADOPTED, r2.state)
    check("explains why", "adopting it" in "".join(notes))
    r2._poll.stop()
    blocker.close()
    QTimer.singleShot(200, editing_test)


def editing_test() -> None:
    """Add / duplicate / remove, and the command parsing behind the dialog."""
    print("\n6. Command parsing")
    from mtm.config import argv_for_file, make_id, split_command

    check("quoted path stays one argument",
          split_command(r'"C:\Program Files\Git\bin\bash.exe" serve-lan.sh 8090')
          == [r"C:\Program Files\Git\bin\bash.exe", "serve-lan.sh", "8090"])
    bat = Path(__file__).parent / "_t.bat"
    bat.write_text("@echo off\n", encoding="utf-8")
    argv = argv_for_file(str(bat))
    check(".bat is wrapped in cmd.exe /c with an absolute path",
          argv[:2] == ["cmd.exe", "/c"] and Path(argv[2]).is_absolute(), str(argv))
    py = Path(__file__).parent / "_t.py"
    py.write_text("", encoding="utf-8")
    check(".py gets the real interpreter", argv_for_file(str(py))[0] == PYTHON)
    bat.unlink(missing_ok=True); py.unlink(missing_ok=True)
    check("ids stay unique", make_id("Futures Feed", {"futures-feed"}) == "futures-feed-2")

    print("\n7. Add / duplicate / remove in the window")
    from PySide6.QtWidgets import QMessageBox
    from mtm.mainwindow import MainWindow

    window = MainWindow(Config.load())
    window._clock.stop()
    for r in window.runners.values():
        r._poll.stop()
    before = len(window.config.services)
    original_ids = [s.id for s in window.config.services]

    window.list.setCurrentRow(0)
    window.duplicate_service()
    check("duplicate adds a row everywhere",
          len(window.config.services) == before + 1 and window.list.count() == before + 1
          and window.stack.count() == before + 1 and len(window.runners) == before + 1)
    clone = window.config.services[-1]
    check("duplicate drops the port (two services can't share one)", clone.port is None)
    check("duplicate does not inherit autostart", clone.autostart is False)

    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)  # auto-confirm
    window.list.setCurrentRow(len(window.config.services) - 1)
    window.remove_service()
    check("remove cleans up every parallel structure",
          len(window.config.services) == before and window.list.count() == before
          and window.stack.count() == before and len(window.runners) == before
          and clone.id not in window.runners)
    check("removing did not disturb the original services",
          [s.id for s in window.config.services] == original_ids)

    # The on-disk config must survive this test unchanged.
    Config.load().save()
    reloaded = Config.load()
    check("saved config still holds the same number of services",
          len(reloaded.services) == before, str(len(reloaded.services)))
    finish()


def finish() -> None:
    script.unlink(missing_ok=True)
    print("\n" + ("ALL CHECKS PASSED" if not FAILURES else f"{len(FAILURES)} FAILED: {FAILURES}"))
    app.exit(1 if FAILURES else 0)


timer = QTimer(); timer.setInterval(400); timer.timeout.connect(drive); timer.start()
QTimer.singleShot(60000, lambda: (check("completed before timeout", False), finish()))
runner.start()
sys.exit(app.exec())
