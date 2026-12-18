"""Family Pack installer portions, launched and updated from the dashboard.

The portion names match the installer. Update all never runs uninstall.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

# Same order and ids as family-stack stack.PORTIONS.
PORTIONS: tuple[tuple[str, str, str], ...] = (
    ("tailscale", "1. Tailscale", "Install Tailscale so this PC can reach the family hub from another network, and record the hub address."),
    ("rustdesk", "2. RustDesk", "Install RustDesk and start its service."),
    ("mempalace", "3. MemPalace", "Install the Visual C++ runtime, Python, and uv when they are missing, then copy the hub scripts and schedule the tasks."),
    ("dashboard", "4. Dashboard", "Install Python when it is missing, record the family hub, then copy the Silvia dashboard. Later program-file updates use the dashboard update pipeline."),
    ("launchers", "5. Launchers", "Write the Alpha launcher and the normal launcher, plus their shortcuts."),
    ("grok-tui", "6. Grok Build TUI", "Install the Visual C++ runtime, memory setting, playbooks, Node.js, uv, and no-account plugins when they are missing, then download the Grok Build program."),
    ("grok-bot", "7. Grok Bot", "Install Node.js, uv, and the no-account plugins when they are missing, then download and install Grok Bot."),
)

# portion: re-run the installer portion. dashboard: the Pi manifest pipeline. none: no update.
_UPDATE_KIND = {
    "tailscale": "portion",
    "rustdesk": "portion",
    "mempalace": "portion",
    "dashboard": "dashboard",
    "launchers": "portion",
    "grok-tui": "portion",
    "grok-bot": "portion",
}


def components() -> list[dict[str, Any]]:
    """Every installer portion, then uninstall. Uninstall is not an update."""
    rows = [_row(key, title, text, _UPDATE_KIND[key]) for key, title, text in PORTIONS]
    rows.append(
        _row(
            "uninstall",
            "Uninstall everything",
            "Remove the portions above. It does not delete Documents, Downloads, Pictures, Videos, or a saved Grok sign-in.",
            "none",
        )
    )
    return rows


def _row(key: str, title: str, text: str, kind: str) -> dict[str, Any]:
    return {
        "id": key,
        "title": title,
        "text": text,
        "update_kind": kind,
        "launch_label": "Uninstall" if key == "uninstall" else "Launch",
    }


def update_ids() -> list[str]:
    """Components that have an update action. Uninstall is never one of them."""
    return [row["id"] for row in components() if row["update_kind"] != "none"]


def stack_main() -> Path:
    return Path.home() / ".grok" / "family-stack" / "__main__.py"


def portion_argv(name: str) -> list[str]:
    """The installer command for one portion. This does not run it."""
    key = str(name or "").strip().lower()
    known = {row["id"] for row in components()}
    if key not in known:
        raise ValueError("unknown portion " + key)
    python = Path(r"C:\Python314\python.exe")
    if not python.is_file():
        found = shutil.which("python")
        python = Path(found) if found else Path("python")
    return [
        str(python),
        "-S",
        "-u",
        str(stack_main()),
        "portion",
        key,
        "--prefix",
        str(Path.home()),
    ]


def _home() -> Path:
    return Path.home() / ".grok"


def is_installed(component_id: str) -> bool:
    return _installed(component_id)


def _installed(component_id: str) -> bool:
    home = _home()
    checks = {
        "tailscale": lambda: shutil.which("tailscale") is not None,
        "rustdesk": lambda: Path(r"C:\Program Files\RustDesk\rustdesk.exe").is_file()
        or Path(r"C:\Program Files (x86)\RustDesk\rustdesk.exe").is_file(),
        "mempalace": lambda: (home / "mempalace-stack" / "scripts").is_dir(),
        "dashboard": lambda: (home / "silvia-dashboard" / "__main__.py").is_file(),
        "launchers": lambda: (home / "launchers").is_dir(),
        "grok-tui": lambda: (home / "bin" / "grok.exe").is_file(),
        "grok-bot": lambda: shutil.which("grok") is not None or (home / "bin" / "grok.exe").is_file(),
    }
    check = checks.get(component_id)
    if check is None:
        return False
    try:
        return bool(check())
    except OSError:
        return False


def check_component(component_id: str) -> dict[str, Any]:
    """Whether this component has an update ready. Does not install it."""
    key = str(component_id or "").strip().lower()
    row = next((item for item in components() if item["id"] == key), None)
    if row is None:
        return {"ok": False, "id": key, "available": False, "reason": "unknown portion"}
    kind = str(row["update_kind"])
    if kind == "none":
        return {"ok": True, "id": key, "installed": False, "available": False, "reason": "no separate update", "update_kind": kind}
    if kind == "dashboard":
        import dashboard_update

        found = dashboard_update.check_for_update(Path(__file__).resolve().parent)
        installed = _installed(key)
        return {
            "ok": True,
            "id": key,
            "installed": installed,
            "available": bool(found.get("available")),
            "reason": str(found.get("reason") or ("update ready" if found.get("available") else "current")),
            "update_kind": kind,
            "files": list(found.get("files") or []),
        }
    installed = _installed(key)
    # A missing install is not an update. Only a newer published copy counts.
    return {
        "ok": True,
        "id": key,
        "installed": installed,
        "available": False,
        "reason": "current" if installed else "not installed",
        "update_kind": kind,
    }


def nav_title(checks: dict[str, dict[str, Any]] | None) -> str:
    """Left-nav title. A dot means at least one listed item has an update."""
    ready = any(bool(item.get("available")) for item in (checks or {}).values())
    return "Family Pack ●" if ready else "Family Pack"


def check_all() -> dict[str, dict[str, Any]]:
    return {row["id"]: check_component(row["id"]) for row in components()}


def program_path(component_id: str) -> Path | None:
    """The program or folder Launch opens after the portion has run."""
    key = str(component_id or "").strip().lower()
    program = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
    local = Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"))
    home = _home()
    paths = {
        "tailscale": program / "Tailscale" / "tailscale-ipn.exe",
        "rustdesk": program / "RustDesk" / "RustDesk.exe",
        "mempalace": home / "mempalace-stack" / "scripts",
        "dashboard": home / "silvia-dashboard" / "__main__.py",
        "launchers": home / "launchers",
        "grok-tui": home / "launchers" / "Launch-Grok-Build-TUI.ps1",
        "grok-bot": local / "Programs" / "Grok Bot" / "Grok Bot.exe",
    }
    return paths.get(key)


def open_component(component_id: str) -> dict[str, Any]:
    """Open the installed program. A missing file is not reported as success."""
    import os

    key = str(component_id or "").strip().lower()
    if key == "dashboard":
        return {"ok": True, "opened": False, "reason": "the dashboard is already open"}
    if key == "mempalace":
        completed = subprocess.run(
            ["schtasks", "/Run", "/TN", "MemPalaceMCP-HTTP"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        if completed.returncode != 0:
            return {"ok": False, "opened": False, "reason": "MemPalace did not start"}
        return {"ok": True, "opened": True, "reason": "MemPalace is starting"}
    path = program_path(key)
    if path is None:
        return {"ok": False, "opened": False, "reason": "this item does not open a program"}
    if not path.exists():
        return {"ok": False, "opened": False, "reason": "not installed", "path": str(path)}
    if path.is_dir():
        os.startfile(path)  # noqa: S606
        return {"ok": True, "opened": True, "path": str(path)}
    if path.suffix.lower() == ".ps1":
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)],
            cwd=str(Path.home()),
        )
    else:
        subprocess.Popen([str(path)])
    return {"ok": True, "opened": True, "path": str(path)}


def launch_component(name: str) -> dict[str, Any]:
    """Open the installed app. This does not run the installer."""
    opened = open_component(name)
    opened["portion"] = str(name or "").strip().lower()
    return opened


def run_portion(name: str) -> dict[str, Any]:
    """Run one installer portion. Uninstall runs only when that name is passed."""
    key = str(name or "").strip().lower()
    if not stack_main().is_file():
        return {"ok": False, "portion": key, "reason": "the family stack is not installed"}
    try:
        argv = portion_argv(key)
    except ValueError as exc:
        return {"ok": False, "portion": key, "reason": str(exc)}
    completed = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=0x08000000 if __import__("os").name == "nt" else 0,
    )
    line = ""
    for candidate in reversed((completed.stdout or "").splitlines()):
        if candidate.startswith("{"):
            line = candidate
            break
    if not line:
        return {
            "ok": completed.returncode == 0,
            "portion": key,
            "reason": (completed.stderr or completed.stdout or "no result")[-300:],
        }
    try:
        result = json.loads(line)
    except json.JSONDecodeError:
        return {"ok": False, "portion": key, "reason": "the portion did not return json"}
    if not isinstance(result, dict):
        return {"ok": False, "portion": key, "reason": "the portion did not return json"}
    return result


def apply_update(component_id: str) -> dict[str, Any]:
    """Apply one component update. A current or publisher dashboard is left as it is."""
    found = check_component(component_id)
    if found.get("update_kind") == "none":
        return {"ok": False, "id": component_id, "reason": "no separate update"}
    if not found.get("available"):
        return {"ok": True, "id": component_id, "applied": False, "reason": found.get("reason") or "current"}
    if found.get("update_kind") == "dashboard":
        import dashboard_update

        applied = dashboard_update.apply_available(Path(__file__).resolve().parent)
        applied["id"] = component_id
        return applied
    result = run_portion(component_id)
    result["id"] = component_id
    result["applied"] = bool(result.get("ok"))
    return result


def apply_ready() -> list[dict[str, Any]]:
    """Apply every ready update. Uninstall is not a member of this list."""
    applied: list[dict[str, Any]] = []
    for key in update_ids():
        found = check_component(key)
        if found.get("available"):
            applied.append(apply_update(key))
    return applied
