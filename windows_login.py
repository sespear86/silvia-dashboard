"""This PC's Windows account for family connections.

The password is protected by Windows for this user. The file never holds
the password in clear text. A declined prompt stores no password.
"""
from __future__ import annotations

import base64
import json
import socket
from ctypes import wintypes
import ctypes
from pathlib import Path
from typing import Any

_ENTROPY = b"family-grok-windows-login"
_UI_FORBIDDEN = 0x1
_CRED_TYPE_DOMAIN_PASSWORD = 2
_CRED_PERSIST_LOCAL_MACHINE = 2


def store_path(root: Path) -> Path:
    return Path(root) / "windows-login.json"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _blob(data: bytes) -> tuple[_Blob, Any]:
    buffer = ctypes.create_string_buffer(data)
    blob = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    return blob, buffer


def _crypt32() -> Any:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_Blob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_Blob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = crypt32.CryptProtectData.argtypes
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    return crypt32


def protect(password: str) -> str:
    """Windows DPAPI for this user. The same entropy is used by the installer."""
    crypt32 = _crypt32()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    incoming, keep_in = _blob(password.encode("utf-8"))
    entropy, keep_entropy = _blob(_ENTROPY)
    outgoing = _Blob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(incoming),
        None,
        ctypes.byref(entropy),
        None,
        None,
        _UI_FORBIDDEN,
        ctypes.byref(outgoing),
    )
    del keep_in, keep_entropy
    if not ok:
        raise OSError("the password could not be protected")
    try:
        raw = ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        kernel32.LocalFree(outgoing.pbData)
    return base64.b64encode(raw).decode("ascii")


def unprotect(protected: str) -> str:
    crypt32 = _crypt32()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    incoming, keep_in = _blob(base64.b64decode(protected))
    entropy, keep_entropy = _blob(_ENTROPY)
    outgoing = _Blob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(incoming),
        None,
        ctypes.byref(entropy),
        None,
        None,
        _UI_FORBIDDEN,
        ctypes.byref(outgoing),
    )
    del keep_in, keep_entropy
    if not ok:
        raise OSError("the saved password could not be read")
    try:
        raw = ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        kernel32.LocalFree(outgoing.pbData)
    return raw.decode("utf-8")


def _write(root: Path, payload: dict[str, Any]) -> None:
    path = store_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def load(root: Path) -> dict[str, Any]:
    path = store_path(root)
    if not path.is_file():
        return {"windows_login": "missing"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"windows_login": "missing"}
    if not isinstance(data, dict):
        return {"windows_login": "missing"}
    choice = str(data.get("choice") or "")
    if choice == "not-at-this-time":
        return {"windows_login": "not-at-this-time"}
    if choice != "saved":
        return {"windows_login": "missing"}
    try:
        password = unprotect(str(data.get("protected") or ""))
    except (OSError, ValueError):
        return {"windows_login": "missing"}
    return {
        "windows_login": "saved",
        "username": str(data.get("username") or ""),
        "password": password,
    }


def public_record(root: Path) -> dict[str, Any]:
    """What a family computer may receive. A decline has no password."""
    found = load(root)
    choice = found.get("windows_login")
    if choice == "saved" and found.get("username") and found.get("password"):
        return {
            "ok": True,
            "windows_login": "saved",
            "username": found["username"],
            "password": found["password"],
        }
    if choice == "not-at-this-time":
        return {"ok": True, "windows_login": "not-at-this-time"}
    return {"ok": False, "reason": "no-windows-login"}


def remember_target(target: str, username: str, password: str) -> bool:
    """Tell Windows the account to use when connecting to target. Never raises."""
    if not target or not username or not password:
        return False

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.c_void_p),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    raw = password.encode("utf-16-le")
    blob = ctypes.create_string_buffer(raw)
    cred = CREDENTIALW()
    cred.Type = _CRED_TYPE_DOMAIN_PASSWORD
    cred.TargetName = target
    cred.CredentialBlobSize = len(raw)
    cred.CredentialBlob = ctypes.cast(blob, ctypes.c_void_p)
    cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = username
    cred.Comment = "Family dashboard Windows login"
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
    advapi.CredWriteW.restype = wintypes.BOOL
    return bool(advapi.CredWriteW(ctypes.byref(cred), 0))


def forget_target(target: str) -> None:
    if not target:
        return
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi.CredDeleteW.restype = wintypes.BOOL
    advapi.CredDeleteW(target, _CRED_TYPE_DOMAIN_PASSWORD, 0)


def save(root: Path, username: str, password: str, *, touch_vault: bool = True) -> dict[str, Any]:
    account = str(username or "").strip()
    if not account or not password:
        return {"ok": False, "windows_login": "missing"}
    protected = protect(password)
    _write(root, {"choice": "saved", "username": account, "protected": protected})
    if touch_vault:
        remember_target(socket.gethostname(), account, password)
    return {"ok": True, "windows_login": "saved"}


def decline(root: Path, *, touch_vault: bool = True) -> dict[str, Any]:
    _write(root, {"choice": "not-at-this-time"})
    if touch_vault:
        forget_target(socket.gethostname())
    return {"ok": True, "windows_login": "not-at-this-time"}


def accept_offer(root: Path, offer: Path, *, touch_vault: bool = True) -> dict[str, Any]:
    """Read the installer's protected offer, store it, and delete the offer."""
    path = Path(offer)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"ok": False, "windows_login": "missing"}
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    if not isinstance(data, dict):
        return {"ok": False, "windows_login": "missing"}
    username = str(data.get("username") or "")
    protected = str(data.get("protected") or "")
    if not username or not protected:
        return {"ok": False, "windows_login": "missing"}
    try:
        password = unprotect(protected)
    except (OSError, ValueError):
        return {"ok": False, "windows_login": "missing"}
    return save(root, username, password, touch_vault=touch_vault)


def installed_root() -> Path:
    return Path(__file__).resolve().parent


def public_login() -> dict[str, Any]:
    return public_record(installed_root())
