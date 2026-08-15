"""Windows autostart wiring: a Startup-folder shortcut for MTM itself.

Uses a Startup-folder shortcut rather than a scheduled task or a service: it
needs no admin rights, and these are user-session GUI-adjacent processes that
should start when the user logs in, which is exactly what Startup means.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

STARTUP_DIR = Path(os.environ["APPDATA"]) / r"Microsoft\Windows\Start Menu\Programs\Startup"
SHORTCUT = STARTUP_DIR / "MicroTerminal Manager.lnk"

APP_ROOT = Path(__file__).resolve().parent.parent
ENTRY = APP_ROOT / "microterminal.pyw"
PYTHONW = str(Path(sys.executable).with_name("pythonw.exe"))


def is_enabled() -> bool:
    return SHORTCUT.exists()


def enable() -> tuple[bool, str]:
    try:
        from win32com.client import Dispatch

        STARTUP_DIR.mkdir(parents=True, exist_ok=True)
        from .mainwindow import icon_file

        link = Dispatch("WScript.Shell").CreateShortCut(str(SHORTCUT))
        link.TargetPath = PYTHONW           # pythonw: no console window at login
        link.Arguments = f'"{ENTRY}" --tray'
        link.WorkingDirectory = str(APP_ROOT)
        link.Description = "MicroTerminal Manager"
        # Point at our own .ico; the default would be pythonw.exe's Python logo.
        ico = icon_file()
        link.IconLocation = f"{ico},0" if ico.exists() else f"{PYTHONW},0"
        link.save()
        return True, f"Autostart enabled -> {SHORTCUT}"
    except Exception as exc:
        return False, f"Could not create the Startup shortcut: {exc}"


def disable() -> tuple[bool, str]:
    try:
        if SHORTCUT.exists():
            SHORTCUT.unlink()
        return True, "Autostart disabled."
    except Exception as exc:
        return False, f"Could not remove the Startup shortcut: {exc}"
