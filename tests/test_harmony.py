"""Harmony adapter against recorded fixtures (tests/fixtures/harmony/, Nov 30 2026; no network)."""

from __future__ import annotations

import json
from pathlib import Path

from tracker.models import GameRef
from tracker.sources.harmony import Harmony

FIX = Path(__file__).parent / "fixtures"


class HarmonyHttp:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def post_json(self, url, body, headers=None):
        method = url.rsplit("/", 1)[-1]
        self.calls.append((method, body))
        assert headers["Connect-Protocol-Version"] == "1"
        if method == "GetHomePage":
            return json.loads((FIX / "harmony/home.json").read_text())
        if method == "BrowseListings":
            page = json.loads((FIX / "harmony/browse_page1.json").read_text())
            if body["pageToken"]:  # second page: last one
                return {"listings": page["listings"][:1], "nextPageToken": ""}
            return page
        if method == "GetListing":
            return {}
        raise AssertionError(method)


def test_harmony_lists_snapshots_and_totals():
    http = HarmonyHttp()
    a = Harmony(http, {"name": "harmony"})
    found = list(a.discover(["trending", "newest"], 1000))
    trending = [p for _, p in found if p.list_name == "trending"]
    newest = [p for _, p in found if p.list_name == "newest"]
    assert len(trending) == 3 and len(newest) == 4 and [p.position for p in newest] == [1, 2, 3, 4]
    assert a.play_counts_hidden is True
    ref = found[-1][0]
    s = list(a.fetch([ref, GameRef(source="harmony", external_id="missing", url="u")]))
    assert s[0].title and s[0].creator_name and s[0].plays_total is None  # hidden, never 0
    assert s[0].published_at is not None and all("." not in t for t in s[0].tags)
    assert s[1].status == "gone"
    t = a.platform_totals()
    assert t["games"] == len({p.external_id for _, p in found}) and t["extra"]["play_counts_hidden"] is True


def test_harmony_totals_only_after_full_walk():
    a = Harmony(HarmonyHttp(), {"name": "harmony"})
    list(a.discover(["newest"], 2))  # stopped early by top_n
    assert a.platform_totals() is None
