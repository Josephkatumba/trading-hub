"""Encrypted local credential vault (Windows DPAPI, current-user scope).

Secrets (OAuth client secret, access and refresh tokens) are stored as one encrypted JSON
blob per name under ``~/.tradeden/credentials/<name>.bin`` (override the folder with
TRADEDEN_CREDENTIALS_DIR). The folder is deliberately outside the repository and outside
OneDrive, so secrets are never committed or synced.

Encryption uses ``CryptProtectData`` with the Windows logon of the user running the engine:
only that Windows user on this machine can decrypt the file. There is no plaintext
fallback: on a platform without DPAPI ``save`` refuses (fail-closed) and ``load`` returns
nothing. Values are never logged; ``describe`` reports which keys exist, not their values.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

_ENTROPY = b"TRADEDEN credential vault v1"
_NAME = re.compile(r"^[a-z0-9_-]{1,40}$")
_LOCK = threading.RLock()


class VaultUnavailable(RuntimeError):
    """No supported encryption backend on this platform."""


def vault_dir() -> Path:
    env = os.getenv("TRADEDEN_CREDENTIALS_DIR")
    return Path(env) if env else Path.home() / ".tradeden" / "credentials"


def available() -> bool:
    return sys.platform == "win32"


if sys.platform == "win32":
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob),
                                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                                            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _UI_FORBIDDEN = 0x1

    def _blob(data: bytes) -> tuple[_Blob, Any]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(fn, data: bytes, *, describe: bool) -> bytes:
        inp, _keep = _blob(data)
        ent, _keep2 = _blob(_ENTROPY)
        out = _Blob()
        args = (ctypes.byref(inp), "tradeden" if describe else None, ctypes.byref(ent), None, None, _UI_FORBIDDEN,
                ctypes.byref(out))
        if not fn(*args):
            raise OSError(ctypes.get_last_error(), "DPAPI call failed")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    def _protect(data: bytes) -> bytes:
        return _call(_crypt32.CryptProtectData, data, describe=True)

    def _unprotect(data: bytes) -> bytes:
        return _call(_crypt32.CryptUnprotectData, data, describe=False)
else:  # pragma: no cover - the engine runs on Windows (MT5); refuse rather than store plaintext
    def _protect(data: bytes) -> bytes:
        raise VaultUnavailable("encrypted credential storage requires Windows DPAPI")

    def _unprotect(data: bytes) -> bytes:
        raise VaultUnavailable("encrypted credential storage requires Windows DPAPI")


def _path(name: str) -> Path:
    if not _NAME.match(name):
        raise ValueError("invalid vault entry name")
    return vault_dir() / f"{name}.bin"


def load(name: str) -> dict[str, Any]:
    """Return the decrypted entry, or {} when it does not exist or cannot be decrypted."""
    path = _path(name)
    with _LOCK:
        try:
            raw = path.read_bytes()
        except OSError:
            return {}
        try:
            value = json.loads(_unprotect(raw).decode("utf-8"))
        except (OSError, ValueError, VaultUnavailable):
            return {}
    return value if isinstance(value, dict) else {}


def save(name: str, value: dict[str, Any]) -> None:
    """Encrypt and atomically replace the entry."""
    if not available():
        raise VaultUnavailable("encrypted credential storage requires Windows DPAPI")
    path = _path(name)
    blob = _protect(json.dumps(value, separators=(",", ":")).encode("utf-8"))
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, path)


def update(name: str, **changes: Any) -> dict[str, Any]:
    """Merge changes into the entry (a value of None removes that key) and save it."""
    with _LOCK:
        value = load(name)
        for key, item in changes.items():
            if item is None:
                value.pop(key, None)
            else:
                value[key] = item
        save(name, value)
        return value


def delete(name: str) -> bool:
    path = _path(name)
    with _LOCK:
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False


def describe(name: str) -> dict[str, Any]:
    """Non-secret summary for diagnostics: which keys are present, never their values."""
    value = load(name)
    return {"backend": "windows-dpapi" if available() else "unavailable", "present": bool(value),
            "keys": sorted(value)}
