"""Device names shown on the Silvia dashboard.

A device's own nickname is broadcast to every family dashboard.
A personal nickname for another device stays on this computer.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def store_dir() -> Path:
    override = os.environ.get("SILVIA_DASHBOARD_HOME", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".grok" / "silvia-dashboard"


def clean_nickname(value: str) -> str:
    return " ".join(str(value or "").split())[:48]


def own_nickname() -> str:
    path = store_dir() / "device-nickname.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    return clean_nickname(str(data.get("nickname") or ""))


def save_own(value: str) -> str:
    """Save this device's broadcast name. An empty name clears it."""
    nick = clean_nickname(value)
    path = store_dir() / "device-nickname.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not nick:
        path.unlink(missing_ok=True)
        return ""
    path.write_text(json.dumps({"nickname": nick}, indent=2) + "\n", encoding="utf-8")
    return nick


def _local_map() -> dict[str, str]:
    path = store_dir() / "device-nicknames-local.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    found = data.get("by_id") if isinstance(data, dict) else None
    if not isinstance(found, dict):
        return {}
    out = {}
    for key, value in found.items():
        nick = clean_nickname(str(value or ""))
        if nick:
            out[str(key)] = nick
    return out


def local_nickname(device_id: str) -> str:
    return _local_map().get(str(device_id or ""), "")


def save_local(device_id: str, value: str) -> str:
    """Save a personal name for another device. It is not broadcast."""
    key = str(device_id or "").strip()
    nick = clean_nickname(value)
    path = store_dir() / "device-nicknames-local.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    found = _local_map()
    if not key:
        return ""
    if nick:
        found[key] = nick
    else:
        found.pop(key, None)
    path.write_text(json.dumps({"by_id": found}, indent=2) + "\n", encoding="utf-8")
    return nick


def present(device: dict[str, Any]) -> tuple[str, str]:
    """Primary line and the original computer name in parentheses."""
    host = str(device.get("hostname") or "").strip()
    roster = str(device.get("roster_name") or "").strip()
    if device.get("local"):
        broadcast = own_nickname()
    else:
        broadcast = clean_nickname(str(device.get("broadcast_nickname") or ""))
    personal = local_nickname(str(device.get("id") or ""))
    short = roster if roster and roster.lower() != host.lower() else host
    public = broadcast or short or host
    if personal:
        primary = f"{personal} aka {public}"
    else:
        primary = public or host
    secondary = f"({host})" if host and primary.lower() != host.lower() else ""
    return primary, secondary
