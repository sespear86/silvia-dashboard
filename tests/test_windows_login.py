"""The Windows login offer stores a protected password or stores none."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import windows_login


def test_not_at_this_time_stores_no_password(tmp_path, monkeypatch):
    forgotten = []
    monkeypatch.setattr(windows_login, "forget_target", lambda target: forgotten.append(target))
    result = windows_login.decline(tmp_path)
    body = (tmp_path / "windows-login.json").read_text(encoding="utf-8")
    assert result == {"ok": True, "windows_login": "not-at-this-time"}
    assert "password" not in body
    assert "protected" not in body
    assert windows_login.load(tmp_path)["windows_login"] == "not-at-this-time"
    assert windows_login.public_record(tmp_path) == {"ok": True, "windows_login": "not-at-this-time"}
    assert forgotten


def test_a_saved_password_is_not_written_in_clear_text(tmp_path, monkeypatch):
    remembered = []
    monkeypatch.setattr(
        windows_login,
        "remember_target",
        lambda target, username, password: remembered.append((target, username, password)) or True,
    )
    secret = "correct-horse"
    result = windows_login.save(tmp_path, "HafCa", secret)
    body = (tmp_path / "windows-login.json").read_text(encoding="utf-8")
    assert result == {"ok": True, "windows_login": "saved"}
    assert secret not in body
    assert json.loads(body)["choice"] == "saved"
    loaded = windows_login.load(tmp_path)
    assert loaded["username"] == "HafCa"
    assert loaded["password"] == secret
    shared = windows_login.public_record(tmp_path)
    assert shared["password"] == secret
    assert remembered and remembered[0][1] == "HafCa" and remembered[0][2] == secret


def test_the_installer_offer_is_deleted_after_it_is_stored(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_login, "remember_target", lambda *_args: True)
    offer = tmp_path / "offer.json"
    secret = "banner-password"
    offer.write_text(
        json.dumps({"username": "HafCa", "protected": windows_login.protect(secret)}),
        encoding="utf-8",
    )
    root = tmp_path / "dash"
    result = windows_login.accept_offer(root, offer, touch_vault=False)
    assert result["windows_login"] == "saved"
    assert not offer.exists()
    assert windows_login.load(root)["password"] == secret
    assert secret not in (root / "windows-login.json").read_text(encoding="utf-8")


def test_a_family_peer_is_told_when_the_password_was_declined(monkeypatch):
    from test_remote_sessions import Ops, _server
    import remote_sessions

    monkeypatch.setattr(
        windows_login,
        "public_login",
        lambda: {"ok": True, "windows_login": "not-at-this-time"},
    )
    server, port, stop = _server({"127.0.0.1"}, Ops())
    try:
        result = remote_sessions.ask_device("127.0.0.1", "windows-login", port=port)
    finally:
        stop.set()
        server.close()
    assert result == {"ok": True, "windows_login": "not-at-this-time"}
    assert "password" not in result
