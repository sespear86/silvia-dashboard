"""Share files with other family devices through the dashboard.

Files live in this computer's file-share folder. A name is only the file's
own name, so a request cannot read or write outside that folder.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

MAX_BYTES = 10 * 1024 * 1024 * 1024
_CHUNK = 1024 * 1024
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ ()-]{0,179}$")
_TOO_BIG = "that file is over 10 GB"


def share_dir() -> Path:
    path = Path(__file__).resolve().parent / "file-share"
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_name(value: object) -> str:
    """The file name only. Rejects folders and parent paths."""
    text = str(value or "").strip().replace("\\", "/")
    name = text.split("/")[-1].strip()
    if not _NAME.fullmatch(name) or name in {".", ".."}:
        raise ValueError("that file name is not allowed")
    return name


def _path(name: str) -> Path:
    folder = share_dir().resolve()
    path = (folder / safe_name(name)).resolve()
    if path.parent != folder:
        raise ValueError("that file name is not allowed")
    return path


def list_shared() -> list[dict[str, Any]]:
    folder = share_dir()
    rows: list[dict[str, Any]] = []
    for item in folder.iterdir():
        if not item.is_file() or item.name.startswith("."):
            continue
        try:
            stat = item.stat()
            rows.append({"name": item.name, "bytes": int(stat.st_size), "modified": int(stat.st_mtime)})
        except OSError:
            continue
    rows.sort(key=lambda row: str(row["name"]).lower())
    return rows


def add_shared(source: Path) -> dict[str, Any]:
    """Copy a chosen file into the share. The original stays where it is."""
    src = Path(source)
    if not src.is_file():
        return {"ok": False, "reason": "that file is not there"}
    size = src.stat().st_size
    if size > MAX_BYTES:
        return {"ok": False, "reason": _TOO_BIG}
    dest = _path(src.name)
    shutil.copy2(src, dest)
    return {"ok": True, "name": dest.name, "bytes": dest.stat().st_size}


def read_shared(name: str) -> bytes:
    path = _path(name)
    if not path.is_file():
        raise FileNotFoundError(name)
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise ValueError(_TOO_BIG)
    return path.read_bytes()


def save_shared(name: str, data: bytes) -> dict[str, Any]:
    if len(data) > MAX_BYTES:
        return {"ok": False, "reason": _TOO_BIG}
    path = _path(name)
    path.write_bytes(data)
    return {"ok": True, "name": path.name, "bytes": len(data)}


def shared_file(name: str) -> tuple[Path, int]:
    """The file and its size. Raises when it is missing or over the cap."""
    path = _path(name)
    if not path.is_file():
        raise FileNotFoundError(name)
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise ValueError(_TOO_BIG)
    return path, size


def save_stream(name: str, chunks: Iterator[bytes]) -> dict[str, Any]:
    """Write a file in pieces, then publish it under its real name."""
    final = _path(name)
    partial = share_dir() / f".{final.name}.partial"
    written = 0
    try:
        with partial.open("wb") as handle:
            for chunk in chunks:
                block = bytes(chunk)
                written += len(block)
                if written > MAX_BYTES:
                    raise ValueError(_TOO_BIG)
                handle.write(block)
        os.replace(partial, final)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    return {"ok": True, "name": final.name, "bytes": written}


# Same packet as the header can already hold the start of the file.
_PENDING: dict[int, bytes] = {}


def _iter_exact(sock: socket.socket, count: int) -> Iterator[bytes]:
    """Yield count bytes, including bytes already received with the header line."""
    if count < 0:
        raise OSError("the file was cut off")
    pending = _PENDING.pop(id(sock), b"")
    if len(pending) > count:
        if count:
            yield pending[:count]
        _PENDING[id(sock)] = pending[count:]
        return
    if pending:
        yield pending
        count -= len(pending)
    while count:
        data = sock.recv(min(_CHUNK, count))
        if not data:
            raise OSError("the file was cut off")
        yield data
        count -= len(data)


def _read_exact(sock: socket.socket, count: int) -> bytes:
    """Read count bytes, including bytes already received with the header line."""
    return b"".join(_iter_exact(sock, count))


def _read_line(sock: socket.socket, limit: int = 65536) -> bytes:
    data = _PENDING.pop(id(sock), b"")
    while b"\n" not in data and len(data) < limit:
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
    line, sep, rest = data.partition(b"\n")
    if sep and rest:
        _PENDING[id(sock)] = rest
    return line


def send_shared(ip: str, name: str, *, port: int = 54731, timeout: float = 30.0) -> dict[str, Any]:
    """Copy one shared file onto another family device."""
    from remote_sessions import _caller_device_id

    safe = safe_name(name)
    path, size = shared_file(safe)
    payload = {
        "action": "put-file",
        "text": f"{safe}|{size}",
        "device_id": _caller_device_id(),
    }
    with socket.create_connection((ip, int(port)), timeout=timeout) as sock:
        sock.settimeout(timeout)
        try:
            sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            with path.open("rb") as handle:
                while True:
                    blob = handle.read(_CHUNK)
                    if not blob:
                        break
                    sock.sendall(blob)
            line = _read_line(sock)
        finally:
            _PENDING.pop(id(sock), None)
    if not line:
        return {"ok": False, "reason": "no-answer"}
    result = json.loads(line.decode("utf-8"))
    return result if isinstance(result, dict) else {"ok": False, "reason": "bad-answer"}


def receive_shared(ip: str, name: str, *, port: int = 54731, timeout: float = 30.0) -> dict[str, Any]:
    """Copy one file from another family device into this share."""
    from remote_sessions import _caller_device_id

    safe = safe_name(name)
    payload = {"action": "get-file", "text": safe, "device_id": _caller_device_id()}
    with socket.create_connection((ip, int(port)), timeout=timeout) as sock:
        sock.settimeout(timeout)
        try:
            sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            line = _read_line(sock)
            if not line:
                return {"ok": False, "reason": "no-answer"}
            result = json.loads(line.decode("utf-8"))
            if not isinstance(result, dict) or not result.get("ok"):
                return result if isinstance(result, dict) else {"ok": False, "reason": "bad-answer"}
            count = int(result.get("bytes") or 0)
            if count < 0 or count > MAX_BYTES:
                return {"ok": False, "reason": _TOO_BIG}
            saved = save_stream(str(result.get("name") or safe), _iter_exact(sock, count))
        finally:
            _PENDING.pop(id(sock), None)
    return saved
