"""Which MetaTrader 5 terminal TradeDen may use, and whether it is running.

Several MT5 terminals are installed on this machine. `mt5.initialize()` without a path attaches to
whichever one it finds: between 2026-11-24 and 2026-12-12 that was repeatedly another broker's terminal, whose
server clock differs from IC Markets, so every bar was normalised hours away from its real time (see
docs/SYSTEM_RECOVERY_2026-12-14.md). Every MT5 connection therefore goes through `initialize()` here:

  TRADING_HUB_MT5_TERMINAL_PATH           full path of the one terminal64.exe to use
  TRADING_HUB_MT5_EXPECTED_SERVER_PREFIX  account server must start with this (e.g. ICMarkets), because
                                          TRADING_HUB_MT5_SOURCE_TIMEZONE is only verified for that broker

Nothing here logs in, changes the terminal or places orders. Account numbers and servers are never logged.
"""
from __future__ import annotations

import ctypes
import json
import os
import time
from pathlib import Path
from typing import Any

PATH_ENV = "TRADING_HUB_MT5_TERMINAL_PATH"
SERVER_ENV = "TRADING_HUB_MT5_EXPECTED_SERVER_PREFIX"
EXECUTABLES = ("terminal64.exe", "terminal.exe")


def configured_path() -> str | None:
    return (os.getenv(PATH_ENV) or "").strip() or None


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def identity_error(mt5: Any, terminal: Any | None = None) -> str | None:
    """Why the connected terminal is not the configured one, or None. Unset expectations are not checked."""
    expected = configured_path()
    if expected:
        terminal = terminal if terminal is not None else mt5.terminal_info()
        actual = getattr(terminal, "path", None)
        if not actual or not _same(actual, os.path.dirname(expected)):
            return "WRONG_TERMINAL: MT5 attached to a different installation than " + PATH_ENV
    prefix = (os.getenv(SERVER_ENV) or "").strip()
    if prefix:
        account = mt5.account_info()
        if account is None:
            return "ACCOUNT_NOT_READY: the terminal has no logged-in account yet"
        if not str(getattr(account, "server", "")).lower().startswith(prefix.lower()):
            return f"WRONG_BROKER: the terminal is logged in to a server that is not {prefix}*; the time basis is unverified there"
    return None


def initialize(mt5: Any, timeout: int = 30000) -> tuple[bool, str | None]:
    """Attach to (or start) the configured terminal and verify its identity; detaches on a mismatch."""
    path = configured_path()
    ok = bool(mt5.initialize(path=path, timeout=timeout) if path else mt5.initialize())
    if not ok:
        return False, str(getattr(mt5, "last_error", lambda: "MT5 terminal is unavailable")())
    problem = identity_error(mt5)
    if problem:
        mt5.shutdown()
        return False, problem
    return True, None


def running_executables() -> list[str] | None:
    """Full paths of running MT5 terminals, or None when the process list cannot be read."""
    if os.name != "nt":
        return None
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("priority", w.LONG),
                    ("flags", w.DWORD), ("name", w.WCHAR * 260)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    k.OpenProcess.restype = w.HANDLE
    k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    k.CloseHandle.argtypes = [w.HANDLE]
    snap = k.CreateToolhelp32Snapshot(0x2, 0)
    if snap in (None, w.HANDLE(-1).value):
        return None
    found, entry = [], Entry()
    entry.dwSize = ctypes.sizeof(Entry)
    try:
        ok = k.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.name.lower() in EXECUTABLES:
                handle = k.OpenProcess(0x1000, False, entry.pid)      # PROCESS_QUERY_LIMITED_INFORMATION
                if handle:
                    try:
                        size = w.DWORD(1024)
                        buffer = ctypes.create_unicode_buffer(size.value)
                        if k.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                            found.append(buffer.value)
                    finally:
                        k.CloseHandle(handle)
            ok = k.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k.CloseHandle(snap)
    return found


def process_running() -> bool:
    """Is the configured terminal (any terminal when none is configured) running? Unknown counts as no:
    the caller uses this to avoid relaunching a terminal its owner closed."""
    running = running_executables()
    if not running:
        return False
    expected = configured_path()
    return any(_same(p, expected) for p in running) if expected else True


def history_lag(bars: dict[str, list[dict[str, Any]]], raw_tick_epoch: float | None,
                seconds: dict[str, int]) -> list[str]:
    """Timeframes whose newest bar ended before the latest tick.

    MT5 always has a forming bar that contains the latest tick. When it does not, the terminal has not
    finished synchronising that timeframe (after a reconnect or wake from sleep) and its newest bar is a
    half-built candle that the clock alone would wrongly treat as closed.
    """
    if raw_tick_epoch is None:
        return []
    return [tf for tf, rows in bars.items() if tf in seconds and rows
            and float(raw_tick_epoch) >= float(rows[-1]["time"]) + seconds[tf]]


def events_file() -> Path:
    from storage_config import data_directory
    return data_directory() / "ops" / "mt5_events.jsonl"


def log_event(state: str, detail: str | None = None) -> None:
    """Append one connection transition. Never raises: logging must not break data collection."""
    try:
        path = events_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"at": time.time(), "state": state, "detail": detail}) + "\n")
    except OSError:
        pass
