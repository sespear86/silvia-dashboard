"""Ask another family device to open, show, and take a line for its own session.

The listener binds to this PC's Tailscale address only. A peer is accepted
only when its address is in the family roster. The peer names an action.
It does not send a program, a path, or a process id. A new session and a
history resume use the pinned launcher. A submitted line is typed into
that device's own console. A watch streams the picture of that console.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

PORT = 54731
_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_ALLOWED_KEYS = {"action", "session_id", "text", "device_id"}
_TEXT_LIMIT = 8000
# Names the remote copy may press. A peer cannot send its own key code.
REMOTE_KEYS: dict[str, tuple[int, str, int]] = {
    "enter": (0x0D, "\r", 0),
    "ctrl-i": (0x49, "\t", 0x0008),
    "ctrl-c": (0x43, "\x03", 0x0008),
    "escape": (0x1B, "\x1b", 0),
    "shift-tab": (0x09, "\t", 0x0010),
    "ctrl-p": (0x50, "\x10", 0x0008),
    "ctrl-o": (0x4F, "\x0f", 0x0008),
    "ctrl-r": (0x52, "\x12", 0x0008),
    "ctrl-b": (0x42, "\x02", 0x0008),
    "ctrl-t": (0x54, "\x14", 0x0008),
    "ctrl-g": (0x47, "\x07", 0x0008),
    "ctrl-l": (0x4C, "\x0c", 0x0008),
    "ctrl-n": (0x4E, "\x0e", 0x0008),
    "ctrl-q": (0x51, "\x11", 0x0008),
    "ctrl-x": (0x58, "\x18", 0x0008),
    "ctrl-period": (0xBE, ".", 0x0008),
    "f2": (0x71, "\0", 0),
    "ctrl-semicolon": (0xBA, ";", 0x0008),
    "ctrl-apostrophe": (0xDE, "'", 0x0008),
    "ctrl-backslash": (0xDC, "\\", 0x0008),
}
_CACHE_SECONDS = 4.0
_GOOD_ANSWER_SECONDS = 45.0
_LIST_TIMEOUT = 8.0
_LAUNCH_TIMEOUT = 20.0
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_cache_lock = threading.Lock()
_inflight: set[str] = set()
_mutex_handle: int = 0


def _log(text: str) -> None:
    path = Path.home() / ".grok" / "silvia-dashboard" / "remote-sessions.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {text[:500]}\n")
    except OSError:
        return


def _send(conn: socket.socket, payload: dict[str, Any]) -> None:
    conn.sendall((json.dumps(payload, ensure_ascii=True) + "\n").encode("utf-8"))


# Bytes that arrived in the same packet as a header. A Windows socket has no
# place to hang that leftover, so it stays here until the file body is read.
_PENDING: dict[int, bytes] = {}


def _read_line(conn: socket.socket, limit: int) -> bytes:
    """One line. Bytes after that line stay buffered for the file body."""
    data = _PENDING.pop(id(conn), b"")
    while b"\n" not in data and len(data) < limit:
        chunk = conn.recv(min(65536, limit - len(data)))
        if not chunk:
            break
        data += chunk
    line, sep, rest = data.partition(b"\n")
    if sep and rest:
        _PENDING[id(conn)] = rest
    return line


def _iter_exact(conn: socket.socket, count: int) -> Any:
    """Yield count bytes. Bytes already read with the header line come first."""
    if count < 0:
        raise OSError("the file was cut off")
    pending = _PENDING.pop(id(conn), b"")
    if len(pending) > count:
        if count:
            yield pending[:count]
        _PENDING[id(conn)] = pending[count:]
        return
    if pending:
        yield pending
        count -= len(pending)
    while count:
        data = conn.recv(min(1024 * 1024, count))
        if not data:
            raise OSError("the file was cut off")
        yield data
        count -= len(data)


def _take_exact(conn: socket.socket, count: int) -> bytes:
    """Read count bytes, including any bytes already read with the header line."""
    return b"".join(_iter_exact(conn, count))


def _public_row(row: dict[str, Any], *, history: bool) -> dict[str, Any] | None:
    session_id = str(row.get("session_id") or "")
    if not _SESSION_ID.fullmatch(session_id):
        return None
    item: dict[str, Any] = {
        "session_id": session_id,
        "title": str(row.get("title") or "")[:200],
        "cwd": str(row.get("cwd") or "")[:500],
    }
    if not history:
        try:
            item["pid"] = int(row.get("pid") or 0)
        except (TypeError, ValueError):
            item["pid"] = 0
    return item


def _rows(raw: Any, *, history: bool) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    kept: list[dict[str, Any]] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        item = _public_row(row, history=history)
        if item is not None:
            kept.append(item)
    return kept


class LiveOps:
    """The actions this PC can perform for a family peer."""

    def list_sessions(self) -> list[dict[str, Any]]:
        from sessions_live import live_sessions

        return _rows(live_sessions(), history=False)

    def list_history(self) -> list[dict[str, Any]]:
        from sessions_live import session_history

        active = {str(row.get("session_id") or "") for row in self.list_sessions()}
        # Newest first. A full history can be hundreds of kilobytes on one line.
        return _rows(session_history(active_ids=active), history=True)[:100]

    def update_dashboard(self) -> dict[str, Any]:
        from dashboard_update import apply_available, schedule_restart

        root = Path(__file__).resolve().parent
        result = apply_available(root)
        if result.get("ok") and result.get("available"):
            schedule_restart(root)
        return result

    def launch(self, session_id: str | None, background: bool | None = None) -> str:
        from sessions_live import launch_new_session, live_sessions, session_background, set_session_background

        # text "background" or "visible" from the peer wins. Otherwise this
        # PC's stored toggle for that session, or for a new session, is used.
        chosen = session_background(session_id or "new") if background is None else bool(background)
        if background is not None:
            set_session_background(session_id or "new", chosen)
        before = {str(row.get("session_id") or "") for row in live_sessions()}
        launch_new_session(resume_session=session_id or None, background=chosen)
        found = ""
        for _ in range(25):
            time.sleep(0.4)
            for row in live_sessions():
                sid = str(row.get("session_id") or "")
                if sid and sid not in before:
                    set_session_background(sid, chosen)
                    found = sid
                    break
            if found:
                break
        return found

    def submit(self, session_id: str, text: str) -> list[str]:
        from sessions_live import live_sessions, write_console_input

        pid = 0
        for row in live_sessions():
            if str(row.get("session_id") or "") == session_id:
                pid = int(row.get("pid") or 0)
                break
        if pid <= 0:
            raise OSError("that session is not open")
        sent: list[str] = []
        for line in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            body = line.strip()
            if body == "":
                continue
            write_console_input(pid, body)
            sent.append(body)
        return sent

    def press_key(self, session_id: str, name: str) -> None:
        from sessions_live import live_sessions, write_console_chord

        chord = REMOTE_KEYS.get(str(name or ""))
        if chord is None:
            raise OSError("rejected")
        pid = 0
        for row in live_sessions():
            if str(row.get("session_id") or "") == session_id:
                pid = int(row.get("pid") or 0)
                break
        if pid <= 0:
            raise OSError("that session is not open")
        virtual_key, character, control = chord
        write_console_chord(pid, virtual_key, character, control)

    def type_plain(self, session_id: str, text: str) -> None:
        from sessions_live import live_sessions, write_console_plain

        pid = 0
        for row in live_sessions():
            if str(row.get("session_id") or "") == session_id:
                pid = int(row.get("pid") or 0)
                break
        if pid <= 0:
            raise OSError("that session is not open")
        write_console_plain(pid, text)

    def session_open(self, session_id: str) -> bool:
        from sessions_live import live_sessions

        for row in live_sessions():
            if str(row.get("session_id") or "") == session_id and int(row.get("pid") or 0) > 0:
                return True
        return False

    def stream(self, session_id: str, conn: socket.socket, compress: bool = False) -> None:
        from sessions_live import live_sessions

        pid = 0
        for row in live_sessions():
            if str(row.get("session_id") or "") == session_id:
                pid = int(row.get("pid") or 0)
                break
        if pid <= 0:
            raise OSError("that session is not open")
        if not compress:
            raise OSError("raw picture refused")
        python = sys.executable
        for candidate in (
            Path(python).with_name("python.exe"),
            Path(r"C:\Python314\python.exe"),
            Path(shutil.which("python") or ""),
        ):
            if candidate.is_file() and candidate.name.lower() == "python.exe":
                python = str(candidate)
                break
        interval, use_png = remote_mirror_settings("png2")
        try:
            note = Path(__file__).resolve().parent / "file-share" / "mirror-trace.txt"
            note.write_text(f"listener={sys.executable}\nspawn={python}\npid={pid}\n", encoding="utf-8")
        except Exception:
            pass
        proc = subprocess.Popen(
            [
                python,
                "-c",
                "import sys, traceback\n"
                "from pathlib import Path\n"
                "try:\n"
                "    from sessions_live import serve_console_mirror\n"
                "    serve_console_mirror(int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]), bool(int(sys.argv[4])))\n"
                "except Exception:\n"
                "    Path('file-share').mkdir(exist_ok=True)\n"
                "    Path('file-share/mirror-trace.txt').write_text(traceback.format_exc(), encoding='utf-8')\n"
                "    raise\n",
                str(pid),
                str(interval),
                "0",
                "1" if use_png else "0",
            ],
            cwd=str(Path(__file__).resolve().parent),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        try:
            output = proc.stdout
            if output is None:
                return
            # A picture stays open for the whole session. The short request
            # timeout would cut it off while a frame is still going out.
            conn.settimeout(None)
            while True:
                chunk = output.read(65536)
                if not chunk:
                    break
                conn.sendall(chunk)
        finally:
            try:
                proc.kill()
            except OSError:
                pass


def handle_client(conn: socket.socket, peer: str, peers: set[str], ops: Any) -> None:
    """Answer one connection. Unknown keys and unknown actions do no work."""
    try:
        conn.settimeout(8)
        if peer not in peers:
            _send(conn, {"ok": False, "reason": "not-family"})
            _log(f"{peer} rejected")
            return
        try:
            raw = _read_line(conn, 65536)
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (OSError, UnicodeError, json.JSONDecodeError):
            _send(conn, {"ok": False, "reason": "rejected"})
            return
        # A port check connects and closes without a request. That is not a bad call.
        if not raw:
            return
        if not isinstance(payload, dict) or set(payload) - _ALLOWED_KEYS:
            extra = sorted(set(payload) - _ALLOWED_KEYS) if isinstance(payload, dict) else ["not-object"]
            _send(conn, {"ok": False, "reason": "rejected"})
            _log(f"{peer} rejected keys {extra}")
            return
        action = payload.get("action")
        from remote_access import remote_blocked

        caller = str(payload.get("device_id") or "").strip().lower()
        if action != "update" and remote_blocked(caller):
            _send(conn, {"ok": False, "reason": "blocked"})
            _log(f"{peer} blocked {caller}")
            return
        if action == "arm-session-move":
            try:
                parts = str(payload.get("text") or "").split("|")
                if len(parts) != 4:
                    _send(conn, {"ok": False, "reason": "bad-arm"})
                    return
                armed = _arm_session_move(parts[0], parts[1], parts[2], parts[3])
                _send(conn, armed)
                _log(f"{peer} arm-session-move {armed.get('pid')}")
            except Exception as exc:
                _send(conn, {"ok": False, "reason": type(exc).__name__})
                _log(f"{peer} arm-session-move failed {type(exc).__name__}")
            return
        if action == "stop-session":
            from sessions_live import stop_live_session

            session_id = str(payload.get("session_id") or "")
            stopped = stop_live_session(session_id)
            if not stopped:
                _log(f"{peer} stop-session miss {session_id}")
            pushed: dict[str, Any] = {"ok": False, "reason": "not-running"}
            if stopped:
                time.sleep(1)
                pushed = _push_stopped_session(session_id)
            _send(conn, {"ok": bool(stopped and pushed.get("ok")), "session_id": session_id, "pushed": pushed.get("action") or pushed.get("reason")})
            _log(f"{peer} stop-session {session_id} stopped={stopped} pushed={pushed.get('action') or pushed.get('reason')}")
            return
        if action == "set-nickname":
            from device_nickname import own_nickname, save_own

            saved = save_own(str(payload.get("text") or ""))
            _send(conn, {"ok": True, "nickname": saved or own_nickname()})
            _log(f"{peer} set-nickname")
            return
        if action == "list":
            try:
                sessions = _rows(ops.list_sessions(), history=False)
                history = _rows(ops.list_history(), history=True)
            except Exception as exc:
                _log(f"{peer} list failed {type(exc).__name__}")
                _send(conn, {"ok": False, "reason": "the session list did not answer"})
                return
            from device_nickname import own_nickname

            _send(conn, {"ok": True, "sessions": sessions, "history": history, "nickname": own_nickname()})
            return
        if action == "update":
            try:
                result = ops.update_dashboard()
            except Exception as exc:
                _log(f"{peer} update failed {type(exc).__name__}")
                _send(conn, {"ok": False, "reason": "the update did not apply"})
                return
            if not isinstance(result, dict):
                result = {"ok": True}
            result["action"] = "update"
            _send(conn, result)
            _log(f"{peer} update")
            return
        if action in {"new-session", "resume"}:
            session_id = None
            if action == "resume":
                session_id = str(payload.get("session_id") or "")
                if not _SESSION_ID.fullmatch(session_id):
                    _send(conn, {"ok": False, "reason": "bad-session-id"})
                    return
            choice = payload.get("text")
            background = True if choice == "background" else False if choice == "visible" else None
            try:
                started = ops.launch(session_id, background=background)
            except Exception as exc:
                _log(f"{peer} {action} failed {type(exc).__name__}")
                _send(conn, {"ok": False, "reason": "the session did not start"})
                return
            if started == "":
                _send(conn, {"ok": False, "action": action, "reason": "the session id was not ready"})
                _log(f"{peer} {action} no-id")
                return
            body = {"ok": True, "action": action}
            if isinstance(started, str) and started:
                body["session_id"] = started
            _send(conn, body)
            _log(f"{peer} {action}")
            return
        if action in {"resume", "submit", "watch", "key", "plain"}:
            session_id = str(payload.get("session_id") or "")
            if not _SESSION_ID.fullmatch(session_id):
                _send(conn, {"ok": False, "reason": "bad-session-id"})
                return
            if action == "resume":
                try:
                    ops.launch(session_id)
                except Exception as exc:
                    _log(f"{peer} resume failed {type(exc).__name__}")
                    _send(conn, {"ok": False, "reason": "the session did not start"})
                    return
                _send(conn, {"ok": True, "action": "resume", "session_id": session_id})
                _log(f"{peer} resume")
                return
            if action == "submit":
                text = payload.get("text")
                if not isinstance(text, str) or len(text) > _TEXT_LIMIT:
                    _send(conn, {"ok": False, "reason": "rejected"})
                    return
                try:
                    sent = list(ops.submit(session_id, text) or [])
                except Exception as exc:
                    _log(f"{peer} submit failed {type(exc).__name__}")
                    _send(conn, {"ok": False, "reason": "the line was not delivered"})
                    return
                _send(conn, {"ok": True, "action": "submit", "sent": [str(item) for item in sent]})
                _log(f"{peer} submit")
                return
            if action == "key":
                name = payload.get("text")
                if not isinstance(name, str) or name not in REMOTE_KEYS:
                    _send(conn, {"ok": False, "reason": "rejected"})
                    return
                try:
                    ops.press_key(session_id, name)
                except Exception as exc:
                    _log(f"{peer} key failed {type(exc).__name__}")
                    _send(conn, {"ok": False, "reason": "the key was not delivered"})
                    return
                _send(conn, {"ok": True, "action": "key"})
                _log(f"{peer} key {name}")
                return
            if action == "plain":
                text = payload.get("text")
                if not isinstance(text, str) or text == "" or len(text) > _TEXT_LIMIT:
                    _send(conn, {"ok": False, "reason": "rejected"})
                    return
                try:
                    ops.type_plain(session_id, text)
                except Exception as exc:
                    _log(f"{peer} plain failed {type(exc).__name__}")
                    _send(conn, {"ok": False, "reason": "the line was not delivered"})
                    return
                _send(conn, {"ok": True, "action": "plain"})
                _log(f"{peer} plain")
                return
            if payload.get("text") != "png2":
                _send(conn, {"ok": False, "reason": "update-required"})
                _log(f"{peer} watch raw refused")
                return
            checker = getattr(ops, "session_open", None)
            if callable(checker) and not checker(session_id):
                _send(conn, {"ok": False, "reason": "that session is not open"})
                _log(f"{peer} watch closed {session_id}")
                return
            try:
                _send(conn, {"ok": True, "action": "watch", "session_id": session_id})
                ops.stream(session_id, conn, True)
            except Exception as exc:
                _log(f"{peer} watch failed {type(exc).__name__}")
            return
        if action == "windows-login":
            from windows_login import public_login

            result = public_login()
            _send(conn, result)
            _log(f"{peer} windows-login {result.get('windows_login') or result.get('reason')}")
            return
        if action == "files":
            from file_share import list_shared

            _send(conn, {"ok": True, "files": list_shared()})
            _log(f"{peer} files")
            return
        if action == "get-file":
            from file_share import _CHUNK, safe_name, shared_file

            try:
                path, size = shared_file(safe_name(payload.get("text")))
            except (OSError, ValueError) as exc:
                _send(conn, {"ok": False, "reason": str(exc)})
                return
            _send(conn, {"ok": True, "name": path.name, "bytes": size})
            with path.open("rb") as handle:
                while True:
                    blob = handle.read(_CHUNK)
                    if not blob:
                        break
                    conn.sendall(blob)
            _log(f"{peer} get-file")
            return
        if action == "put-file":
            from file_share import MAX_BYTES, safe_name, save_stream

            try:
                raw_name, raw_count = str(payload.get("text") or "").rsplit("|", 1)
                name = safe_name(raw_name)
                count = int(raw_count)
            except (ValueError, TypeError):
                _send(conn, {"ok": False, "reason": "bad-file"})
                return
            if count < 0 or count > MAX_BYTES:
                _send(conn, {"ok": False, "reason": "that file is over 10 GB"})
                return
            try:
                saved = save_stream(name, _iter_exact(conn, count))
            except (OSError, ValueError) as exc:
                _send(conn, {"ok": False, "reason": str(exc)})
                return
            _send(conn, saved)
            _log(f"{peer} put-file")
            return
        if action == "resume-status":
            try:
                from sessions_live import default_registry

                path = default_registry()
                ids: list[str] = []
                if path.is_file():
                    data = json.loads(path.read_text(encoding="utf-8"))
                    rows = data if isinstance(data, list) else list((data or {}).get("sessions") or [])
                    for row in rows:
                        if isinstance(row, dict) and row.get("session_id"):
                            ids.append(str(row.get("session_id")))
                grok = _grok_pids()
                if payload.get("text") == "close-older":
                    by_resume: dict[str, list[int]] = {}
                    for item in grok:
                        by_resume.setdefault(str(item.get("resume") or ""), []).append(int(item["pid"]))
                    closed = []
                    for resume, pids in by_resume.items():
                        if not resume or len(pids) < 2:
                            continue
                        for pid in sorted(pids)[:-1]:
                            subprocess.run(
                                ["taskkill", "/PID", str(pid), "/F"],
                                check=False,
                                timeout=15,
                                capture_output=True,
                                creationflags=0x08000000 if os.name == "nt" else 0,
                            )
                            closed.append(pid)
                    grok = _grok_pids()
                    _send(conn, {"ok": True, "registry": ids, "grok": grok, "closed": closed})
                    return
                _send(conn, {"ok": True, "registry": ids, "grok": grok})
            except Exception as exc:
                _send(conn, {"ok": False, "reason": type(exc).__name__})
            return
        if action == "project-resume":
            try:
                from project_store import load_registry, resume_command, session_installed, sync_session
                from sessions_live import start_resume_process

                project_id = str(payload.get("text") or "silvia-dashboard")
                row = next((item for item in load_registry() if str(item.get("id") or "") == project_id), None)
                if row is None:
                    _send(conn, {"ok": False, "reason": "no-project"})
                    return
                root = Path(str(row.get("root") or ""))
                session = row.get("session") if isinstance(row.get("session"), dict) else {}
                session_id = str(session.get("id") or "")
                home = Path.home() / ".grok"
                if not session_id or not session_installed(root, session_id, home):
                    synced = sync_session({"id": project_id, "root": str(root), "session": session}, grok_home=home)
                    found = synced.get("session") if isinstance(synced.get("session"), dict) else {}
                    session_id = str(found.get("id") or session_id)
                if not session_installed(root, session_id, home):
                    _send(conn, {"ok": False, "reason": "not-installed", "session": session_id})
                    return
                command = resume_command(session_id, root)
                started = start_resume_process(command, str(root))
                time.sleep(2)
                code = started.poll()
                _send(conn, {"ok": code is None, "session": session_id, "pid": int(started.pid), "running": code is None, "code": code})
                _log(f"{peer} project-resume {session_id} {started.pid} running={code is None}")
            except Exception as exc:
                _send(conn, {"ok": False, "reason": type(exc).__name__})
                _log(f"{peer} project-resume failed {type(exc).__name__}")
            return
        if action == "debug-log":
            try:
                root = Path(__file__).resolve().parent
                home = Path.home() / ".grok" / "silvia-dashboard"
                _send(
                    conn,
                    {
                        "ok": True,
                        "debug": _debug_text(home / "debug.log", 300),
                        "listener": _debug_text(home / "remote-sessions.log", 200),
                        "launch": _debug_text(root / "launch-debug.log", 80),
                        "projects": _project_diff(),
                        "grok_pids": _grok_pids(),
                    },
                )
                _log(f"{peer} debug-log")
            except Exception as exc:
                _send(conn, {"ok": False, "reason": type(exc).__name__})
                _log(f"{peer} debug-log failed {type(exc).__name__}")
            return
        if action == "restart-dashboard":
            try:
                report = _resume_files_report()
                before = _dashboard_pids()
                stopped = _stop_dashboard(before)
                task_text = _run_dashboard_task()
                time.sleep(2)
                if "currently running" in task_text.lower():
                    time.sleep(2)
                    task_text = _run_dashboard_task()
                    time.sleep(2)
                running = _dashboard_pids()
                _send(
                    conn,
                    {
                        "ok": bool(running) and bool(report.get("visible")),
                        "report": report,
                        "stopped": stopped,
                        "running": running,
                        "task": task_text[:180],
                    },
                )
                _log(f"{peer} restart-dashboard running={running}")
            except Exception as exc:
                _send(conn, {"ok": False, "reason": type(exc).__name__})
                _log(f"{peer} restart-dashboard failed {type(exc).__name__}")
            return
        _send(conn, {"ok": False, "reason": "unknown-action"})
    finally:
        _PENDING.pop(id(conn), None)
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        try:
            conn.settimeout(0.3)
            while conn.recv(4096):
                pass
        except OSError:
            pass
        try:
            conn.close()
        except OSError:
            pass


def _caller_device_id() -> str:
    from sessions_live import local_device_id, merged_device_rows

    return local_device_id(merged_device_rows())


def ask_device(
    ip: str,
    action: str,
    *,
    session_id: str = "",
    text: str = "",
    timeout: float = 3.0,
    port: int = PORT,
) -> dict[str, Any]:
    """One request to another device. A failure is a result, not a raised error."""
    payload: dict[str, Any] = {"action": action, "device_id": _caller_device_id()}
    if session_id:
        payload["session_id"] = session_id
    if text:
        payload["text"] = text
    try:
        with socket.create_connection((ip, int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            data = b""
            while b"\n" not in data and len(data) < 1_000_000:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        line = data.split(b"\n", 1)[0]
        if not line:
            return {"ok": False, "reason": "no-answer"}
        parsed = json.loads(line.decode("utf-8"))
        if not isinstance(parsed, dict):
            return {"ok": False, "reason": "bad-answer"}
        return parsed
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"ok": False, "reason": type(exc).__name__}


class _Reader:
    """Bytes already read, then the rest of the socket. Same shape as a pipe."""

    def __init__(self, sock: socket.socket, pending: bytes) -> None:
        self._sock = sock
        self._buf = pending

    def read(self, count: int) -> bytes:
        while len(self._buf) < count:
            try:
                chunk = self._sock.recv(max(65536, count - len(self._buf)))
            except OSError:
                break
            if not chunk:
                break
            self._buf += chunk
        out = self._buf[:count]
        self._buf = self._buf[count:]
        return out

    def pending(self) -> int:
        """Bytes already here, plus one non-blocking read. Do not drain forever."""
        self._sock.setblocking(False)
        try:
            try:
                chunk = self._sock.recv(65536)
            except (BlockingIOError, TimeoutError, OSError):
                chunk = b""
            if chunk:
                self._buf += chunk
        finally:
            self._sock.settimeout(None)
        return len(self._buf)

    def unread(self, data: bytes) -> None:
        if data:
            self._buf = bytes(data) + self._buf

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


def remote_mirror_settings(offered: object) -> tuple[float, bool]:
    """png2 is the compressed picture. A raw frame is the failed method."""
    from sessions_live import REMOTE_MIRROR_INTERVAL_S

    if offered == "png2":
        return REMOTE_MIRROR_INTERVAL_S, True
    raise ValueError("raw picture refused")


def open_watch(ip: str, session_id: str, *, timeout: float = 5.0, port: int = PORT) -> _Reader:
    """Connect to a device and return the live picture stream."""
    sock = socket.create_connection((ip, int(port)), timeout=timeout)
    try:
        sock.settimeout(timeout)
        payload = {
            "action": "watch",
            "session_id": session_id,
            "text": "png2",
            "device_id": _caller_device_id(),
        }
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        data = b""
        while b"\n" not in data and len(data) < 1_000_000:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
        line, _, rest = data.partition(b"\n")
        ack = json.loads(line.decode("utf-8")) if line else {"ok": False, "reason": "no-answer"}
        if not isinstance(ack, dict) or not ack.get("ok"):
            raise OSError(str((ack or {}).get("reason") or "the picture did not open"))
        sock.settimeout(None)
        return _Reader(sock, rest)
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def submit_remote(ip: str, session_id: str, text: str) -> list[str]:
    result = ask_device(ip, "submit", session_id=session_id, text=text, timeout=8)
    if not result.get("ok"):
        raise OSError(str(result.get("reason") or "the line was not delivered"))
    sent = result.get("sent")
    if not isinstance(sent, list):
        return []
    return [str(item) for item in sent]


def remote_key_name(virtual_key: int, control: int) -> str:
    """The allowlisted name for a chord the copy already sends locally."""
    for name, (key, _character, flags) in REMOTE_KEYS.items():
        if key == int(virtual_key) and flags == int(control):
            return name
    return ""


def press_remote_key(ip: str, session_id: str, name: str) -> None:
    """Press one allowlisted key on the computer that owns the session."""
    if name not in REMOTE_KEYS:
        raise OSError("rejected")
    result = ask_device(ip, "key", session_id=session_id, text=name, timeout=8)
    if not result.get("ok"):
        raise OSError(str(result.get("reason") or "the key was not delivered"))


def send_remote_plain(ip: str, session_id: str, text: str) -> None:
    """Type text on the owning computer without adding Enter."""
    result = ask_device(ip, "plain", session_id=session_id, text=text, timeout=8)
    if not result.get("ok"):
        raise OSError(str(result.get("reason") or "the line was not delivered"))


def _marked(row: dict[str, Any], ip: str, host: str, *, history: bool) -> dict[str, Any] | None:
    item = _public_row(row, history=history)
    if item is None:
        return None
    item["remote"] = True
    item["remote_ip"] = ip
    item["remote_host"] = host
    if history:
        item["history"] = True
        item["pid"] = ""
    return item


def _remember(ip: str, result: dict[str, Any]) -> None:
    """Keep a recent good session list when one later attempt fails."""
    with _cache_lock:
        previous = _cache.get(ip)
        failed = not result.get("ok")
        if (
            failed
            and previous is not None
            and previous[1].get("ok")
            and time.time() - previous[0] < _GOOD_ANSWER_SECONDS
        ):
            return
        _cache[ip] = (time.time(), result)


_login_pulled: set[str] = set()


def _adopt_windows_login(ip: str) -> None:
    """Keep this PC's Windows credential for a family computer that saved one."""
    with _cache_lock:
        if ip in _login_pulled:
            return
        _login_pulled.add(ip)
    try:
        result = ask_device(ip, "windows-login", timeout=8)
    except Exception:
        return
    if not isinstance(result, dict) or result.get("windows_login") != "saved":
        return
    username = str(result.get("username") or "")
    password = str(result.get("password") or "")
    if not username or not password:
        return
    try:
        from windows_login import remember_target

        remember_target(ip, username, password)
    except Exception:
        return


def _kick(ip: str, timeout: float) -> None:
    with _cache_lock:
        if ip in _inflight:
            return
        _inflight.add(ip)

    def run() -> None:
        try:
            result = ask_device(ip, "list", timeout=timeout)
            if not isinstance(result, dict) or not result.get("ok"):
                time.sleep(0.4)
                result = ask_device(ip, "list", timeout=timeout)
            if not isinstance(result, dict):
                result = {"ok": False, "reason": "bad-answer"}
            _remember(ip, result)
        finally:
            with _cache_lock:
                _inflight.discard(ip)

    threading.Thread(target=run, name="silvia-remote-list", daemon=True).start()


def attach_remote_views(sections: list[dict[str, Any]], timeout: float = _LIST_TIMEOUT) -> list[dict[str, Any]]:
    """Fill remote rows from the last answer. Do not wait on the network."""
    now = time.time()
    for section in sections:
        if section.get("local") or not section.get("tailscale_ip"):
            continue
        ip = str(section.get("tailscale_ip") or "")
        host = str(section.get("hostname") or "")
        if ip:
            threading.Thread(target=_adopt_windows_login, args=(ip,), name="silvia-windows-login", daemon=True).start()
        with _cache_lock:
            cached = _cache.get(ip)
        age = None if cached is None else now - cached[0]
        if cached is not None and age is not None and age < _CACHE_SECONDS:
            _apply_cached(section, cached[1], ip, host)
            continue
        if cached is not None:
            _apply_cached(section, cached[1], ip, host)
        else:
            section["remote_state"] = "checking"
            section["sessions"] = []
            section["history"] = []
        _kick(ip, timeout)
    return sections


def _apply_cached(section: dict[str, Any], result: dict[str, Any], ip: str, host: str) -> None:
    if not result.get("ok"):
        section["remote_state"] = "offline"
        section["sessions"] = []
        section["history"] = []
        return
    sessions = []
    for row in result.get("sessions") or []:
        if isinstance(row, dict):
            item = _marked(row, ip, host, history=False)
            if item is not None:
                sessions.append(item)
    history = []
    for row in result.get("history") or []:
        if isinstance(row, dict):
            item = _marked(row, ip, host, history=True)
            if item is not None:
                history.append(item)
    section["remote_state"] = "ok"
    section["sessions"] = sessions
    section["history"] = history
    section["broadcast_nickname"] = str(result.get("nickname") or "").strip()


def family_peer_ips() -> set[str]:
    """Tailscale addresses from the roster and from device-join files."""
    ips: set[str] = set()
    files = [
        Path.home() / ".grok" / "family-stack" / "family-devices.json",
        Path.home() / ".grok" / "family-stack" / "central" / "devices.json",
    ]
    for folder in (
        Path.home() / "Downloads",
        Path.home() / ".grok" / "family-stack" / "debug-reports",
    ):
        if folder.is_dir():
            files.extend(folder.glob("*-roster.json"))
    for path in files:
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rows: list[Any] = []
        if isinstance(payload, dict) and isinstance(payload.get("devices"), list):
            rows = payload["devices"]
        elif isinstance(payload, dict) and isinstance(payload.get("device"), dict):
            rows = [payload["device"]]
        for row in rows:
            if not isinstance(row, dict):
                continue
            ip = str(row.get("tailscale_ip") or "").strip()
            if ip.count(".") == 3:
                ips.add(ip)
    return ips


def tailscale_ipv4() -> str:
    program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
    exe = Path(program_files) / "Tailscale" / "tailscale.exe"
    if not exe.is_file():
        return ""
    try:
        proc = subprocess.run(
            [str(exe), "ip", "-4"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    for line in (proc.stdout or "").splitlines():
        text = line.strip()
        if text.count(".") == 3:
            return text
    return ""


def _claim_single_instance() -> bool:
    global _mutex_handle
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel.CreateMutexW(None, False, "Local\\SilviaRemoteSessions")
    if not handle:
        return False
    if ctypes.get_last_error() == 183:
        return False
    _mutex_handle = int(handle)
    return True


def listener_should_reload(command: str, accepts_files: bool) -> bool:
    """An old listener still owns the port and does not know the file actions."""
    if accepts_files:
        return False
    text = str(command or "").lower()
    if "remote_sessions.py" not in text or "serve" not in text:
        return False
    if "grok.exe" in text or "powershell_shim.py" in text:
        return False
    return True


def _port_open() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=1.0):
            return True
    except OSError:
        return False


def _files_ready() -> bool:
    result = ask_device("127.0.0.1", "files", timeout=3)
    return bool(result.get("ok")) and isinstance(result.get("files"), list)


def _listener_pid() -> int:
    if os.name != "nt":
        return 0
    try:
        output = subprocess.check_output(
            ["netstat", "-ano", "-p", "tcp"],
            text=True,
            errors="replace",
            timeout=5,
            creationflags=0x08000000,
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[3].upper() != "LISTENING":
            continue
        local = parts[1]
        if local.startswith("127.0.0.1:") and local.endswith(f":{PORT}"):
            try:
                return int(parts[-1])
            except ValueError:
                return 0
    return 0


def _command_line(pid: int) -> str:
    """Process command line. Empty when it cannot be read. No WMI."""
    if os.name != "nt" or pid <= 0:
        return ""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    handle = kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
    if not handle:
        return ""
    try:
        class Info(ctypes.Structure):
            _fields_ = [
                ("ExitStatus", wintypes.LONG),
                ("PebBaseAddress", ctypes.c_void_p),
                ("AffinityMask", ctypes.c_size_t),
                ("BasePriority", wintypes.LONG),
                ("UniqueProcessId", ctypes.c_size_t),
                ("InheritedFromUniqueProcessId", ctypes.c_size_t),
            ]

        info = Info()
        if ntdll.NtQueryInformationProcess(handle, 0, ctypes.byref(info), ctypes.sizeof(info), None) != 0:
            return ""
        if not info.PebBaseAddress:
            return ""
        params = ctypes.c_void_p()
        read = ctypes.c_size_t()
        if not kernel32.ReadProcessMemory(
            handle, ctypes.c_void_p(info.PebBaseAddress + 0x20), ctypes.byref(params), 8, ctypes.byref(read)
        ):
            return ""
        if not params.value:
            return ""
        length = wintypes.USHORT()
        buf = ctypes.c_void_p()
        if not kernel32.ReadProcessMemory(
            handle, ctypes.c_void_p(params.value + 0x70), ctypes.byref(length), 2, ctypes.byref(read)
        ):
            return ""
        if not kernel32.ReadProcessMemory(
            handle, ctypes.c_void_p(params.value + 0x78), ctypes.byref(buf), 8, ctypes.byref(read)
        ):
            return ""
        if not length.value or not buf.value:
            return ""
        raw = ctypes.create_unicode_buffer(length.value // 2)
        if not kernel32.ReadProcessMemory(handle, buf, raw, length.value, ctypes.byref(read)):
            return ""
        return raw.value
    finally:
        kernel32.CloseHandle(handle)


def _is_dashboard_command(line: str) -> bool:
    """The dashboard program. A Grok session and the listener are left alone."""
    text = str(line or "").lower()
    return "silvia-dashboard" in text and "__main__.py" in text and "grok.exe" not in text


_MOVE_WATCHER = r'''
import sys
import time
from pathlib import Path

session_id, project_id, baseline, peer_ip = sys.argv[1:5]
baseline = float(baseline)
home = Path.home() / ".grok"
dash = home / "silvia-dashboard"
sys.path.insert(0, str(dash))
result_path = dash / "session-move-result.txt"
result_path.write_text("armed\n", encoding="utf-8")

def finish(text: str) -> None:
    result_path.write_text(text, encoding="utf-8")

deadline = time.time() + 900
outcome = "timeout"
pid = 0
updates = 0
peer_gone = "no"
seen_gone = 0.0
while time.time() < deadline:
    gone = False
    try:
        from remote_sessions import ask_device

        listed = ask_device(peer_ip, "list", timeout=8)
        ids = [str(row.get("session_id") or "") for row in (listed.get("sessions") or [])]
        gone = bool(listed.get("ok")) and session_id not in ids
    except Exception:
        gone = False
    fresh = False
    has_updates = False
    try:
        import project_store

        meta = project_store.fetch_session(project_store.STORE_URL, project_id)
        files = meta.get("files") or []
        has_updates = any(item.get("path") == "updates.jsonl" for item in files)
        fresh = str(meta.get("id") or "") == session_id and float(meta.get("mtime") or 0) > baseline and has_updates
    except Exception:
        fresh = False
    if gone and seen_gone <= 0:
        seen_gone = time.time()
    if not gone:
        seen_gone = 0.0
    settled = gone and seen_gone > 0 and time.time() - seen_gone > 45 and has_updates and str(meta.get("id") or "") == session_id
    if gone and (fresh or settled):
        peer_gone = "yes"
        try:
            from project_store import load_registry, resume_command, session_installed, sync_session
            from sessions_live import start_resume_process
            from remote_sessions import _grok_pids

            row = next(item for item in load_registry() if str(item.get("id") or "") == project_id)
            synced = sync_session(dict(row), grok_home=home)
            root = Path(str(row.get("root") or ""))
            if not session_installed(root, session_id, home):
                outcome = "not-installed " + str(synced.get("action") or synced.get("reason") or "")
                break
            started = start_resume_process(resume_command(session_id, root), str(root))
            time.sleep(8)
            code = started.poll()
            pid = int(started.pid)
            folder = None
            from project_store import _session_group

            folder = _session_group(home, root) / session_id
            updates_path = folder / "updates.jsonl"
            updates = updates_path.stat().st_size if updates_path.is_file() else 0
            matched = any(session_id in str(item.get("resume") or "") for item in _grok_pids())
            if code is None and matched and updates > 0:
                outcome = "open"
            else:
                outcome = "started-not-open code=%s matched=%s" % (code, matched)
        except Exception as exc:
            outcome = type(exc).__name__
        break
    time.sleep(3)

finish(
    "outcome %s\npid %s\nupdates %s\npeer-gone %s\nsession %s\n"
    % (outcome, pid, updates, peer_gone, session_id)
)
'''


def _arm_session_move(session_id: str, project_id: str, baseline: str, peer_ip: str) -> dict[str, Any]:
    """Start the checker that survives this computer's Grok exiting."""
    script = Path.home() / ".grok" / "silvia-dashboard" / "session-move-check.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(_MOVE_WATCHER.lstrip("\n"), encoding="utf-8")
    pythonw = Path(r"C:\Python314\pythonw.exe")
    if not pythonw.is_file():
        pythonw = Path(sys.executable)
    flags = 0x00000008 | 0x00000200 | 0x08000000 if os.name == "nt" else 0
    proc = subprocess.Popen(
        [str(pythonw), "-u", str(script), session_id, project_id, baseline, peer_ip],
        cwd=str(script.parent),
        creationflags=flags,
        close_fds=True,
    )
    time.sleep(2)
    result_path = script.parent / "session-move-result.txt"
    started = ""
    try:
        started = result_path.read_text(encoding="utf-8")[:200]
    except OSError:
        started = ""
    return {"ok": started.startswith("armed"), "pid": int(proc.pid), "started": started.strip()}


def _push_stopped_session(session_id: str) -> dict[str, Any]:
    """After the Grok process exits, copy its project session to the Pi."""
    from project_store import latest_session, load_registry, sync_session

    home = Path.home() / ".grok"
    target = str(session_id or "")
    for row in load_registry():
        root = Path(str(row.get("root") or ""))
        try:
            local = latest_session(root, home) if root.exists() else None
        except OSError:
            continue
        if not local or str(local.get("id") or "") != target:
            continue
        try:
            return sync_session(dict(row), grok_home=home)
        except OSError as exc:
            return {"ok": False, "reason": type(exc).__name__}
    return {"ok": False, "reason": "no-project"}


def _python_pids() -> list[int]:
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    found: list[int] = []
    ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        if entry.szExeFile.lower() in ("pythonw.exe", "python.exe", "grok.exe"):
            found.append(int(entry.th32ProcessID))
        ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    kernel32.CloseHandle(snap)
    return found


def _dashboard_pids() -> list[int]:
    return [pid for pid in _python_pids() if _is_dashboard_command(_command_line(pid))]


def _grok_pids() -> list[dict[str, Any]]:
    found = []
    for pid in _python_pids():
        line = _command_line(pid)
        if "grok.exe" not in line.lower():
            continue
        parts = line.split()
        resume = ""
        if "--resume" in parts:
            index = parts.index("--resume")
            if index + 1 < len(parts):
                resume = parts[index + 1].strip('"')
        found.append({"pid": pid, "resume": resume[:80]})
    return found


def _project_diff() -> list[dict[str, Any]]:
    """Which shared projects differ from the Pi. Paths only, no file bodies."""
    try:
        from project_store import STORE_URL, _file_map, _sync_map, fetch_manifest, load_registry, scan_tree
    except Exception as exc:
        return [{"ok": False, "reason": type(exc).__name__}]
    found = []
    for row in load_registry():
        folder = Path(str(row.get("root") or ""))
        try:
            local = _sync_map(_file_map(scan_tree(folder))) if folder.exists() else {}
            remote = fetch_manifest(STORE_URL, str(row.get("id") or ""))
            remote_map = _sync_map(_file_map(list(remote.get("files") or [])))
        except (OSError, ValueError) as exc:
            found.append({"id": row.get("id"), "root": str(folder), "reason": type(exc).__name__})
            continue
        differ = [path for path in sorted(set(local) | set(remote_map)) if local.get(path) != remote_map.get(path)]
        if differ:
            found.append({"id": row.get("id"), "root": str(folder), "differ": differ[:12], "count": len(differ)})
    return found


def _debug_text(path: Path, limit: int) -> str:
    """The last lines of one dashboard log. Secrets are hidden again."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    from dashboard_debug import _clean

    kept = lines[-max(1, limit):]
    return "\n".join(_clean(line) for line in kept)


def _resume_files_report() -> dict[str, Any]:
    """Whether this computer's dashboard can open a visible Resume."""
    root = Path(__file__).resolve().parent
    app = root / "app.py"
    store = root / "project_store.py"
    grok = Path.home() / ".grok" / "bin" / "grok.exe"
    app_text = app.read_text(encoding="utf-8") if app.is_file() else ""
    start = app_text.find("def _start_project_resume")
    body = app_text[start:start + 900] if start >= 0 else ""
    store_text = store.read_text(encoding="utf-8") if store.is_file() else ""
    return {
        "visible": "start_resume_process" in body and "0x08000000" not in body,
        "retarget": "def _stored_cwd" in store_text,
        "grok": grok.is_file(),
    }


def _stop_dashboard(pids: list[int]) -> list[int]:
    stopped: list[int] = []
    for pid in pids:
        if pid <= 0 or pid == os.getpid():
            continue
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                check=False,
                timeout=15,
                capture_output=True,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            stopped.append(pid)
        except (OSError, subprocess.SubprocessError):
            continue
    return stopped


def _run_dashboard_task() -> str:
    try:
        result = subprocess.run(
            ["schtasks", "/Run", "/TN", "SilviaDashShow"],
            check=False,
            timeout=20,
            capture_output=True,
            text=True,
            errors="replace",
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return type(exc).__name__
    return ((result.stdout or "") + (result.stderr or "")).strip()


def _stop_pid(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    try:
        os.kill(pid, 9)
    except OSError:
        return


def _start_listener() -> None:
    pythonw = Path(r"C:\Python314\pythonw.exe")
    if not pythonw.is_file():
        found = shutil.which("pythonw")
        pythonw = Path(found) if found else Path("pythonw")
    script = Path(__file__).resolve()
    subprocess.Popen(
        [str(pythonw), "-u", str(script), "serve"],
        cwd=str(script.parent),
        creationflags=0x08000000 if os.name == "nt" else 0,
    )


def _process_start_epoch(pid: int) -> float:
    """When this process started, in Unix seconds. Zero when it cannot be read."""
    if os.name != "nt" or pid <= 0:
        return 0.0
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    )
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return 0.0
    try:
        created = wintypes.FILETIME()
        unused = wintypes.FILETIME()
        if not kernel.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(unused), ctypes.byref(unused), ctypes.byref(unused)
        ):
            return 0.0
        ticks = (int(created.dwHighDateTime) << 32) + int(created.dwLowDateTime)
        return ticks / 10_000_000 - 11644473600
    finally:
        kernel.CloseHandle(handle)


def listener_sources_are_newer(pid: int) -> bool:
    """True when the listener process started before the program files now on disk."""
    started = _process_start_epoch(pid)
    if started <= 0:
        return False
    folder = Path(__file__).resolve().parent
    for name in ("remote_sessions.py", "sessions_live.py"):
        path = folder / name
        try:
            if path.stat().st_mtime > started + 2:
                return True
        except OSError:
            continue
    return False


def ensure_listener() -> bool:
    """Start the session listener when this computer is not answering.

    The dashboard calls this on a timer. A listener that has exited is the
    usual reason another device says this computer did not answer. A listener
    that is still running an older program is replaced so file sharing and
    the remote picture use the program files now on disk.
    """
    if _port_open() and _files_ready():
        pid = _listener_pid()
        if pid and listener_sources_are_newer(pid):
            _stop_pid(pid)
            for _ in range(15):
                if not _port_open():
                    break
                time.sleep(0.2)
            if not _port_open():
                _start_listener()
        return True
    if _port_open():
        pid = _listener_pid()
        command = _command_line(pid) if pid else ""
        if not listener_should_reload(command, False):
            return False
        _stop_pid(pid)
        for _ in range(15):
            if not _port_open():
                break
            time.sleep(0.2)
        if _port_open():
            return False
    _start_listener()
    return False


def serve_forever() -> None:
    """Listen on the Tailscale address. Never on every interface."""
    if not _claim_single_instance():
        _log("already running")
        return
    _log("started")
    while True:
        ip = tailscale_ipv4()
        if not ip:
            _log("waiting for tailscale")
            time.sleep(15)
            continue
        try:
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            # Tailscale forwards the tailnet port to localhost. Binding every
            # interface would accept the wider network, so this stays on loopback.
            server.bind(("127.0.0.1", PORT))
            server.listen(8)
            server.settimeout(5)
        except OSError as exc:
            _log(f"bind failed {type(exc).__name__}")
            time.sleep(15)
            continue
        _log(f"listening 127.0.0.1:{PORT} for {ip}")
        try:
            while True:
                if tailscale_ipv4() != ip:
                    break
                try:
                    conn, addr = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                peer = str(addr[0])
                allowed = family_peer_ips() | {"127.0.0.1", ip}
                threading.Thread(
                    target=handle_client,
                    args=(conn, peer, allowed, LiveOps()),
                    name="silvia-remote-client",
                    daemon=True,
                ).start()
        finally:
            try:
                server.close()
            except OSError:
                pass


def start_test_server(peers: set[str], ops: Any) -> tuple[socket.socket, int, threading.Event]:
    """Loopback listener for tests. It is not the family listener."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    server.settimeout(0.2)
    port = int(server.getsockname()[1])
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                conn, addr = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(
                target=handle_client,
                args=(conn, str(addr[0]), peers, ops),
                daemon=True,
            ).start()

    threading.Thread(target=loop, daemon=True).start()
    return server, port, stop


def run_remote_task(
    ip: str,
    text: str,
    *,
    session_id: str = "",
    result_name: str = "",
    timeout: float = 60,
) -> dict[str, Any]:
    """Send one line to a family computer and, when asked, wait for a shared file.

    A new session is started when session_id is empty. The line must not
    contain a newline: the other computer submits each line as its own task.
    """
    line = str(text or "").strip()
    if not line or "\n" in line or "\r" in line:
        return {"ok": False, "reason": "a remote task is one line"}
    sid = str(session_id or "").strip()
    if not sid:
        before = {
            str(row.get("session_id") or "")
            for row in (ask_device(ip, "list", timeout=8).get("sessions") or [])
            if isinstance(row, dict)
        }
        opened = ask_device(ip, "new-session", text="background", timeout=20)
        sid = str(opened.get("session_id") or "") if isinstance(opened, dict) else ""
        if not sid and isinstance(opened, dict) and opened.get("ok"):
            deadline = time.time() + 10
            while time.time() < deadline and not sid:
                time.sleep(0.5)
                listed = ask_device(ip, "list", timeout=8)
                for row in listed.get("sessions") or []:
                    if not isinstance(row, dict):
                        continue
                    found = str(row.get("session_id") or "")
                    if found and found not in before:
                        sid = found
                        break
        if not sid:
            reason = "the session id was not ready"
            if isinstance(opened, dict) and opened.get("reason"):
                reason = str(opened.get("reason"))
            return {"ok": False, "reason": reason}
    try:
        sent = submit_remote(ip, sid, line)
    except OSError as exc:
        return {"ok": False, "session_id": sid, "reason": str(exc)}
    if not result_name:
        return {"ok": True, "session_id": sid, "sent": sent}
    from file_share import receive_shared

    deadline = time.time() + max(1.0, float(timeout))
    last = "the result file did not arrive"
    while time.time() < deadline:
        try:
            got = receive_shared(ip, result_name, timeout=8)
        except (OSError, ValueError) as exc:
            last = str(exc)
            time.sleep(1)
            continue
        if isinstance(got, dict) and got.get("ok"):
            return {"ok": True, "session_id": sid, "sent": sent, "name": got.get("name"), "bytes": got.get("bytes")}
        if isinstance(got, dict) and got.get("reason"):
            last = str(got.get("reason"))
        time.sleep(1)
    return {"ok": False, "session_id": sid, "sent": sent, "reason": last}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["serve"]:
        serve_forever()
        return 0
    if len(args) >= 3 and args[0] == "task":
        result_name = ""
        if "--result" in args:
            at = args.index("--result")
            if at + 1 >= len(args) or at < 3:
                return 2
            result_name = args[at + 1]
            args = args[:at]
        if len(args) != 3:
            return 2
        result = run_remote_task(args[1], args[2], result_name=result_name)
        print(json.dumps(result), flush=True)
        return 0 if result.get("ok") else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
