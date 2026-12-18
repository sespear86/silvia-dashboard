"""Share a project folder through the Pi store.

Both computers can stay online. Each dashboard pushes its changes and pulls
the other computer's changes. The Pi keeps the latest copy, so pickup still
works after one computer goes offline.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from project_store_server import MAX_FILE, MAX_PROJECT, _SKIP_DIRS, _SKIP_NAMES, safe_rel

STORE_URL = "http://100.83.70.107:8875"
_REGISTRY = "projects.json"
_MARKERS = {
    ".git",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "SKILL.md",
    "stack.py",
    "__main__.py",
    "README.md",
}
_SKIP_PROJECTS = {"sessions", "projects"}


def projects_home() -> Path:
    return Path.home() / ".grok"


def _is_project(folder: Path) -> bool:
    try:
        names = {item.name for item in folder.iterdir()}
    except OSError:
        return False
    return bool(names & _MARKERS)


def discover_project_folders(home: Path | None = None) -> list[Path]:
    """Project folders on this computer. A new folder with project files is included."""
    root = Path(home) if home is not None else projects_home()
    found: list[Path] = []
    if not root.is_dir():
        return found
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith(".") or child.name in _SKIP_PROJECTS:
            continue
        if _is_project(child):
            found.append(child)
    picked = root / "projects"
    if picked.is_dir():
        for child in sorted(picked.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                found.append(child)
    return found


def local_projects(home: Path | None = None, registry: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Every project on this computer. Sharing is a separate flag."""
    root = Path(home) if home is not None else projects_home()
    rows = list(registry) if registry is not None else load_registry()
    shared_by_root: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            shared_by_root[str(Path(str(row.get("root") or "")).resolve())] = row
        except OSError:
            continue
    listed: list[dict[str, Any]] = []
    seen: set[str] = set()
    used_ids = {str(row.get("id") or "") for row in rows}
    for folder in discover_project_folders(root):
        try:
            resolved = str(folder.resolve())
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        current = shared_by_root.get(resolved)
        if current is not None:
            listed.append(
                {
                    "id": str(current.get("id") or ""),
                    "name": str(current.get("name") or folder.name),
                    "root": resolved,
                    "shared": True,
                    "updated": str(current.get("updated") or ""),
                    "session": current.get("session") if isinstance(current.get("session"), dict) else {},
                }
            )
            continue
        project_id = make_id(folder.name, folder, used_ids)
        used_ids.add(project_id)
        listed.append(
            {
                "id": project_id,
                "name": folder.name,
                "root": resolved,
                "shared": False,
                "updated": "",
                "session": {},
            }
        )
    for row in rows:
        try:
            resolved = str(Path(str(row.get("root") or "")).resolve())
        except OSError:
            continue
        if resolved in seen or not Path(resolved).is_dir():
            continue
        seen.add(resolved)
        listed.append(
            {
                "id": str(row.get("id") or ""),
                "name": str(row.get("name") or Path(resolved).name),
                "root": resolved,
                "shared": True,
                "updated": str(row.get("updated") or ""),
                "session": row.get("session") if isinstance(row.get("session"), dict) else {},
            }
        )
    return listed


def registry_path(root: Path | None = None) -> Path:
    folder = Path(root) if root is not None else Path(__file__).resolve().parent
    return folder / _REGISTRY


def load_registry(root: Path | None = None) -> list[dict[str, Any]]:
    path = registry_path(root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = data.get("projects") if isinstance(data, dict) else None
    return [row for row in rows or [] if isinstance(row, dict)]


def save_registry(rows: list[dict[str, Any]], root: Path | None = None) -> None:
    path = registry_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"projects": rows}, indent=2) + "\n", encoding="utf-8")


def slug(name: str) -> str:
    text = "".join(ch.lower() if ch.isalnum() else "-" for ch in str(name or "").strip())
    while "--" in text:
        text = text.replace("--", "-")
    return text.strip("-")[:40] or "project"


def make_id(name: str, folder: Path, existing: set[str]) -> str:
    base = slug(name)
    if base not in existing:
        return base
    digest = hashlib.sha256(str(folder).encode("utf-8")).hexdigest()[:6]
    return f"{base}-{digest}"[:49]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_tree(folder: Path) -> list[dict[str, Any]]:
    """Files inside the project. Secrets and dependency caches stay out."""
    root = Path(folder).resolve()
    rows = []
    total = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_path = path.relative_to(root)
        if any(part in _SKIP_DIRS or part in _SKIP_NAMES for part in rel_path.parts):
            continue
        if _runtime_rel(rel_path.as_posix()):
            continue
        rel = safe_rel(rel_path.as_posix())
        size = path.stat().st_size
        if size > MAX_FILE:
            raise ValueError("that file is over 100 MB")
        total += size
        if total > MAX_PROJECT:
            raise ValueError("that project is over 2 GB")
        rows.append({"path": rel, "sha256": _sha256(path), "bytes": size})
    return rows


def _request(url: str, data: bytes | None = None, method: str = "GET", headers: dict[str, str] | None = None, timeout: float = 30) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def _json(url: str, payload: dict | None = None, method: str = "GET") -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"} if data is not None else None
    try:
        status, body = _request(url, data, method, headers)
    except (OSError, urllib.error.URLError):
        return {"ok": False, "reason": "the project store did not answer"}
    try:
        parsed = json.loads(body.decode("utf-8")) if body else {}
    except json.JSONDecodeError:
        return {"ok": False, "reason": "bad-answer"}
    if not isinstance(parsed, dict):
        return {"ok": False, "reason": "bad-answer"}
    if status >= 400 and "ok" not in parsed:
        parsed["ok"] = False
    return parsed


def list_remote(base_url: str = STORE_URL) -> dict[str, Any]:
    return _json(base_url.rstrip("/") + "/projects")


def fetch_manifest(base_url: str, project_id: str) -> dict[str, Any]:
    found = _json(base_url.rstrip("/") + "/projects/" + project_id)
    if found.get("ok") and isinstance(found.get("project"), dict):
        return found["project"]
    return found


def _runtime_rel(rel: str) -> bool:
    """Dashboard logs are not project edits. They change on every computer."""
    name = str(rel or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.endswith(".log") or name.endswith(".pyc") or name.endswith(".update-tmp")


def _file_map(files: list[dict[str, Any]]) -> dict[str, str]:
    return {str(item.get("path")): str(item.get("sha256") or "") for item in files}


def _sync_map(files_map: dict[str, str]) -> dict[str, str]:
    return {key: value for key, value in files_map.items() if not _runtime_rel(key)}


def _conflict_reason(local_map: dict[str, str], remote_map: dict[str, str]) -> str:
    names = [key for key in sorted(set(local_map) | set(remote_map)) if local_map.get(key) != remote_map.get(key)]
    if not names:
        return "both computers changed this project"
    shown = ", ".join(names[:6])
    extra = f" +{len(names) - 6}" if len(names) > 6 else ""
    return "both computers changed this project: " + shown + extra


def push_project(record: dict[str, Any], base_url: str = STORE_URL) -> dict[str, Any]:
    folder = Path(str(record.get("root") or ""))
    project_id = str(record.get("id") or "")
    files = scan_tree(folder)
    current = fetch_manifest(base_url, project_id)
    remote_files = list(current.get("files") or []) if current.get("id") else []
    remote_map = _sync_map(_file_map(remote_files))
    local_map = _sync_map(_file_map(files))
    base_map = _sync_map({str(key): str(value) for key, value in dict(record.get("base") or {}).items()})
    if remote_map and remote_map != base_map and local_map != base_map and local_map != remote_map:
        return {"ok": False, "action": "conflict", "reason": _conflict_reason(local_map, remote_map)}
    origin = base_url.rstrip("/")
    for item in files:
        if remote_map.get(item["path"]) == item["sha256"]:
            continue
        body = (folder / item["path"]).read_bytes()
        status, raw = _request(
            origin + "/projects/" + project_id + "/file/" + item["path"],
            body,
            "PUT",
            {"X-Sha256": item["sha256"], "Content-Type": "application/octet-stream"},
            timeout=120,
        )
        if status >= 400:
            return {"ok": False, "action": "push", "reason": raw.decode("utf-8", "replace")[:180]}
    manifest = {
        "name": str(record.get("name") or project_id),
        "device_id": socket.gethostname(),
        "hostname": socket.gethostname(),
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": files,
    }
    saved = _json(origin + "/projects/" + project_id, manifest, "PUT")
    if not saved.get("ok"):
        return {"ok": False, "action": "push", "reason": str(saved.get("reason") or "the project was not saved")}
    record["base"] = local_map
    record["updated"] = manifest["updated"]
    return {"ok": True, "action": "pushed", "files": len(files)}


def _store_matches_published(local_map: dict[str, str], remote_map: dict[str, str]) -> bool:
    """True when the Pi copy of every differing file is the published dashboard file."""
    differ = [key for key in set(local_map) | set(remote_map) if local_map.get(key) != remote_map.get(key)]
    if not differ:
        return False
    try:
        from dashboard_update import DEFAULT_MANIFEST_URL, fetch_bytes

        remote = json.loads(fetch_bytes(DEFAULT_MANIFEST_URL, timeout=8).decode("utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    published = {
        str(item.get("path") or ""): str(item.get("sha256") or "")
        for item in remote.get("files") or []
        if isinstance(item, dict)
    }
    if not any(key in published for key in differ):
        return False
    return all(remote_map.get(key) == published[key] for key in differ if key in published)


def pull_project(record: dict[str, Any], base_url: str = STORE_URL, *, force: bool = False) -> dict[str, Any]:
    project_id = str(record.get("id") or "")
    manifest = fetch_manifest(base_url, project_id)
    if not manifest.get("id"):
        return {"ok": False, "action": "pull", "reason": str(manifest.get("reason") or "missing")}
    remote_files = list(manifest.get("files") or [])
    remote_map = _sync_map(_file_map(remote_files))
    folder = Path(str(record.get("root") or ""))
    folder.mkdir(parents=True, exist_ok=True)
    local_files = scan_tree(folder) if folder.exists() else []
    local_map = _sync_map(_file_map(local_files))
    base_map = _sync_map({str(key): str(value) for key, value in dict(record.get("base") or {}).items()})
    if not force and local_map != base_map and local_map != remote_map and remote_map != base_map:
        return {"ok": False, "action": "conflict", "reason": _conflict_reason(local_map, remote_map)}
    origin = base_url.rstrip("/")
    for item in remote_files:
        rel = str(item["path"])
        if local_map.get(rel) == item["sha256"]:
            continue
        status, body = _request(origin + "/projects/" + project_id + "/file/" + rel, timeout=120)
        if status >= 400:
            return {"ok": False, "action": "pull", "reason": "a file was missing"}
        if hashlib.sha256(body).hexdigest() != item["sha256"]:
            return {"ok": False, "action": "pull", "reason": "bad-hash"}
        dest = folder / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
    for rel in list(base_map):
        if rel not in remote_map:
            path = folder / rel
            if path.is_file():
                path.unlink()
    record["base"] = remote_map
    record["updated"] = str(manifest.get("updated") or "")
    record["name"] = str(manifest.get("name") or record.get("name") or project_id)
    return {"ok": True, "action": "pulled", "files": len(remote_files)}


def sync_project(record: dict[str, Any], base_url: str = STORE_URL, grok_home: Path | None = None) -> dict[str, Any]:
    """Push local changes or pull remote changes. Leave both sides alone on a conflict."""
    folder = Path(str(record.get("root") or ""))
    if not folder.exists():
        return _with_session(record, base_url, pull_project(record, base_url), grok_home)
    try:
        local_map = _sync_map(_file_map(scan_tree(folder)))
    except ValueError as exc:
        return {"ok": False, "action": "sync", "reason": str(exc)}
    manifest = fetch_manifest(base_url, str(record.get("id") or ""))
    if manifest.get("reason") == "the project store did not answer":
        return {"ok": False, "action": "offline", "reason": manifest["reason"]}
    remote_map = _sync_map(_file_map(list(manifest.get("files") or []))) if manifest.get("id") else {}
    base_map = _sync_map({str(key): str(value) for key, value in dict(record.get("base") or {}).items()})
    if not manifest.get("id"):
        return _with_session(record, base_url, push_project(record, base_url), grok_home)
    if local_map == remote_map:
        record["base"] = local_map
        record["updated"] = str(manifest.get("updated") or record.get("updated") or "")
        return _with_session(record, base_url, {"ok": True, "action": "current", "files": len(local_map)}, grok_home)
    if local_map != base_map and remote_map != base_map:
        if base_url.rstrip("/") == STORE_URL.rstrip("/") and _store_matches_published(local_map, remote_map):
            return _with_session(record, base_url, pull_project(record, base_url, force=True), grok_home)
        return _with_session(
            record,
            base_url,
            {"ok": False, "action": "conflict", "reason": _conflict_reason(local_map, remote_map)},
            grok_home,
        )
    if local_map != base_map:
        return _with_session(record, base_url, push_project(record, base_url), grok_home)
    return _with_session(record, base_url, pull_project(record, base_url), grok_home)


def _same_cwd(left: str, right: str) -> bool:
    return os.path.normcase(left.strip().replace("/", "\\")) == os.path.normcase(right.strip().replace("/", "\\"))


def _session_title(folder: Path, session_id: str) -> str:
    try:
        data = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return session_id
    if not isinstance(data, dict):
        return session_id
    title = str(data.get("generated_title") or data.get("title") or "").strip()
    return title or session_id


def _newest_mtime(folder: Path) -> float:
    updates = folder / "updates.jsonl"
    if updates.is_file():
        try:
            return updates.stat().st_mtime
        except OSError:
            return 0.0
    newest = 0.0
    for path in folder.rglob("*"):
        if not path.is_file():
            continue
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return newest


_LONG_TRANSCRIPT_BYTES = 10_000_000


def _transcript_bytes(folder: Path) -> int:
    path = folder / "updates.jsonl"
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _session_row(child: Path) -> dict[str, Any]:
    return {
        "id": child.name,
        "title": _session_title(child, child.name),
        "mtime": _newest_mtime(child),
        "bytes": _transcript_bytes(child),
        "folder": child,
    }


def _choose_project_session(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The newest project session. A short chat does not replace a long transcript."""
    if not rows:
        return None
    long_rows = [row for row in rows if int(row.get("bytes") or 0) >= _LONG_TRANSCRIPT_BYTES]
    pool = long_rows or rows
    best = pool[0]
    for row in pool[1:]:
        if float(row["mtime"]) >= float(best["mtime"]):
            best = row
    return best


def latest_session(project_root: Path, grok_home: Path | None = None) -> dict[str, Any] | None:
    """The newest session whose own folder is this project.

    A chat that merely names the project path is not that session. A short
    chat that was resumed inside the project folder is not that session either
    while a long transcript is already there. Treating either one as the
    project session replaces the transcript on the Pi.
    """
    home = Path(grok_home) if grok_home is not None else Path.home() / ".grok"
    sessions = home / "sessions"
    if not sessions.is_dir():
        return None
    wanted = Path(project_root).resolve()
    rows: list[dict[str, Any]] = []
    for group in sessions.iterdir():
        if not group.is_dir():
            continue
        marker = group / ".cwd"
        try:
            cwd = marker.read_text(encoding="utf-8").strip() if marker.is_file() else ""
        except OSError:
            cwd = ""
        if not cwd:
            from urllib.parse import unquote

            cwd = unquote(group.name)
        if not _same_cwd(cwd, str(wanted)):
            continue
        for child in group.iterdir():
            if not child.is_dir() or child.name.startswith("."):
                continue
            if not (child / "updates.jsonl").is_file() and not (child / "summary.json").is_file():
                continue
            rows.append(_session_row(child))
    return _choose_project_session(rows)


def _session_files(folder: Path) -> list[dict[str, Any]]:
    rows = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file():
            continue
        rel_path = path.relative_to(folder)
        if any(part in _SKIP_DIRS or part in _SKIP_NAMES for part in rel_path.parts):
            continue
        if path.suffix.lower() == ".lock" or path.name.lower().endswith(".lock"):
            continue
        rel = safe_rel(rel_path.as_posix())
        size = path.stat().st_size
        # The transcript can be larger than a normal project file. Keep it.
        if size > 512 * 1024 * 1024:
            continue
        rows.append({"path": rel, "sha256": _sha256(path), "bytes": size})
    return rows


def fetch_session(base_url: str, project_id: str) -> dict[str, Any]:
    found = _json(base_url.rstrip("/") + "/projects/" + project_id + "/session")
    if found.get("ok") and isinstance(found.get("session"), dict):
        return found["session"]
    return found


def _session_group(grok_home: Path, project_root: Path) -> Path:
    from urllib.parse import quote

    encoded = quote(str(project_root), safe="")
    if len(encoded.encode("utf-8")) > 200:
        encoded = "p-" + hashlib.sha256(str(project_root).encode("utf-8")).hexdigest()[:16]
    return grok_home / "sessions" / encoded


def install_session(project_root: Path, session_id: str, files: dict[str, bytes], grok_home: Path) -> Path:
    """Write the shared session under this computer's project path."""
    group = _session_group(grok_home, project_root)
    group.mkdir(parents=True, exist_ok=True)
    (group / ".cwd").write_text(str(project_root), encoding="utf-8")
    folder = group / session_id
    folder.mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        dest = folder / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
    _retarget_session(folder, project_root, grok_home)
    return folder


def _stored_cwd(data: dict[str, Any]) -> str:
    """The workspace path grok stores on a session. Real files keep it under info."""
    direct = data.get("cwd")
    if isinstance(direct, str) and direct.strip():
        return direct
    info = data.get("info")
    if isinstance(info, dict):
        found = info.get("cwd")
        if isinstance(found, str) and found.strip():
            return found
    return ""


def _replace_path(text: str, old: str, new: str) -> str:
    """Replace a path in plain text and in JSON, where backslashes are escaped."""
    if not old or _same_cwd(old, new):
        return text
    pairs = [(old, new)]
    if "\\" in old:
        pairs.append((old.replace("\\", "\\\\"), new.replace("\\", "\\\\")))
        pairs.append((old.replace("\\", "/"), new.replace("\\", "/")))
    pairs.sort(key=lambda item: len(item[0]), reverse=True)
    for src, dest in pairs:
        text = text.replace(src, dest)
    return text


def _retarget_session(folder: Path, project_root: Path, grok_home: Path) -> None:
    """Point the copied session at this computer's project folder and Grok home."""
    summary = folder / "summary.json"
    try:
        data = json.loads(summary.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return
    replacements: list[tuple[str, str]] = []
    old = _stored_cwd(data)
    new = str(project_root)
    if old and not _same_cwd(old, new):
        replacements.append((old, new))
    old_home = str(data.get("grok_home") or "")
    new_home = str(grok_home)
    if old_home and not _same_cwd(old_home, new_home):
        replacements.append((old_home, new_home))
    if not replacements:
        return
    replacements.sort(key=lambda item: len(item[0]), reverse=True)
    for path in folder.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".json", ".jsonl", ".txt", ".md"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        updated = text
        for src, dest in replacements:
            updated = _replace_path(updated, src, dest)
        if updated != text:
            path.write_text(updated, encoding="utf-8")


def _replaces_long_session(local_bytes: int, remote_bytes: int) -> bool:
    """A short chat must not take the place of a long project transcript."""
    return remote_bytes >= _LONG_TRANSCRIPT_BYTES and local_bytes < remote_bytes / 2


def _updates_bytes(files: list[dict[str, Any]]) -> int:
    for item in files:
        if item.get("path") == "updates.jsonl":
            try:
                return int(item.get("bytes") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def sync_session(record: dict[str, Any], base_url: str = STORE_URL, grok_home: Path | None = None) -> dict[str, Any]:
    """Keep one session on the Pi: the newest session for this project."""
    home = Path(grok_home) if grok_home is not None else Path.home() / ".grok"
    project_root = Path(str(record.get("root") or ""))
    project_id = str(record.get("id") or "")
    local = latest_session(project_root, home) if project_root.exists() else None
    remote = fetch_session(base_url, project_id)
    if remote.get("reason") == "the project store did not answer":
        return {"ok": False, "action": "offline", "reason": remote["reason"]}
    if local is not None and local.get("id") != remote.get("id"):
        local_updates = Path(local["folder"]) / "updates.jsonl"
        local_bytes = local_updates.stat().st_size if local_updates.is_file() else 0
        remote_bytes = _updates_bytes(list(remote.get("files") or []))
        if _replaces_long_session(local_bytes, remote_bytes):
            local = None
        elif _replaces_long_session(remote_bytes, local_bytes):
            remote = {}
    remote_mtime = float(remote.get("mtime") or 0) if remote.get("id") else 0.0
    local_mtime = float(local["mtime"]) if local else 0.0
    origin = base_url.rstrip("/")
    if local is not None and str(local.get("id") or "") == str(remote.get("id") or ""):
        folder = Path(local["folder"])
        files = _session_files(folder)
        remote_map = {
            str(item.get("path") or ""): str(item.get("sha256") or "")
            for item in list(remote.get("files") or [])
            if isinstance(item, dict)
        }
        if files and len(remote_map) == len(files) and all(
            remote_map.get(item["path"]) == item["sha256"] for item in files
        ):
            record["session"] = {"id": local["id"], "title": local["title"], "mtime": local_mtime}
            return {"ok": True, "action": "session-current", "session": record["session"]}
    if local is not None and local_mtime >= remote_mtime:
        folder = Path(local["folder"])
        files = _session_files(folder)
        for item in files:
            body = (folder / item["path"]).read_bytes()
            status, raw = _request(
                origin + "/projects/" + project_id + "/session/file/" + item["path"],
                body,
                "PUT",
                {"X-Sha256": item["sha256"]},
                timeout=300,
            )
            if status >= 400:
                return {"ok": False, "action": "session-push", "reason": raw.decode("utf-8", "replace")[:180]}
        saved = _json(
            origin + "/projects/" + project_id + "/session",
            {"id": local["id"], "title": local["title"], "mtime": local_mtime, "files": files},
            "PUT",
        )
        if not saved.get("ok"):
            return {"ok": False, "action": "session-push", "reason": str(saved.get("reason") or "the session was not saved")}
        record["session"] = {"id": local["id"], "title": local["title"], "mtime": local_mtime}
        return {"ok": True, "action": "session-pushed", "session": record["session"]}
    if remote.get("id") and remote_mtime > local_mtime:
        blobs: dict[str, bytes] = {}
        for item in list(remote.get("files") or []):
            rel = str(item.get("path") or "")
            status, body = _request(origin + "/projects/" + project_id + "/session/file/" + rel, timeout=300)
            if status >= 400 or hashlib.sha256(body).hexdigest() != item.get("sha256"):
                return {"ok": False, "action": "session-pull", "reason": "a session file was missing"}
            blobs[rel] = body
        install_session(project_root, str(remote["id"]), blobs, home)
        record["session"] = {"id": remote["id"], "title": remote.get("title") or remote["id"], "mtime": remote_mtime}
        return {"ok": True, "action": "session-pulled", "session": record["session"]}
    if remote.get("id"):
        record["session"] = {"id": remote["id"], "title": remote.get("title") or remote["id"], "mtime": remote_mtime}
    return {"ok": True, "action": "session-current", "session": record.get("session")}


def _with_session(
    record: dict[str, Any],
    base_url: str,
    result: dict[str, Any],
    grok_home: Path | None = None,
) -> dict[str, Any]:
    if result.get("action") == "offline":
        return result
    try:
        session = sync_session(record, base_url, grok_home)
    except (OSError, ValueError) as exc:
        result["session"] = str(exc)
        return result
    result["session"] = session.get("action")
    return result


def attach_local_sessions(rows: list[dict[str, Any]], grok_home: Path | None = None) -> list[dict[str, Any]]:
    """Fill a project that has no shared session with the newest local session."""
    for row in rows:
        session = row.get("session") if isinstance(row.get("session"), dict) else {}
        if session.get("id"):
            continue
        found = latest_session(Path(str(row.get("root") or "")), grok_home)
        if found is None:
            row["session"] = {}
            continue
        row["session"] = {"id": found["id"], "title": found["title"], "mtime": found["mtime"]}
    return rows


def active_session_host(
    session_id: str,
    local_rows: list[dict[str, Any]],
    peers: list[tuple[str, str]],
    ask,
) -> str:
    """The computer where this session is running. Empty when it is idle."""
    target = str(session_id or "")
    for row in local_rows:
        if str(row.get("session_id") or "") == target:
            return "this computer"
    for ip, hostname in peers:
        try:
            result = ask(ip)
        except Exception:
            continue
        if not isinstance(result, dict):
            continue
        for row in result.get("sessions") or []:
            if isinstance(row, dict) and str(row.get("session_id") or "") == target:
                return str(hostname or ip)
    return ""


def resume_choice(active_host: str, shutdown: bool) -> str:
    """Idle sessions resume. A running session resumes only after shutdown is chosen."""
    if not active_host:
        return "resume"
    if shutdown:
        return "shutdown-and-resume"
    return "cancel"


def session_installed(project_root: Path, session_id: str, grok_home: Path | None = None) -> bool:
    """True when the session folder has a history grok can open.

    Some sessions have summary.json and chat_history.jsonl and no updates.jsonl.
    """
    home = Path(grok_home) if grok_home is not None else Path.home() / ".grok"
    folder = _session_group(home, project_root) / session_id
    return any((folder / name).is_file() for name in ("updates.jsonl", "summary.json", "chat_history.jsonl"))


def resume_command(session_id: str, project_root: Path) -> list[str]:
    """The existing resume command for this session and the local project folder."""
    grok = Path.home() / ".grok" / "bin" / "grok.exe"
    return [str(grok), "--resume", session_id, "--cwd", str(project_root)]
