"""Harmony adapter — https://playharmony.ai (web games by the Manticore community; launched Oct 25, 2026).

The site is a single-page app that reads a public Connect (JSON over HTTP POST) API on https://api.playharmony.ai
(no robots.txt there; playharmony.ai serves none either). No login, no browser. Researched Nov 30, 2026
(docs/SOURCES.md):

  POST /ugs.showcase.v1.ShowcaseService/BrowseListings   {"kind":"LISTING_KIND_GAME","sort":S,"pageSize":100,"pageToken":t}
       → {listings:[PublicListing], nextPageToken}      sorts: LISTING_SORT_MOST_PLAYED | _HOT | _NEWEST | _RECENTLY_UPDATED
  POST /ugs.showcase.v1.ShowcaseService/GetHomePage      {} → {featured, trending, tagRows, playCountsHidden}

PublicListing carries listingId, title, creator{accountId, displayName}, favoriteCount, firstPublishedAt,
lastPublishedAt, tags, multiplayerModes, and has fields for playCount/downloadCount. **Play counts are hidden**:
GetHomePage says `playCountsHidden: true` and listings omit them, so we do not try to get them. What is tracked:
list positions (most played, trending, newest) and favourites. The whole catalogue is ~120 games (Nov 30), two pages.

Lists:
  most_played  BrowseListings LISTING_SORT_MOST_PLAYED (the site's own plays ranking, without the numbers)
  hot          BrowseListings LISTING_SORT_HOT
  newest       BrowseListings LISTING_SORT_NEWEST (whole catalogue; first-seen dates and releases)
  trending     GetHomePage.trending (20)
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime, timezone

from tracker.base import SourceAdapter
from tracker.models import GameRef, GameSnapshot, ListPlacement

log = logging.getLogger(__name__)

SITE = "https://playharmony.ai"
API = "https://api.playharmony.ai/ugs.showcase.v1.ShowcaseService"
HEADERS = {"Connect-Protocol-Version": "1", "Origin": SITE}
PAGE_SIZE = 100
MAX_PAGES = 20  # safety cap (~2 pages today)
SORTS = {"most_played": "LISTING_SORT_MOST_PLAYED", "hot": "LISTING_SORT_HOT", "newest": "LISTING_SORT_NEWEST",
         "updated": "LISTING_SORT_RECENTLY_UPDATED"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _int_or_none(v) -> int | None:
    try:
        return int(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _parse_dt(v) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


class Harmony(SourceAdapter):
    name = "harmony"
    display_name = "Harmony"
    base_url = SITE
    segment = "creation"
    needs_browser = False

    def __init__(self, http, config: dict):
        super().__init__(http, config)
        self._rows: dict[str, dict] = {}       # listingId -> latest listing seen this run
        self._catalog_done = False
        self.play_counts_hidden: bool | None = None

    def game_url(self, listing_id: str) -> str:
        return f"{SITE}/games/{listing_id}"

    def _call(self, method: str, body: dict) -> dict:
        return self.http.post_json(f"{API}/{method}", body, headers=HEADERS) or {}

    def _browse(self, sort: str, top_n: int) -> Iterable[dict]:
        token, n = "", 0
        for _ in range(MAX_PAGES):
            data = self._call("BrowseListings", {"kind": "LISTING_KIND_GAME", "sort": sort, "pageSize": PAGE_SIZE, "pageToken": token})
            items = [x for x in data.get("listings") or [] if isinstance(x, dict) and x.get("listingId")]
            for x in items:
                yield x
                n += 1
                if n >= top_n:
                    return
            token = data.get("nextPageToken") or ""
            if not token or not items:
                if sort == SORTS["newest"]:
                    self._catalog_done = True
                return

    def discover(self, lists: list[str], top_n: int) -> Iterable[tuple[GameRef, ListPlacement]]:
        now = _utcnow()
        for list_name in lists:
            if list_name == "trending":
                home = self._call("GetHomePage", {})
                self.play_counts_hidden = home.get("playCountsHidden")
                items = [x for x in home.get("trending") or [] if isinstance(x, dict) and x.get("listingId")][:top_n]
            elif list_name in SORTS:
                items = self._browse(SORTS[list_name], top_n)
            else:
                log.warning("harmony: unknown list %r, skipping", list_name)
                continue
            pos = 0
            for x in items:
                lid = str(x["listingId"])
                self._rows[lid] = x
                pos += 1
                yield (GameRef(source=self.name, external_id=lid, url=self.game_url(lid)),
                       ListPlacement(source=self.name, list_name=list_name, position=pos, external_id=lid, captured_at=now))

    def fetch(self, refs: list[GameRef]) -> Iterable[GameSnapshot]:
        now = _utcnow()
        for ref in refs:
            x = self._rows.get(ref.external_id)
            if x is None:  # watchlist game not on any list this run: ask for it directly
                data = self._call("GetListing", {"listingId": ref.external_id})
                x = data.get("listing") if isinstance(data, dict) else None
                if not x:
                    yield GameSnapshot(source=self.name, external_id=ref.external_id, url=ref.url, status="gone", captured_at=now)
                    continue
                self._rows[ref.external_id] = x
            yield self._snapshot(ref, x, now)

    def _snapshot(self, ref: GameRef, x: dict, now: datetime) -> GameSnapshot:
        creator = x.get("creator") if isinstance(x.get("creator"), dict) else {}
        thumb = x.get("thumbnail") if isinstance(x.get("thumbnail"), dict) else {}
        return GameSnapshot(
            source=self.name,
            external_id=ref.external_id,
            url=self.game_url(ref.external_id),
            title=x.get("title"),
            thumbnail_url=thumb.get("smallUrl") or thumb.get("largeUrl"),
            creator_external_id=creator.get("accountId"),
            creator_name=creator.get("displayName"),
            creator_url=None,
            plays_total=_int_or_none(x.get("playCount")),   # hidden by Harmony today -> None, never 0
            likes=_int_or_none(x.get("favoriteCount")),     # favourites (the site's heart)
            tags=[str(t).split(".", 1)[-1] for t in x.get("tags") or []],
            published_at=_parse_dt(x.get("firstPublishedAt")),
            status="ok",
            captured_at=now,
        )

    def platform_totals(self) -> dict | None:
        """Catalogue size and creators, when the newest list was walked to the end."""
        if not self._catalog_done:
            return None
        creators = {(x.get("creator") or {}).get("accountId") for x in self._rows.values()}
        creators.discard(None)
        return {"games": len(self._rows), "creators": len(creators) or None,
                "extra": {"favorites_total": sum(_int_or_none(x.get("favoriteCount")) or 0 for x in self._rows.values()),
                          "play_counts_hidden": self.play_counts_hidden}}
