"""Release and Alpha page lists come from the shipped host decision."""
from __future__ import annotations

import sys
from pathlib import Path

DASH = Path(r"C:\Users\Irika\.grok\silvia-dashboard")
sys.path.insert(0, str(DASH))

from world import (  # noqa: E402
    PUBLISHER_HOST,
    RELEASE_HIDDEN_TITLES,
    build_world,
    installer_required_page_ids,
    page_list,
    pages_for_host,
)


def test_publisher_keeps_every_section_and_release_hides_the_rest() -> None:
    alpha = pages_for_host(PUBLISHER_HOST)
    release = pages_for_host("DESKTOP-58Q4A1F")
    required = installer_required_page_ids()
    assert [page["id"] for page in alpha] == [page["id"] for page in page_list()]
    release_ids = {page["id"] for page in release}
    for page in page_list():
        hidden = page["title"] in RELEASE_HIDDEN_TITLES and page["id"] not in required
        if hidden:
            assert page["id"] not in release_ids
        else:
            assert page["id"] in release_ids
    assert len(release) < len(alpha)
    world = build_world({}, hostname="DESKTOP-58Q4A1F")
    assert [page["id"] for page in world["pages"]] == [page["id"] for page in release]
    assert world["page"] == release[0]["id"]
    publisher = build_world({}, hostname=PUBLISHER_HOST)
    assert [page["id"] for page in publisher["pages"]] == [page["id"] for page in page_list()]
