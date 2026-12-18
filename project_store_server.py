"""Family project store.

This runs on the Pi, the computer that stays up. Dashboards push and pull
project files here, so sharing continues while both computers are online and
still works after one of them goes offline.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

PORT = 8875
MAX_FILE = 100 * 1024 * 1024
MAX_PROJECT = 2 * 1024 * 1024 * 1024
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,48}$")
_SKIP_NAMES = {
    "auth.json",
    "windows-login.json",
    "remote-access.json",
    "update-source.json",
    "update-applied.json",
    "projects.json",
}
_SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    ".venv",
    "venv",
    "file-share",
    "unsloth_compiled_cache",
    "exports",
}
_LOCK = threading.Lock()


def store_root() -> Path:
    raw = os.environ.get("FAMILY_PROJECT_ROOT") or "/opt/family-project-store/projects"
    path = Path(raw)
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_rel(value: str) -> str:
    raw = str(value or "").replace("\\", "/").strip()
    if raw.startswith("/"):
        raise ValueError("bad-path")
    parts = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == ".." or part in _SKIP_DIRS or part in _SKIP_NAMES:
            raise ValueError("bad-path")
        parts.append(part)
    if not parts:
        raise ValueError("bad-path")
    return "/".join(parts)


def _project_dir(root: Path, project_id: str) -> Path:
    if not _ID.fullmatch(project_id):
        raise ValueError("bad-id")
    path = (root / project_id).resolve()
    if path.parent != root.resolve():
        raise ValueError("bad-id")
    return path


def _tree_file(root: Path, project_id: str, rel: str) -> Path:
    folder = _project_dir(root, project_id) / "tree"
    path = (folder / safe_rel(rel)).resolve()
    if folder.resolve() not in path.parents:
        raise ValueError("bad-path")
    return path


def _read_manifest(folder: Path) -> dict | None:
    path = folder / "manifest.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


class Handler(BaseHTTPRequestHandler):
    root = Path("/opt/family-project-store/projects")

    def log_message(self, fmt: str, *args) -> None:
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _parts(self) -> list[str]:
        path = unquote(self.path.split("?", 1)[0]).strip("/")
        return [part for part in path.split("/") if part]

    def do_GET(self) -> None:
        parts = self._parts()
        if parts == ["healthz"]:
            self._send_json({"ok": True})
            return
        if parts == ["projects"]:
            rows = []
            root = self.root
            if root.is_dir():
                for folder in sorted(root.iterdir()):
                    manifest = _read_manifest(folder)
                    if manifest:
                        rows.append(_public(manifest))
            self._send_json({"ok": True, "projects": rows})
            return
        if len(parts) == 2 and parts[0] == "projects":
            manifest = _read_manifest(_project_dir(self.root, parts[1]))
            if manifest is None:
                self._send_json({"ok": False, "reason": "missing"}, 404)
                return
            self._send_json({"ok": True, "project": manifest})
            return
        if len(parts) == 3 and parts[0] == "projects" and parts[2] == "session":
            meta = _read_json(_project_dir(self.root, parts[1]) / "session" / "meta.json")
            if meta is None:
                self._send_json({"ok": False, "reason": "missing"}, 404)
                return
            self._send_json({"ok": True, "session": meta})
            return
        if len(parts) >= 5 and parts[0] == "projects" and parts[2] == "session" and parts[3] == "file":
            rel = "/".join(parts[4:])
            try:
                path = _session_file(self.root, parts[1], rel)
            except ValueError:
                self._send_json({"ok": False, "reason": "bad-path"}, 400)
                return
            if not path.is_file():
                self._send_json({"ok": False, "reason": "missing"}, 404)
                return
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if len(parts) >= 4 and parts[0] == "projects" and parts[2] == "file":
            rel = "/".join(parts[3:])
            try:
                path = _tree_file(self.root, parts[1], rel)
            except ValueError:
                self._send_json({"ok": False, "reason": "bad-path"}, 400)
                return
            if not path.is_file():
                self._send_json({"ok": False, "reason": "missing"}, 404)
                return
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._send_json({"ok": False, "reason": "missing"}, 404)

    def do_PUT(self) -> None:
        parts = self._parts()
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json({"ok": False, "reason": "bad-size"}, 400)
            return
        if length < 0 or length > MAX_FILE:
            self._send_json({"ok": False, "reason": "that file is over 100 MB"}, 413)
            return
        body = self.rfile.read(length) if length else b""
        if len(parts) == 2 and parts[0] == "projects":
            self._put_manifest(parts[1], body)
            return
        if len(parts) == 3 and parts[0] == "projects" and parts[2] == "session":
            self._put_session(parts[1], body)
            return
        if len(parts) >= 5 and parts[0] == "projects" and parts[2] == "session" and parts[3] == "file":
            self._put_file(parts[1], "/".join(parts[4:]), body, session=True)
            return
        if len(parts) >= 4 and parts[0] == "projects" and parts[2] == "file":
            self._put_file(parts[1], "/".join(parts[3:]), body)
            return
        self._send_json({"ok": False, "reason": "missing"}, 404)

    def do_DELETE(self) -> None:
        parts = self._parts()
        if len(parts) != 2 or parts[0] != "projects":
            self._send_json({"ok": False, "reason": "missing"}, 404)
            return
        try:
            folder = _project_dir(self.root, parts[1])
        except ValueError:
            self._send_json({"ok": False, "reason": "bad-id"}, 400)
            return
        if folder.exists():
            import shutil

            shutil.rmtree(folder)
        self._send_json({"ok": True})

    def _put_file(self, project_id: str, rel: str, body: bytes, session: bool = False) -> None:
        try:
            path = _session_file(self.root, project_id, rel) if session else _tree_file(self.root, project_id, rel)
        except ValueError:
            self._send_json({"ok": False, "reason": "bad-path"}, 400)
            return
        expect = str(self.headers.get("X-Sha256") or "")
        digest = hashlib.sha256(body).hexdigest()
        if expect and expect != digest:
            self._send_json({"ok": False, "reason": "bad-hash"}, 400)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        self._send_json({"ok": True, "sha256": digest, "bytes": len(body)})

    def _put_manifest(self, project_id: str, body: bytes) -> None:
        try:
            folder = _project_dir(self.root, project_id)
            incoming = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeError, json.JSONDecodeError):
            self._send_json({"ok": False, "reason": "bad-manifest"}, 400)
            return
        if not isinstance(incoming, dict):
            self._send_json({"ok": False, "reason": "bad-manifest"}, 400)
            return
        files = incoming.get("files")
        if not isinstance(files, list):
            self._send_json({"ok": False, "reason": "bad-manifest"}, 400)
            return
        total = 0
        clean = []
        tree = folder / "tree"
        try:
            for item in files:
                if not isinstance(item, dict):
                    raise ValueError("bad-manifest")
                rel = safe_rel(str(item.get("path") or ""))
                digest = str(item.get("sha256") or "")
                size = int(item.get("bytes") or 0)
                if len(digest) != 64 or size < 0:
                    raise ValueError("bad-manifest")
                total += size
                if total > MAX_PROJECT:
                    self._send_json({"ok": False, "reason": "that project is over 2 GB"}, 413)
                    return
                path = _tree_file(self.root, project_id, rel)
                if not path.is_file() or path.stat().st_size != size or _sha256(path) != digest:
                    raise ValueError("missing-file")
                clean.append({"path": rel, "sha256": digest, "bytes": size})
        except ValueError as exc:
            self._send_json({"ok": False, "reason": str(exc)}, 400)
            return
        existing = _read_manifest(folder) or {}
        manifest = {
            "id": project_id,
            "name": str(incoming.get("name") or project_id),
            "device_id": str(incoming.get("device_id") or ""),
            "hostname": str(incoming.get("hostname") or ""),
            "updated": str(incoming.get("updated") or ""),
            "files": clean,
        }
        if isinstance(existing.get("session"), dict):
            manifest["session"] = existing["session"]
        folder.mkdir(parents=True, exist_ok=True)
        kept = {row["path"] for row in clean}
        if tree.is_dir():
            for path in tree.rglob("*"):
                if not path.is_file():
                    continue
                rel = path.relative_to(tree).as_posix()
                if rel not in kept:
                    path.unlink()
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        self._send_json({"ok": True, "project": manifest})

    def _put_session(self, project_id: str, body: bytes) -> None:
        try:
            folder = _project_dir(self.root, project_id)
            incoming = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeError, json.JSONDecodeError):
            self._send_json({"ok": False, "reason": "bad-session"}, 400)
            return
        if not isinstance(incoming, dict):
            self._send_json({"ok": False, "reason": "bad-session"}, 400)
            return
        session_id = str(incoming.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", session_id):
            self._send_json({"ok": False, "reason": "bad-session"}, 400)
            return
        files = incoming.get("files")
        if not isinstance(files, list):
            self._send_json({"ok": False, "reason": "bad-session"}, 400)
            return
        clean = []
        try:
            for item in files:
                if not isinstance(item, dict):
                    raise ValueError("bad-session")
                rel = safe_rel(str(item.get("path") or ""))
                digest = str(item.get("sha256") or "")
                size = int(item.get("bytes") or 0)
                path = _session_file(self.root, project_id, rel)
                if len(digest) != 64 or not path.is_file() or path.stat().st_size != size or _sha256(path) != digest:
                    raise ValueError("missing-file")
                clean.append({"path": rel, "sha256": digest, "bytes": size})
        except ValueError as exc:
            self._send_json({"ok": False, "reason": str(exc)}, 400)
            return
        meta = {
            "id": session_id,
            "title": str(incoming.get("title") or session_id),
            "mtime": float(incoming.get("mtime") or 0),
            "files": clean,
        }
        tree = folder / "session" / "files"
        kept = {row["path"] for row in clean}
        if tree.is_dir():
            for path in list(tree.rglob("*")):
                if path.is_file() and path.relative_to(tree).as_posix() not in kept:
                    path.unlink()
        (folder / "session").mkdir(parents=True, exist_ok=True)
        (folder / "session" / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        manifest = _read_manifest(folder) or {"id": project_id, "name": project_id, "files": []}
        manifest["session"] = {"id": session_id, "title": meta["title"], "mtime": meta["mtime"]}
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        self._send_json({"ok": True, "session": meta})


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _session_file(root: Path, project_id: str, rel: str) -> Path:
    folder = _project_dir(root, project_id) / "session" / "files"
    path = (folder / safe_rel(rel)).resolve()
    if folder.resolve() not in path.parents:
        raise ValueError("bad-path")
    return path


def _public(manifest: dict) -> dict:
    files = list(manifest.get("files") or [])
    session = manifest.get("session") if isinstance(manifest.get("session"), dict) else {}
    return {
        "id": manifest.get("id"),
        "name": manifest.get("name"),
        "device_id": manifest.get("device_id"),
        "hostname": manifest.get("hostname"),
        "updated": manifest.get("updated"),
        "files": len(files),
        "bytes": sum(int(item.get("bytes") or 0) for item in files),
        "session_id": session.get("id") or "",
        "session_title": session.get("title") or "",
        "session_mtime": session.get("mtime") or 0,
    }


def serve(root: Path, port: int = 0) -> tuple[ThreadingHTTPServer, int]:
    Handler.root = Path(root)
    Handler.root.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=httpd.serve_forever, name="project-store", daemon=True).start()
    bound = int(httpd.server_address[1])
    return httpd, bound


def main() -> None:
    Handler.root = store_root()
    port = int(os.environ.get("FAMILY_PROJECT_PORT") or PORT)
    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
