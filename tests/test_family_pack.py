"""Family Pack lists every installer portion and keeps uninstall out of Update all."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path.home() / ".grok" / "family-stack"))

import family_pack  # noqa: E402
import stack  # noqa: E402


def test_family_pack_lists_every_installer_portion():
    installer = [name for name, _title, _text in stack.PORTIONS]
    shown = [row["id"] for row in family_pack.components()]
    assert shown[:-1] == installer
    assert shown[-1] == "uninstall"
    assert len(shown) == len(installer) + 1


def test_update_all_never_includes_uninstall_or_memory():
    ids = family_pack.update_ids()
    assert "uninstall" not in ids
    assert "memory" not in ids
    assert "dashboard" in ids
    assert "tailscale" in ids
    assert "rustdesk" in ids
    assert "launchers" in ids


def test_launch_command_names_the_portion_and_does_not_run_it(monkeypatch):
    called = {}

    def refuse(*_args, **_kwargs):
        called["ran"] = True
        raise AssertionError("portion ran")

    monkeypatch.setattr(family_pack.subprocess, "run", refuse)
    argv = family_pack.portion_argv("launchers")
    assert argv[3].endswith("__main__.py")
    assert argv[4:6] == ["portion", "launchers"]
    assert "uninstall" not in argv
    assert "ran" not in called


def test_install_shows_only_when_the_item_is_missing(monkeypatch):
    from app import SilviaDashboard
    from world import build_world, switch_page

    monkeypatch.setattr(family_pack, "_installed", lambda key: key != "rustdesk")
    world = build_world({"resources": [], "capabilities": [], "probes": {}, "usage": {}})
    app = SilviaDashboard(switch_page(world, "family-pack"))
    try:
        app.update()
        ids = {str(hit.get("id") or "") for hit in app.hits}
        assert "family-update-all" in ids
        assert "family-install:rustdesk" in ids
        assert "family-launch:rustdesk" not in ids
        assert "family-launch:tailscale" in ids
        assert "family-install:tailscale" not in ids
        assert "family-launch:dashboard" not in ids
        assert "family-install:dashboard" not in ids
        assert "family-uninstall" in ids
        assert "family-update:rustdesk" not in ids
    finally:
        app.destroy()


def test_dashboard_has_no_install_button_even_when_missing(monkeypatch):
    from app import SilviaDashboard
    from world import build_world, switch_page

    monkeypatch.setattr(family_pack, "_installed", lambda key: key != "dashboard")
    world = build_world({"resources": [], "capabilities": [], "probes": {}, "usage": {}})
    app = SilviaDashboard(switch_page(world, "family-pack"))
    try:
        app.update()
        ids = {str(hit.get("id") or "") for hit in app.hits}
        assert "family-install:dashboard" not in ids
        assert "family-launch:dashboard" not in ids
        assert "family-launch:tailscale" in ids
    finally:
        app.destroy()


def test_dependency_portions_are_not_rows():
    shown = {row["id"] for row in family_pack.components()}
    hidden = {"vcredist", "python", "uv", "node", "plugins", "playbooks", "memory", "central-hub"}
    assert hidden.isdisjoint(shown)
    assert family_pack.check_component("memory")["reason"] == "unknown portion"


def test_a_missing_install_is_not_an_update(monkeypatch):
    monkeypatch.setattr(family_pack, "_installed", lambda _name: False)
    found = family_pack.check_component("launchers")
    assert found["available"] is False
    assert found["reason"] == "not installed"
    assert family_pack.nav_title({"launchers": found}) == "Family Pack"


def test_every_listed_item_has_a_way_to_open():
    for row in family_pack.components():
        key = row["id"]
        if key in {"uninstall", "dashboard", "mempalace"}:
            continue
        assert family_pack.program_path(key) is not None


def test_launch_opens_rustdesk_without_running_the_installer(monkeypatch):
    def forbid_install(name):
        raise AssertionError("installer ran for " + name)

    monkeypatch.setattr(family_pack, "run_portion", forbid_install)
    started: dict[str, list[str]] = {}

    def popen(argv, **_kwargs):
        started["argv"] = list(argv)
        return object()

    monkeypatch.setattr(family_pack.subprocess, "Popen", popen)
    target = Path(r"C:\Program Files\RustDesk\RustDesk.exe")
    monkeypatch.setattr(family_pack, "program_path", lambda _key: target)
    monkeypatch.setattr(Path, "exists", lambda self: self.name == "RustDesk.exe")
    monkeypatch.setattr(Path, "is_dir", lambda self: False)
    result = family_pack.launch_component("rustdesk")
    assert result["opened"] is True
    assert started["argv"] == [str(target)]


def test_nav_marker_appears_only_for_a_real_update():
    assert family_pack.nav_title({"dashboard": {"available": True}}) == "Family Pack ●"
    assert family_pack.nav_title({"tailscale": {"available": False}, "dashboard": {"available": False}}) == "Family Pack"
