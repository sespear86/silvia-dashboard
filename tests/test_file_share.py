"""Family devices can list, send, and receive a shared file."""
from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import file_share
import remote_sessions
from test_remote_sessions import Ops, _server


class _OnePacket:
    def __init__(self, blob: bytes) -> None:
        self.blob = blob

    def recv(self, count: int) -> bytes:
        chunk = self.blob[:count]
        self.blob = self.blob[count:]
        return chunk


def test_the_cap_is_10_gb_and_a_partial_file_stays_hidden(tmp_path, monkeypatch):
    monkeypatch.setattr(file_share, "share_dir", lambda: tmp_path)
    assert file_share.MAX_BYTES == 10 * 1024 * 1024 * 1024
    (tmp_path / ".note.txt.partial").write_bytes(b"x")
    assert file_share.list_shared() == []


def test_a_file_name_cannot_leave_the_share(tmp_path, monkeypatch):
    monkeypatch.setattr(file_share, "share_dir", lambda: tmp_path)
    assert file_share.safe_name("folder/note.txt") == "note.txt"
    try:
        file_share.safe_name("..")
    except ValueError:
        pass
    else:
        raise AssertionError("parent name was allowed")


def test_two_sides_exchange_a_file(tmp_path, monkeypatch):
    import contextvars

    other = tmp_path / "inbox"
    other.mkdir()
    where = contextvars.ContextVar("share", default=tmp_path)
    monkeypatch.setattr(file_share, "share_dir", lambda: where.get())
    saved = file_share.save_shared("note.txt", b"hello family")
    assert saved["bytes"] == 12
    ops = Ops()
    server, port, stop = _server({"127.0.0.1"}, ops)
    try:
        listed = remote_sessions.ask_device("127.0.0.1", "files", port=port)
        assert listed["ok"] is True
        assert listed["files"][0]["name"] == "note.txt"
        where.set(other)
        got = file_share.receive_shared("127.0.0.1", "note.txt", port=port)
        assert got["ok"] is True
        assert (other / "note.txt").read_bytes() == b"hello family"
        packet = json.dumps({"action": "put-file", "text": "note2.txt|5", "device_id": "desk"}).encode() + b"\nhello"
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(packet)
            ack = b""
            while b"\n" not in ack:
                piece = sock.recv(1024)
                if not piece:
                    break
                ack += piece
        assert json.loads(ack.decode())["ok"] is True
        assert (tmp_path / "note2.txt").read_bytes() == b"hello"
    finally:
        stop.set()
        server.close()


def test_a_file_over_10_gb_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(file_share, "share_dir", lambda: tmp_path)
    ops = Ops()
    server, port, stop = _server({"127.0.0.1"}, ops)
    try:
        text = f"big.bin|{file_share.MAX_BYTES + 1}"
        packet = json.dumps({"action": "put-file", "text": text, "device_id": "desk"}).encode() + b"\n"
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(packet)
            ack = b""
            while b"\n" not in ack:
                piece = sock.recv(1024)
                if not piece:
                    break
                ack += piece
        result = json.loads(ack.decode())
        assert result["ok"] is False
        assert result["reason"] == "that file is over 10 GB"
        assert list(tmp_path.iterdir()) == []
    finally:
        stop.set()
        server.close()


def test_an_old_listener_reloads_and_this_session_does_not():
    assert remote_sessions.listener_should_reload(
        r"C:\Python314\pythonw.exe -u C:\Users\HafCa\.grok\silvia-dashboard\remote_sessions.py serve",
        False,
    )
    assert remote_sessions.listener_should_reload(
        r"C:\Python314\pythonw.exe -u C:\dash\remote_sessions.py serve",
        True,
    ) is False
    assert remote_sessions.listener_should_reload(r"C:\Users\Irika\.grok\bin\grok.exe", False) is False


def test_a_header_and_body_in_one_packet_stay_together():
    header = json.dumps({"ok": True, "name": "note.txt", "bytes": 5}).encode() + b"\n"
    sock = _OnePacket(header + b"hello")
    line = file_share._read_line(sock)
    assert json.loads(line.decode())["bytes"] == 5
    assert file_share._read_exact(sock, 5) == b"hello"
