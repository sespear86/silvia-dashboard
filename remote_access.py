"""Per-device allow or block for remote work through the dashboard.

The file stays on this computer. An update does not replace it.
"""
from __future__ import annotations

import json
from pathlib import Path

_NAME = "remote-access.json"


def access_path() -> Path:
    return Path(__file__).resolve().parent / _NAME


def blocked_ids() -> set[str]:
    path = access_path()
    if not path.is_file():
        return set()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    rows = payload.get("blocked") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return set()
    return {str(item).strip().lower() for item in rows if str(item).strip()}


def remote_blocked(device_id: str) -> bool:
    text = str(device_id or "").strip().lower()
    return bool(text) and text in blocked_ids()


def set_remote_blocked(device_id: str, blocked: bool) -> None:
    text = str(device_id or "").strip().lower()
    if not text:
        return
    current = blocked_ids()
    if blocked:
        current.add(text)
    else:
        current.discard(text)
    path = access_path()
    path.write_text(
        json.dumps({"blocked": sorted(current)}, indent=2) + "\n",
        encoding="utf-8",
    )


def toggle_remote(device_id: str) -> bool:
    """Flip one device. Return True when remote work is now blocked."""
    blocked = not remote_blocked(device_id)
    set_remote_blocked(device_id, blocked)
    return blocked
