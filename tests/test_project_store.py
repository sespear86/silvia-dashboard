"""Two computers share one project through the store, online or after one leaves."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import project_store
import project_store_server


def _store(tmp_path):
    httpd, port = project_store_server.serve(tmp_path / "store")
    return httpd, f"http://127.0.0.1:{port}"


def test_every_project_stays_on_the_list_when_it_is_not_shared(tmp_path):
    (tmp_path / "alpha").mkdir()
    (tmp_path / "alpha" / "__main__.py").write_text("print(1)\n", encoding="utf-8")
    (tmp_path / "notes").mkdir()
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "__main__.py").write_text("nope\n", encoding="utf-8")
    (tmp_path / "projects" / "picked").mkdir(parents=True)
    fresh = project_store.local_projects(tmp_path, [])
    assert [item["name"] for item in fresh] == ["alpha", "picked"]
    assert [item["shared"] for item in fresh] == [False, False]
    shared = [{"id": "alpha", "name": "alpha", "root": str((tmp_path / "alpha").resolve()), "base": {}, "updated": "today"}]
    again = project_store.local_projects(tmp_path, shared)
    alpha = next(item for item in again if item["name"] == "alpha")
    assert alpha["shared"] is True
    assert alpha["id"] == "alpha"
    stopped = project_store.local_projects(tmp_path, [])
    assert [item["name"] for item in stopped] == ["alpha", "picked"]
    assert all(item["shared"] is False for item in stopped)


def _session(home: Path, project: Path, session_id: str, title: str, body: str, mtime: float) -> None:
    import os
    from urllib.parse import quote

    group = home / "sessions" / quote(str(project.resolve()), safe="")
    folder = group / session_id
    folder.mkdir(parents=True)
    (group / ".cwd").write_text(str(project.resolve()), encoding="utf-8")
    payload = {
        "title": title,
        "grok_home": str(home),
        "info": {"cwd": str(project.resolve()), "id": session_id},
    }
    (folder / "summary.json").write_text(json.dumps(payload), encoding="utf-8")
    (folder / "note.json").write_text(json.dumps({"cwd": str(project.resolve())}), encoding="utf-8")
    updates = folder / "updates.jsonl"
    updates.write_text(body, encoding="utf-8")
    os.utime(updates, (mtime, mtime))


def test_only_the_newest_session_is_shared(tmp_path):
    import os

    httpd, base = _store(tmp_path)
    try:
        home = tmp_path / "grok"
        project = home / "alpha"
        project.mkdir(parents=True)
        (project / "note.txt").write_text("files", encoding="utf-8")
        _session(home, project, "oldses", "Old chat", "old\n", 100)
        _session(home, project, "newses", "New chat", "new\n", 200)
        newest = project_store.latest_session(project, home)
        assert newest["id"] == "newses"
        assert newest["title"] == "New chat"
        record = {"id": "notes", "name": "Notes", "root": str(project), "base": {}}
        pushed = project_store.sync_project(record, base, home)
        assert pushed["session"] == "session-pushed"
        assert record["session"]["id"] == "newses"
        other_home = tmp_path / "other-grok"
        other_project = other_home / "beta"
        other_project.mkdir(parents=True)
        picked = {"id": "notes", "name": "Notes", "root": str(other_project), "base": {}}
        result = project_store.sync_project(picked, base, other_home)
        assert result["session"] == "session-pulled"
        from urllib.parse import quote

        folder = other_home / "sessions" / quote(str(other_project.resolve()), safe="") / "newses"
        assert folder.is_dir()
        assert (folder / "updates.jsonl").read_text(encoding="utf-8") == "new\n"
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        note = json.loads((folder / "note.json").read_text(encoding="utf-8"))
        assert project_store._same_cwd(summary["info"]["cwd"], str(other_project))
        assert project_store._same_cwd(summary["grok_home"], str(other_home))
        assert project_store._same_cwd(note["cwd"], str(other_project))
        assert str(project.resolve()) not in json.dumps(summary)
        assert project_store.session_installed(other_project, "newses", other_home)
        assert not (other_home / "sessions").joinpath(quote(str(other_project.resolve()), safe=""), "oldses").exists()
        assert project_store.resume_command("newses", other_project)[1:4] == ["--resume", "newses", "--cwd"]
    finally:
        httpd.shutdown()


def test_a_running_session_resumes_only_after_shutdown():
    rows = [{"session_id": "newses", "pid": 5}]
    peers = [("100.1.1.1", "other-pc")]

    def ask(ip: str) -> dict:
        assert ip == "100.1.1.1"
        return {"ok": True, "sessions": [{"session_id": "other"}]}

    assert project_store.active_session_host("idle", [], peers, ask) == ""
    assert project_store.active_session_host("newses", rows, peers, ask) == "this computer"
    assert project_store.active_session_host("other", [], peers, ask) == "other-pc"
    assert project_store.resume_choice("", False) == "resume"
    assert project_store.resume_choice("other-pc", False) == "cancel"
    assert project_store.resume_choice("other-pc", True) == "shutdown-and-resume"


def test_a_newer_chat_that_only_names_the_project_is_not_the_session(tmp_path):
    import os

    project = tmp_path / "work"
    project.mkdir()
    home = tmp_path / "grok"
    _session(home, project, "oldses", "Old chat", "old\n", 100)
    other = home / "sessions" / "somewhere-else" / "newses"
    other.mkdir(parents=True)
    (other / "updates.jsonl").write_text("edited " + str(project.resolve()) + "\n", encoding="utf-8")
    (other / "summary.json").write_text('{"title": "This chat"}', encoding="utf-8")
    os.utime(other / "updates.jsonl", (500, 500))
    found = project_store.latest_session(project, home)
    assert found["id"] == "oldses"
    assert found["title"] == "Old chat"


def test_a_short_chat_does_not_replace_a_long_transcript():
    assert project_store._replaces_long_session(2_000_000, 96_000_000) is True
    assert project_store._replaces_long_session(96_000_000, 2_000_000) is False
    assert project_store._replaces_long_session(200, 400) is False


def test_a_newer_short_chat_in_the_project_folder_is_not_the_session(tmp_path):
    import os

    project = tmp_path / "work"
    project.mkdir()
    home = tmp_path / "grok"
    _session(home, project, "longses", "Long chat", "old\n", 100)
    from urllib.parse import quote

    long_updates = home / "sessions" / quote(str(project.resolve()), safe="") / "longses" / "updates.jsonl"
    long_updates.write_bytes(b"x" * project_store._LONG_TRANSCRIPT_BYTES)
    os.utime(long_updates, (100, 100))
    _session(home, project, "shortses", "Short chat", "hi\n", 500)
    found = project_store.latest_session(project, home)
    assert found["id"] == "longses"
    assert found["title"] == "Long chat"


def test_a_long_local_transcript_replaces_a_short_shared_session(tmp_path):
    import os
    from urllib.parse import quote

    httpd, base = _store(tmp_path)
    try:
        short_home = tmp_path / "short-grok"
        short_project = tmp_path / "short-work"
        short_project.mkdir()
        _session(short_home, short_project, "shortses", "Short chat", "hi\n", 500)
        short_record = {"id": "notes", "name": "Notes", "root": str(short_project)}
        short_pushed = project_store.sync_session(short_record, base, short_home)
        assert short_pushed["action"] == "session-pushed"
        assert short_record["session"]["id"] == "shortses"

        home = tmp_path / "grok"
        project = tmp_path / "work"
        project.mkdir()
        _session(home, project, "longses", "Long chat", "old\n", 100)
        long_updates = home / "sessions" / quote(str(project.resolve()), safe="") / "longses" / "updates.jsonl"
        long_updates.write_bytes(b"x" * project_store._LONG_TRANSCRIPT_BYTES)
        os.utime(long_updates, (100, 100))
        _session(home, project, "shortses", "Short chat", "newer\n", 900)
        record = {"id": "notes", "name": "Notes", "root": str(project)}
        restored = project_store.sync_session(record, base, home)
        assert restored["action"] == "session-pushed"
        assert record["session"]["id"] == "longses"
    finally:
        httpd.shutdown()


def test_an_unchanged_session_is_not_uploaded_again(tmp_path, monkeypatch):
    httpd, base = _store(tmp_path)
    try:
        home = tmp_path / "grok"
        project = tmp_path / "work"
        project.mkdir()
        _session(home, project, "onlyses", "Only chat", "same\n", 100)
        calls: list[str] = []
        real = project_store._request

        def spy(url, data=None, method="GET", headers=None, timeout=30):
            if data is not None and "/session/file/" in url:
                calls.append(url)
            return real(url, data, method, headers, timeout)

        monkeypatch.setattr(project_store, "_request", spy)
        record = {"id": "notes", "name": "Notes", "root": str(project)}
        first = project_store.sync_session(record, base, home)
        assert first["action"] == "session-pushed"
        assert calls
        calls.clear()
        second = project_store.sync_session(record, base, home)
        assert second["action"] == "session-current"
        assert calls == []
    finally:
        httpd.shutdown()


def test_a_session_without_updates_jsonl_is_installed(tmp_path):
    project = tmp_path / "work"
    project.mkdir()
    home = tmp_path / "grok"
    project_store.install_session(project, "sumonly", {"summary.json": b'{"title":"Kept"}'}, home)
    assert project_store.session_installed(project, "sumonly", home)
    assert not project_store.session_installed(project, "missing", home)


def test_a_secret_is_not_part_of_the_project(tmp_path):
    (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "debug.log").write_text("local noise", encoding="utf-8")
    (tmp_path / "auth.json").write_text("secret", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_bytes(b"nope")
    files = project_store.scan_tree(tmp_path)
    assert [item["path"] for item in files] == ["note.txt"]


def test_two_computers_stay_in_sync_and_a_conflict_is_kept(tmp_path):
    httpd, base = _store(tmp_path)
    try:
        left = tmp_path / "left"
        right = tmp_path / "right"
        left.mkdir()
        (left / "note.txt").write_text("hello", encoding="utf-8")
        shared = {"id": "notes", "name": "Notes", "root": str(left), "base": {}}
        assert project_store.sync_project(shared, base)["action"] == "pushed"
        picked = {"id": "notes", "name": "Notes", "root": str(right), "base": {}}
        assert project_store.sync_project(picked, base)["action"] == "pulled"
        assert (right / "note.txt").read_text(encoding="utf-8") == "hello"
        (left / "note.txt").write_text("from-left", encoding="utf-8")
        assert project_store.sync_project(shared, base)["action"] == "pushed"
        assert project_store.sync_project(picked, base)["action"] == "pulled"
        assert (right / "note.txt").read_text(encoding="utf-8") == "from-left"
        (left / "note.txt").write_text("left-again", encoding="utf-8")
        (right / "note.txt").write_text("right-edit", encoding="utf-8")
        assert project_store.sync_project(shared, base)["action"] == "pushed"
        conflict = project_store.sync_project(picked, base)
        assert conflict["action"] == "conflict"
        assert (right / "note.txt").read_text(encoding="utf-8") == "right-edit"
    finally:
        httpd.shutdown()


def test_pickup_still_works_after_the_source_stops_syncing(tmp_path):
    httpd, base = _store(tmp_path)
    try:
        left = tmp_path / "left"
        left.mkdir()
        (left / "note.txt").write_bytes(b"kept")
        shared = {"id": "notes", "name": "Notes", "root": str(left), "base": {}}
        project_store.sync_project(shared, base)
        picked = {"id": "notes", "name": "Notes", "root": str(tmp_path / "other"), "base": {}}
        result = project_store.pull_project(picked, base)
        assert result["ok"] is True
        assert (tmp_path / "other" / "note.txt").read_bytes() == b"kept"
    finally:
        httpd.shutdown()
