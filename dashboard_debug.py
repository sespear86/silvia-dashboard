"""Diagnostic record for every Silvia dashboard feature.

Debug on shows this report on any page. The same lines are appended to
debug.log. A password, token, or secret value is not written.
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

_lock = threading.Lock()
_lines: list[str] = []
_last: dict[str, str] = {}
_MAX = 200
_FILE_KEEP = 1500
_SECRET = re.compile(r"(?i)\b(password|token|secret|authorization)\b\s*[:=]\s*\S+")
FEATURES = (
    "health",
    "sessions",
    "pictures",
    "files",
    "projects",
    "family-pack",
    "updates",
    "listener",
    "boot",
    "windows-login",
)


def log_path() -> Path:
    override = os.environ.get("SILVIA_DASHBOARD_DEBUG_LOG", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".grok" / "silvia-dashboard" / "debug.log"


def _clean(detail: str) -> str:
    text = str(detail or "").replace("\n", " ").strip()
    return _SECRET.sub(r"\1=<hidden>", text)[:300]


def note(
    event: str,
    detail: str = "",
    *,
    feature: str = "",
    ok: bool | None = None,
    repeat: bool = True,
) -> None:
    """Record one diagnostic line. Secrets are not written.

    repeat=False keeps a status that has not changed out of the log, so a
    healthy check does not push a real failure off the end.
    """
    stamp = time.strftime("%H:%M:%S")
    parts = [stamp]
    if feature:
        parts.append(feature)
    if ok is True:
        parts.append("ok")
    elif ok is False:
        parts.append("fail")
    parts.append(str(event or "event"))
    extra = _clean(detail)
    text = " ".join(parts)
    if extra:
        text += " " + extra
    key = f"{feature}:{event}"
    with _lock:
        if not repeat and _last.get(key) == text[9:]:
            return
        _last[key] = text[9:]
        _lines.append(text)
        del _lines[:-_MAX]
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")
        if path.stat().st_size > 400_000:
            kept = path.read_text(encoding="utf-8", errors="replace").splitlines()[-_FILE_KEEP:]
            path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    except OSError:
        return


def snapshot() -> str:
    """Current state of each dashboard feature. No secret values."""
    lines = ["Debug report", "features " + ", ".join(FEATURES)]
    try:
        from boot_start import enabled, launch_command

        command = launch_command()
        lines.append(f"boot {'on' if enabled() else 'off'} tray={'yes' if '--tray' in command else 'no'}")
    except Exception as exc:
        lines.append(f"boot fail {type(exc).__name__}")
    try:
        import socket

        with socket.create_connection(("127.0.0.1", 54731), timeout=1):
            lines.append("listener up")
    except OSError:
        lines.append("listener down")
    try:
        from project_store import local_projects

        rows = local_projects()
        shared = sum(1 for row in rows if row.get("shared"))
        lines.append(f"projects listed={len(rows)} shared={shared}")
    except Exception as exc:
        lines.append(f"projects fail {type(exc).__name__}")
    try:
        from file_share import list_shared

        lines.append(f"files count={len(list_shared())}")
    except Exception as exc:
        lines.append(f"files fail {type(exc).__name__}")
    try:
        from windows_login import installed_root, load

        choice = str(load(installed_root()).get("windows_login") or "missing")
        lines.append("windows-login " + choice)
    except Exception as exc:
        lines.append(f"windows-login fail {type(exc).__name__}")
    lines.append("recent")
    lines.extend(recent(40) or ["No events yet."])
    return "\n".join(lines)


def recent(limit: int = 12) -> list[str]:
    keep = max(1, limit)
    with _lock:
        lines = list(_lines[-keep:])
    if lines:
        return lines
    try:
        stored = log_path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return stored[-keep:]
