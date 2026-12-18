"""Broadcast names travel. Personal names stay on this computer."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import device_nickname


def test_a_broadcast_name_shows_the_computer_name_underneath(monkeypatch, tmp_path):
    monkeypatch.setenv("SILVIA_DASHBOARD_HOME", str(tmp_path))
    assert device_nickname.save_own("Mommy's Laptop") == "Mommy's Laptop"
    primary, secondary = device_nickname.present(
        {"id": "hafca@desktop-58q4a1f", "hostname": "DESKTOP-58Q4A1F", "roster_name": "DESKTOP-58Q4A1F", "local": True}
    )
    assert primary == "Mommy's Laptop"
    assert secondary == "(DESKTOP-58Q4A1F)"
    saved = json.loads((tmp_path / "device-nickname.json").read_text(encoding="utf-8"))
    assert saved == {"nickname": "Mommy's Laptop"}
    assert not (tmp_path / "device-nicknames-local.json").exists()


def test_a_personal_name_stays_local_and_uses_aka(monkeypatch, tmp_path):
    monkeypatch.setenv("SILVIA_DASHBOARD_HOME", str(tmp_path))
    device_nickname.save_local("bspea@desktop-acub0kl", "Bria's Computer")
    primary, secondary = device_nickname.present(
        {
            "id": "bspea@desktop-acub0kl",
            "hostname": "DESKTOP-ACUB0KL",
            "roster_name": "bspea",
            "local": False,
            "broadcast_nickname": "",
        }
    )
    assert primary == "Bria's Computer aka bspea"
    assert secondary == "(DESKTOP-ACUB0KL)"
    broadcast = {"nickname": device_nickname.own_nickname()}
    assert "Bria's Computer" not in json.dumps(broadcast)
    device_nickname.save_local("bspea@desktop-acub0kl", "")
    cleared, _secondary = device_nickname.present(
        {"id": "bspea@desktop-acub0kl", "hostname": "DESKTOP-ACUB0KL", "roster_name": "bspea", "local": False}
    )
    assert cleared == "bspea"


def test_a_personal_name_uses_a_broadcast_name_after_aka(monkeypatch, tmp_path):
    monkeypatch.setenv("SILVIA_DASHBOARD_HOME", str(tmp_path))
    device_nickname.save_local("hafca@desktop-58q4a1f", "Living Room")
    primary, secondary = device_nickname.present(
        {
            "id": "hafca@desktop-58q4a1f",
            "hostname": "DESKTOP-58Q4A1F",
            "roster_name": "DESKTOP-58Q4A1F",
            "local": False,
            "broadcast_nickname": "Mommy's Laptop",
        }
    )
    assert primary == "Living Room aka Mommy's Laptop"
    assert secondary == "(DESKTOP-58Q4A1F)"
