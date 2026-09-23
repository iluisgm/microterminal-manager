# MicroTerminal Manager

[![CI](https://github.com/iluisgm/microterminal-manager/actions/workflows/ci.yml/badge.svg)](https://github.com/iluisgm/microterminal-manager/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](requirements.txt)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078d6.svg)](#requirements)

One window and one tray icon for the local services that would otherwise need
one terminal each. Start and stop them individually, read their live output,
and choose per service whether it comes up with Windows.

```bash
pythonw microterminal.pyw
```

Closing the window hides it to the tray; the services keep running. **Quit** in
the tray menu or the Manager menu stops everything MTM started.

## Why

If you run more than one or two local services — a dev server, a background
worker, a bot that long-polls an API, anything you'd normally launch from a
terminal window and forget about — you end up with a row of console windows
you can't tell apart, can't reliably Ctrl+C, and can't audit six months later
when you don't remember why one of them exists. MTM replaces that row with one
window: a list of services, a live log pane per service, and honest start/stop
that verifies against the actual port instead of trusting a process handle.

It is not a process supervisor in the systemd/pm2 sense — no restart policies,
no dependency graphs. It supervises what you tell it to, the way you'd
supervise it by hand, just without five terminal windows to do it in.

## What it does

- **One window, one tray icon** for every service you register, each with its
  own live, ANSI-colored log pane.
- **Per-service autostart** — choose which services come up with Windows and
  which don't, independent of MTM's own autostart.
- **Honest status.** A service is "running" only once its port is actually
  listening, and "stopped" only once that port is actually free — not just
  when a process handle says so.
- **Adoption, not double-starting.** If a service's port is already listening
  when MTM would start it, MTM adopts the existing process instead of
  launching a second copy, and refuses to stop something it didn't start.
- **Clean stop.** Sends a real Ctrl+C first and gives the service time to exit
  on its own; only escalates to a process-tree kill if it doesn't.
- **Scoped kills.** Every stop targets a specific PID and its Windows job
  object — never by image name, so other `python.exe`/`node.exe` processes
  and terminals you have open are untouched.
- **No shell-wrapper guessing.** Point it at a `.py`, `.sh`, `.ps1`, `.bat`, or
  `.exe` and it builds the right command line for you.

## Requirements

- Windows 10/11
- Python 3.12+
- [Git for Windows](https://git-scm.com/download/win) if any of your services
  are `.sh` scripts (MTM runs them via Git Bash)

```bash
pip install -r requirements.txt
```

## Getting started

```bash
git clone https://github.com/iluisgm/microterminal-manager.git
cd microterminal-manager
pip install -r requirements.txt
pythonw microterminal.pyw
```

First run creates one placeholder **Example Service** so the list is never
empty — edit or remove it, then use **＋ Add** to register your own services.

To launch hidden in the tray (used by MTM's own autostart), pass `--tray`:

```bash
pythonw microterminal.pyw --tray
```

## Adding and removing services

**＋ Add** under the service list (also **Manager → Add service…**, or
right-click any service for Edit / Duplicate / Remove).

Hit **Browse…** next to *Command* and pick the file — MTM builds the right
command for you:

| You pick | It runs |
|---|---|
| `script.bat` / `.cmd` | `cmd.exe /c "C:\full\path\script.bat"` |
| `script.py` | `python.exe "C:\full\path\script.py"` |
| `script.sh` | `bash.exe "C:\full\path\script.sh"` |
| `script.ps1` | `powershell.exe -ExecutionPolicy Bypass -File "…"` |
| `server.exe` | the exe directly |

Working folder and name are filled in from the file; add arguments to the end
of the Command box. Everything else is optional — but setting **Port** is worth
it, since that's what powers adoption, the running/stopped indicator, and
verified stops.

Removing only takes the service out of MTM's list. **No files on disk are
deleted**, so you can always add it back.

### Notes on `.bat` files specifically

Two things are handled for you, both found by testing rather than assumed:

- **A `.bat` cannot be launched directly** — Windows `CreateProcess` refuses it,
  so it needs the `cmd.exe /c` wrapper. The dialog warns if you paste a bare
  `.bat` path.
- **Use the full path to the `.bat`.** With `NoDefaultCurrentDirectoryInExePath`
  set in the environment, `cmd.exe` will not find a batch file named relative to
  the working folder. Browse always inserts an absolute path.
- **Stopping a `.bat` works properly.** `cmd.exe` intercepts Ctrl+C with
  `Terminate batch job (Y/N)?`; MTM detects that prompt and answers `Y`, so the
  service exits cleanly instead of waiting out the grace period and being killed.

Editing is disabled while a service is running — stop it first, so the change
applies to a clean start.

## How it behaves

**Adoption.** Before starting anything, MTM checks whether the port is already
listening. If it is, it adopts that process — shows it as running, refuses to
start a second copy, and won't stop something it didn't start. This is what
lets MTM adopt a service that another autostart path already brought up, and
it means MTM is safe to run alongside your existing terminals.

**Stop.** Sends a real Ctrl+C first and gives the service `stop_grace_ms`
(default 6s) to exit cleanly. If it doesn't, the whole process tree is
terminated via a Windows job object. A service is only reported stopped once its
port is actually free — a wrapper can exit while its child keeps the socket
bound, and PID liveness alone would call that success.

**Stop countdown.** A service can set `stop_countdown_s` (the dialog's *Stop
countdown*; off by default). Stop and Restart then wait that many seconds
before touching the process — not even the Ctrl+C is sent — and the Stop button
turns into *Cancel stop (Ns)*; the tray menu offers the same cancel. It is for
services where being interrupted mid-task is worse than a short delay. Quitting
MTM and removing the service still stop it immediately.

**Isolation.** Every stop is scoped to a specific PID and its job object. MTM
never kills by image name, so unrelated `python.exe` or `node.exe` processes and
any other terminals you have open are untouched.

## Config

The dialog writes to `%LOCALAPPDATA%\MicroTerminalManager\services.json`. You
can still edit it directly via **Manager → Edit services.json**:

```json
{
  "id": "my-service",
  "name": "My Service",
  "argv": ["C:\\path\\to\\python.exe", "server.py"],
  "cwd": "C:\\path\\to",
  "autostart": false,
  "env": {"KEY": "value"},
  "port": 1234,
  "url": "http://127.0.0.1:1234",
  "stop_grace_ms": 6000,
  "stop_countdown_s": 0
}
```

`argv` is a list, not a shell string — no quoting rules to get wrong. `env` is a
*delta* merged over the real environment, not a replacement. `port` is optional
but enables adoption, honest stop-verification, and the status indicator.

Logs mirror to `%LOCALAPPDATA%\MicroTerminalManager\logs\<id>.log` (capped at
5 MB). Config and logs deliberately live outside OneDrive/Dropbox-style sync
folders, which take sync locks on files that are being appended to
continuously.

## Implementation notes

Verified empirically against pywinpty 3.0.5 / Python 3.14 before the app was
written — each of these was measured, not assumed:

- **The WinPTY backend is required.** On the ConPTY backend a written `\x03` is
  silently swallowed and the child never sees SIGINT, so every stop would have
  to escalate to a hard kill. On WinPTY the child gets a genuine
  `KeyboardInterrupt`.
- **Port state must come from the kernel TCP table.** A `connect()` probe
  misreads a listener with a small backlog as free; a `bind("127.0.0.1")` probe
  misreads a service listening on `0.0.0.0` as free, because Windows lets both
  bindings coexist. A service that binds `0.0.0.0` silently defeats adoption
  under the naive check.
- `PtyProcess.pid` is the real child PID, and `isalive()` agrees with
  `GetExitCodeProcess`, so both are safe to build status on.
- `read()` blocks with no timeout, so it runs on a daemon thread per service.
- All of the above works under `pythonw.exe` with no parent console, which is
  what autostart uses.
- Ctrl+C survives shell-wrapped services. A service launched as `bash.exe` →
  a shell script → `python` puts the real process two levels below the pty
  child, because MSYS `exec` does not replace the process image on Windows.
  Tested on a spare port: the interrupt still reaches the real process and it
  exits without the tree kill. The job object is still there as the backstop.
- The single-instance handoff was racy in its first form: the second launch
  connected and exited, but the running instance never raised its window. The
  current sequence — server keeps the accepted socket referenced, shows the
  window synchronously, and the client waits for disconnect — is verified
  working end to end. Which of those three was the actual culprit was not
  bisected. `--debug-handoff` writes `~/mtm-handoff.log` if it regresses; the
  `connectToServer: Invalid name` line logged by the *first* instance is
  expected noise (Qt's wording for "no pipe there yet"), not a fault.

### A quiet pane after a reboot is not a failure

Right after login, a service that lives on a sync-folder drive (OneDrive,
Dropbox) can sit with an empty or half-written log pane for minutes while
actually serving traffic normally. If its files are Files-On-Demand
placeholders, reads block while they hydrate, so the service's startup banner
arrives late — it is never lost. Services on a local disk are unaffected.

MTM now says so rather than leaving the pane blank — after 15 seconds without
output it prints, e.g.:

```
[mtm] running (PID 27256) and listening on port 5995, but it has not printed
      anything yet after 15s - it is up, just quiet.
```

To remove the delay entirely, right-click the affected service's folder in
File Explorer and choose **Always keep on this device**.

Also worth knowing: exit code **1073807364** (`0x40010004`) in a log is Windows
terminating the process during shutdown or reboot. It marks where your last
session ended, not a crash.

### Known cosmetic gap

A service that redraws its own output using `\x1b[7A` (cursor-up) will have
those redraws appended instead of overwritten in the log pane, since the
renderer doesn't implement cursor movement. Output is complete and correct,
just more verbose than the same service in a real console.

Run `python selftest.py` to re-check all of this — a few dozen assertions
across config loading, ANSI rendering, port probing, and a real
start → capture → Ctrl+C → port-released cycle against a throwaway service on
a spare port, ~20s, touches nothing in your real config (any test edits it
makes to the live window are undone and re-saved before it exits).

## Architecture

```
microterminal.pyw   entry point: single-instance handoff, tray/window bootstrap
mtm/
  config.py         Service/Config dataclasses, JSON persistence, argv building
  runner.py         ServiceRunner: spawn, capture, stop -- one per service
  winproc.py        Win32: port probing, job objects, process-tree kill
  ansi.py           minimal ANSI renderer for the log panes
  mainwindow.py      the Qt window, tray icon, and menus
  dialogs.py        Add/Edit service dialog
  autostart.py      Startup-folder shortcut for MTM itself
```

Built on [PySide6](https://pypi.org/project/PySide6/) for the UI,
[pywinpty](https://pypi.org/project/pywinpty/) for real pty-backed process
capture, and [pywin32](https://pypi.org/project/pywin32/) for job objects and
Startup-folder shortcuts.

## Contributing

Issues and PRs are welcome. If you're changing anything in `mtm/runner.py`,
`mtm/winproc.py`, or `mtm/config.py`'s command-building, please run
`python selftest.py` first — it's the fastest way to catch a regression in the
start/stop/adoption machinery.

## License

[MIT](LICENSE)
