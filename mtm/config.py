"""Service definitions, loaded from and saved to JSON.

Config and logs live under %LOCALAPPDATA%, deliberately *not* beside the
services themselves -- two of those live in OneDrive, and OneDrive takes sync
locks on files that are being appended to continuously.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

APP_NAME = "MicroTerminalManager"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP_NAME
CONFIG_PATH = DATA_DIR / "services.json"
LOG_DIR = DATA_DIR / "logs"

# The real interpreter, never the WindowsApps shim that also sits on PATH.
PYTHON = str(Path(sys.executable).with_name("python.exe"))
GIT_BASH = r"C:\Program Files\Git\bin\bash.exe"


def split_command(command: str) -> list[str]:
    """Split a command line into argv the way Windows itself does.

    Uses CommandLineToArgvW rather than shlex, so quoted paths with spaces --
    "C:\\Program Files\\..." -- come out as one argument instead of two.
    """
    command = command.strip()
    if not command:
        return []
    try:
        import ctypes

        argc = ctypes.c_int()
        ctypes.windll.shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
        argv = ctypes.windll.shell32.CommandLineToArgvW(command, ctypes.byref(argc))
        if not argv:
            return []
        try:
            return [argv[i] for i in range(argc.value)]
        finally:
            ctypes.windll.kernel32.LocalFree(argv)
    except Exception:
        import shlex

        return shlex.split(command, posix=False)


def argv_for_file(path: str, args: str = "") -> list[str]:
    """Build a runnable argv for a script or executable the user picked.

    .bat/.cmd need a `cmd.exe /c` wrapper -- CreateProcess cannot execute them
    directly -- and the path must be absolute: with
    NoDefaultCurrentDirectoryInExePath set, cmd will not find a batch file
    named relative to the working directory.
    """
    resolved = str(Path(path).resolve())
    suffix = Path(resolved).suffix.lower()
    if suffix in (".bat", ".cmd"):
        head = ["cmd.exe", "/c", resolved]
    elif suffix == ".py":
        head = [PYTHON, resolved]
    elif suffix == ".sh":
        head = [GIT_BASH, resolved]
    elif suffix == ".vbs":
        head = ["wscript.exe", resolved]
    elif suffix == ".ps1":
        head = ["powershell.exe", "-ExecutionPolicy", "Bypass", "-File", resolved]
    else:
        head = [resolved]
    return head + split_command(args)


def make_id(name: str, taken: set[str]) -> str:
    base = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")
    base = "-".join(filter(None, base.split("-"))) or "service"
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}-{n}", n + 1
    return candidate


@dataclass
class Service:
    id: str
    name: str
    argv: list[str]
    cwd: str
    autostart: bool = False
    env: dict[str, str] = field(default_factory=dict)  # a DELTA over os.environ
    port: int | None = None
    url: str | None = None
    stop_grace_ms: int = 6000
    # Seconds to wait, cancellable, before Stop/Restart touch the process at
    # all -- for services where being interrupted mid-task is worse than a delay.
    stop_countdown_s: int = 0
    note: str = ""

    def resolved_env(self) -> dict[str, str]:
        """Full environment for the child.

        The config stores only a delta.  Passing that delta straight to
        CreateProcess would hand the child an environment with no PATH, no
        SystemRoot and no APPDATA, which breaks every one of these services.
        """
        merged = dict(os.environ)
        merged.update(self.env)
        return merged


def default_services() -> list[Service]:
    """A single example service shown on first run, so the list is never empty.

    Edit or remove it from the UI — nothing here is special-cased. It exists
    to show the shape of a Service (argv, cwd, port) rather than to be useful
    as-is.
    """
    return [
        Service(
            id="example",
            name="Example Service",
            argv=[PYTHON, "-m", "http.server", "8000"],
            cwd=str(Path.home()),
            autostart=False,
            port=8000,
            url="http://127.0.0.1:8000",
            note="Placeholder — edit this or add your own via + Add.",
        ),
    ]


@dataclass
class Config:
    services: list[Service] = field(default_factory=default_services)
    start_minimised: bool = True
    confirm_quit: bool = True

    @classmethod
    def load(cls) -> "Config":
        if not CONFIG_PATH.exists():
            cfg = cls()
            cfg.save()
            return cfg
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        known = {f for f in Service.__dataclass_fields__}
        services = [
            Service(**{k: v for k, v in entry.items() if k in known})
            for entry in raw.get("services", [])
        ]
        return cls(
            services=services or default_services(),
            start_minimised=raw.get("start_minimised", True),
            confirm_quit=raw.get("confirm_quit", True),
        )

    def save(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "services": [asdict(s) for s in self.services],
            "start_minimised": self.start_minimised,
            "confirm_quit": self.confirm_quit,
        }
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
