"""Debug notes stay free of secrets and name every dashboard feature."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dashboard_debug


def test_a_secret_value_is_not_written(monkeypatch, tmp_path):
    monkeypatch.setenv("SILVIA_DASHBOARD_DEBUG_LOG", str(tmp_path / "debug.log"))
    with dashboard_debug._lock:
        dashboard_debug._lines.clear()
    dashboard_debug.note("save", "password=hunter2 token=abc", feature="windows-login", ok=False)
    text = " ".join(dashboard_debug.recent(5))
    assert "hunter2" not in text
    assert "abc" not in text
    assert "password=<hidden>" in text
    assert "windows-login" in text
    assert "fail" in text


def test_an_unchanged_health_check_is_logged_once(monkeypatch, tmp_path):
    monkeypatch.setenv("SILVIA_DASHBOARD_DEBUG_LOG", str(tmp_path / "debug.log"))
    with dashboard_debug._lock:
        dashboard_debug._lines.clear()
        dashboard_debug._last.clear()
    dashboard_debug.note("hub", "http://127.0.0.1:8765/healthz", feature="health", ok=True, repeat=False)
    dashboard_debug.note("hub", "http://127.0.0.1:8765/healthz", feature="health", ok=True, repeat=False)
    assert len(dashboard_debug.recent(5)) == 1
    dashboard_debug.note("hub", "down", feature="health", ok=False, repeat=False)
    assert len(dashboard_debug.recent(5)) == 2


def test_the_report_names_every_feature(monkeypatch, tmp_path):
    monkeypatch.setenv("SILVIA_DASHBOARD_DEBUG_LOG", str(tmp_path / "debug.log"))
    body = dashboard_debug.snapshot()
    for feature in dashboard_debug.FEATURES:
        assert feature in body
    assert "password" not in body.lower() or "windows-login" in body
