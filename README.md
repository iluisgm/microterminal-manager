# MicroTerminal Manager

[![CI](https://github.com/iluisgm/microterminal-manager/actions/workflows/ci.yml/badge.svg)](https://github.com/iluisgm/microterminal-manager/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](requirements.txt)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078d6.svg)](#getting-started)

One window and one tray icon for the dev servers, bots and workers you run on a Windows PC.
Start and stop each one, read its live output, and choose which ones come up with Windows.

![MicroTerminal Manager with three services: two running, one stopped](docs/images/main-window.png)

## Why it exists

If you build with AI coding agents, you end up running a handful of local services: a dev server,
a background worker, a bot that polls an API. Each one lives in its own console window. After a
week you have a row of windows you can't tell apart, Ctrl+C doesn't always land, and closing the
wrong one takes down something else.

MTM replaces that row with one window. It is not a full process supervisor like systemd or pm2
(no restart policies, no dependency graphs). It does what you'd do by hand, without the five terminals.

## What it does

- **One list, one live log per service**, with ANSI colors.
- **Honest status.** A service shows as running only once its port is really listening, and as
  stopped only once that port is free. A process handle alone isn't trusted.
- **Adoption instead of double-starting.** If the port is already in use when MTM would start the
  service, it adopts the running process and won't stop something it didn't start.
- **Clean stops.** A real Ctrl+C goes first, with a grace period. Only if the service ignores it
  does MTM kill the process tree.
- **Scoped kills.** Every stop targets one PID and its Windows job object, never a process name, so
  your other `python.exe` and `node.exe` windows are safe.
- **Per-service autostart**, separate from MTM's own autostart.
- **Stop countdown** (optional, per service): a cancellable delay before Stop or Restart, for jobs
  that shouldn't be cut off halfway.
- **Point it at a file.** Pick a `.py`, `.bat`, `.ps1`, `.sh` or `.exe` and it builds the right
  command line, including the `cmd.exe /c` wrapper a `.bat` needs.

## How it works

```
microterminal.pyw   entry point: single-instance handoff, tray and window
mtm/
  config.py         services.json, argv building
  runner.py         one ServiceRunner per service: spawn, capture, stop
  winproc.py        Win32: port table, job objects, process-tree kill
  ansi.py           ANSI renderer for the log panes
  mainwindow.py     the window, tray icon and menus
  dialogs.py        Add / Edit service dialog
  autostart.py      Startup-folder shortcut for MTM itself
```

A few things that were measured on real services before the design was settled:

- Ctrl+C only reaches the child through the **WinPTY** backend. On ConPTY the interrupt is swallowed,
  so every stop would end in a hard kill.
- Port state comes from the **kernel TCP table**. A `connect()` probe misreads a busy listener as
  free, and a `bind()` probe misses services listening on `0.0.0.0`.
- A `.bat` answers Ctrl+C with "Terminate batch job (Y/N)?". MTM sees the prompt and answers it,
  so batch services exit cleanly.

More detail in the [wiki](../../wiki): how it works, configuration, troubleshooting and FAQ.

## Tech stack

Python 3.12+, [PySide6](https://pypi.org/project/PySide6/) for the UI,
[pywinpty](https://pypi.org/project/pywinpty/) for pty-backed capture,
[pywin32](https://pypi.org/project/pywin32/) for job objects and shortcuts, GitHub Actions for CI.

## Getting started

Requires Windows 10 or 11 and Python 3.12+.
[Git for Windows](https://git-scm.com/download/win) is only needed if a service is a `.sh` script.

```bash
git clone https://github.com/iluisgm/microterminal-manager.git
cd microterminal-manager
pip install -r requirements.txt
pythonw microterminal.pyw
```

The first run creates one example service. Edit it, or use **+ Add** to register your own.
Pass `--tray` to start hidden in the tray. Closing the window hides it to the tray and the services
keep running; **Quit** stops everything MTM started.

Config lives in `%LOCALAPPDATA%\MicroTerminalManager\services.json` and logs in `logs\` next to it,
outside any OneDrive or Dropbox folder on purpose.

## Testing

```bash
python selftest.py
```

About 20 seconds of checks: config loading, ANSI rendering, port probing, and a real
start, capture, Ctrl+C and port-released cycle against a throwaway service on a spare port. It
doesn't touch your real config. CI runs on every push.

## Status

In daily use. It runs the services of my own finance automation system around the clock.
Known gap: output that redraws itself with cursor-up codes gets appended instead of overwritten.

## License

[MIT](LICENSE). Built by directing AI coding agents, and checked on real use before each change went in.
