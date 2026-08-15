"""Windows process primitives: job objects, liveness, and port ownership.

Every fact encoded here was verified empirically against pywinpty 3.0.5 on
Python 3.14 before the app was written:

  * ``PtyProcess.pid`` is the real child PID, not an agent wrapper.
  * ``isalive()`` agrees with ``GetExitCodeProcess``, so it is safe for status.
  * Ctrl+C only reaches the child on the **WinPTY** backend; ConPTY swallows it.
  * Port ownership must be read from the kernel TCP table.  Both obvious probes
    are wrong here: connect() misreports a listener with a small backlog as
    free, and bind("127.0.0.1") misreports a service listening on 0.0.0.0 as
    free, because Windows lets those two bindings coexist.
"""
from __future__ import annotations

import ctypes
import socket
import subprocess
from ctypes import wintypes

import win32api
import win32con
import win32job
import win32process

STILL_ACTIVE = 259


# --------------------------------------------------------------------------- jobs
def create_kill_on_close_job():
    """A job whose death takes every process inside it with it."""
    job = win32job.CreateJobObject(None, "")
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    return job


def assign_to_job(job, pid: int) -> bool:
    """Put *pid* (and everything it later spawns) under *job*.

    Can legitimately fail with ACCESS_DENIED when the child already belongs to a
    job that forbids nesting; callers fall back to taskkill_tree().
    """
    try:
        handle = win32api.OpenProcess(
            win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid
        )
    except Exception:
        return False
    try:
        win32job.AssignProcessToJobObject(job, handle)
        return True
    except Exception:
        return False
    finally:
        win32api.CloseHandle(handle)


def terminate_job(job) -> bool:
    try:
        win32job.TerminateJobObject(job, 1)
        return True
    except Exception:
        return False


def close_handle(handle) -> None:
    try:
        win32api.CloseHandle(handle)
    except Exception:
        pass


# ----------------------------------------------------------------------- liveness
def process_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    except Exception:
        return False
    try:
        return win32process.GetExitCodeProcess(handle) == STILL_ACTIVE
    finally:
        win32api.CloseHandle(handle)


def taskkill_tree(pid: int) -> bool:
    """Last-resort tree kill for when the job object could not be assigned."""
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=15,
        )
        return True
    except Exception:
        return False


# -------------------------------------------------------------------------- ports
class _TcpRow(ctypes.Structure):
    _fields_ = [
        ("dwState", wintypes.DWORD),
        ("dwLocalAddr", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("dwRemoteAddr", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
        ("dwOwningPid", wintypes.DWORD),
    ]


class _Tcp6Row(ctypes.Structure):
    _fields_ = [
        ("ucLocalAddr", ctypes.c_ubyte * 16),
        ("dwLocalScopeId", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("ucRemoteAddr", ctypes.c_ubyte * 16),
        ("dwRemoteScopeId", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
        ("dwState", wintypes.DWORD),
        ("dwOwningPid", wintypes.DWORD),
    ]


_AF_INET, _AF_INET6 = 2, 23
_TCP_TABLE_OWNER_PID_LISTENER = 3


def _listeners_for_family(family: int, row_type) -> dict[int, int]:
    size = wintypes.DWORD(0)
    iphlpapi = ctypes.windll.iphlpapi
    iphlpapi.GetExtendedTcpTable(
        None, ctypes.byref(size), False, family, _TCP_TABLE_OWNER_PID_LISTENER, 0
    )
    if not size.value:
        return {}
    buf = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetExtendedTcpTable(
        buf, ctypes.byref(size), False, family, _TCP_TABLE_OWNER_PID_LISTENER, 0
    ) != 0:
        return {}
    count = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value
    rows = ctypes.cast(
        ctypes.byref(buf, ctypes.sizeof(wintypes.DWORD)), ctypes.POINTER(row_type)
    )
    found: dict[int, int] = {}
    for i in range(count):
        row = rows[i]
        port = socket.ntohs(row.dwLocalPort & 0xFFFF)
        found.setdefault(port, row.dwOwningPid)
    return found


def listening_ports() -> dict[int, int]:
    """{port: owning pid} for every TCP listener, IPv4 and IPv6.

    Reads the kernel TCP table rather than probing with bind().  A bind probe
    against 127.0.0.1 silently reports "free" for a service listening on
    0.0.0.0 -- Windows permits both bindings to coexist -- which would defeat
    the adoption guard for anything serving the LAN, and would call a service
    "stopped" while it was still up.
    """
    ports: dict[int, int] = {}
    for family, row_type in ((_AF_INET, _TcpRow), (_AF_INET6, _Tcp6Row)):
        try:
            ports.update(_listeners_for_family(family, row_type))
        except Exception:
            pass
    return ports


def port_in_use(port: int | None) -> bool:
    if not port:
        return False
    return port in listening_ports()


def pid_on_port(port: int | None) -> int | None:
    """PID of the LISTENING owner of *port*, or None."""
    if not port:
        return None
    return listening_ports().get(port)


def describe_pid(pid: int) -> str:
    try:
        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    except Exception:
        return f"PID {pid}"
    try:
        return f"{win32process.GetModuleFileNameEx(handle, 0).rsplit(chr(92), 1)[-1]} (PID {pid})"
    except Exception:
        return f"PID {pid}"
    finally:
        win32api.CloseHandle(handle)
