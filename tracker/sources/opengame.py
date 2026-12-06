"""OpenGame adapter — https://opengame.io ("host your browser game and find players"; games made with coding agents,
running a $100K game jam in Nov 2026). Researched Nov 30, 2026 (docs/SOURCES.md).

Plain HTML GETs only (Next.js server-rendered pages); robots.txt allows /g/, /@handle and /games and disallows
/api/, /studio, /log and analytics pages, which we never touch. The terms forbid automated collection of private
data and evading rate limits; we read public game pages at 1 request/second.

  /sitemap.xml          every listed game (/g/<publicId>) and every creator (/@handle)       → catalogue
  /games                featured shelves (~14 games, in order)                              → `featured` list
  /g/<publicId>         JSON-LD VideoGame (name, genre, datePublished, author) and the
                        play counter `{"plays":N}` in the page's React data; likeCount (null so far)

There is no public list sorted by plays (the "Most played" grid loads through /api/, which robots.txt disallows),
so the `catalog` list is discovery only: its placements are stored past position 100 and so never kept; ranks
come from plays (game_daily.rank_in_source) like every other platform.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
from collections.abc import Iterable
from datetime import datetime, timezone

from tracker.base import SourceAdapter
from tracker.models import GameRef, GameSnapshot, ListPlacement

log = logging.getLogger(__name__)

SITE = "https://opengame.io"
SITEMAP = f"{SITE}/sitemap.xml"
CATALOG_POSITION_OFFSET = 100_000  # catalogue order means nothing; positions > 100 are not stored

_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>")
_GAME_LOC = re.compile(r"^https://opengame\.io/g/([a-z0-9]+)/?$")
_CREATOR_LOC = re.compile(r"^https://opengame\.io/@([^/]+)/?$")
_FLIGHT = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', re.S)
_LD = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)
_PLAYS = re.compile(r'"plays":(\d+)')
_BY_HANDLE = re.compile(r'"og-game__by","children":\[\["\$","\$L[0-9a-z]+",null,\{"handle":"([^"]+)"')
_GAME_OBJ = re.compile(r'"publicId":"([a-z0-9]+)","slug":"([^"]+)","creatorHandle":"([^"]+)","title":"((?:[^"\\]|\\.)*)"')


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(v) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_sitemap(xml: str) -> tuple[list[str], list[str]]:
    """-> (game publicIds, creator handles) in sitemap order."""
    games, creators = [], []
    for loc in _LOC.findall(xml or ""):
        loc = html_lib.unescape(loc)
        m = _GAME_LOC.match(loc)
        if m:
            games.append(m.group(1))
            continue
        m = _CREATOR_LOC.match(loc)
        if m:
            creators.append(m.group(1))
    return list(dict.fromkeys(games)), list(dict.fromkeys(creators))


def flight_text(page: str) -> str:
    """Concatenate the Next.js RSC flight chunks (JSON string literals) into one text."""
    out = []
    for chunk in _FLIGHT.findall(page or ""):
        try:
            out.append(json.loads(f'"{chunk}"'))
        except ValueError:
            continue
    return "".join(out)


def parse_game_page(page: str, public_id: str) -> dict | None:
    """Fields we use from a /g/<publicId> page, or None if it is not a game page."""
    ld = None
    for block in _LD.findall(page or ""):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for node in data if isinstance(data, list) else [data]:
            if isinstance(node, dict) and node.get("@type") == "VideoGame":
                ld = node
                break
        if ld:
            break
    flight = flight_text(page)
    if ld is None and public_id not in flight:
        return None
    m = _PLAYS.search(flight)
    plays = int(m.group(1)) if m else None
    author = (ld or {}).get("author") if isinstance((ld or {}).get("author"), dict) else {}
    # The game's own "by @handle" line; JSON-LD's author can be the publisher ("OpenGame Studios") or a display name
    by = _BY_HANDLE.search(flight)
    handle = by.group(1) if by else (str(author.get("name") or "").lstrip("@") or None)
    if by:
        author = {"url": f"{SITE}/@{handle}"}
    like = re.search(r'"publicId":"' + re.escape(public_id) + r'","likeCount":(\d+|null)', flight)
    images = (ld or {}).get("image") or []
    return {
        "title": (ld or {}).get("name"),
        "genre": (ld or {}).get("genre"),
        "published_at": _parse_dt((ld or {}).get("datePublished")),
        "creator_handle": handle,
        "creator_url": author.get("url"),
        "plays": plays,
        "likes": int(like.group(1)) if like and like.group(1) != "null" else None,
        "thumbnail": images[0] if isinstance(images, list) and images else None,
        "canonical": (ld or {}).get("url"),
    }


class OpenGame(SourceAdapter):
    name = "opengame"
    display_name = "OpenGame"
    base_url = SITE
    segment = "creation"
    needs_browser = False

    def __init__(self, http, config: dict):
        super().__init__(http, config)
        self._games: list[str] = []
        self._creators: list[str] = []

    def game_url(self, public_id: str) -> str:
        return f"{SITE}/g/{public_id}"

    def _sitemap(self) -> list[str]:
        if not self._games:
            resp = self.http.get(SITEMAP)
            if resp.status_code == 200:
                self._games, self._creators = parse_sitemap(resp.text)
        return self._games

    def discover(self, lists: list[str], top_n: int) -> Iterable[tuple[GameRef, ListPlacement]]:
        now = _utcnow()
        for list_name in lists:
            if list_name == "catalog":
                ids = self._sitemap()[:top_n]
                offset = CATALOG_POSITION_OFFSET
            elif list_name == "featured":
                resp = self.http.get(f"{SITE}/games")
                ids = list(dict.fromkeys(m[0] for m in _GAME_OBJ.findall(flight_text(resp.text))))[:top_n] if resp.status_code == 200 else []
                offset = 0
            else:
                log.warning("opengame: unknown list %r, skipping", list_name)
                continue
            if not ids:
                log.warning("opengame: list %r produced no games", list_name)
            for pos, gid in enumerate(ids, start=1):
                yield (GameRef(source=self.name, external_id=gid, url=self.game_url(gid)),
                       ListPlacement(source=self.name, list_name=list_name, position=offset + pos, external_id=gid, captured_at=now))

    def fetch(self, refs: list[GameRef]) -> Iterable[GameSnapshot]:
        for ref in refs:
            resp = self.http.get(self.game_url(ref.external_id))
            now = _utcnow()
            if resp.status_code in (404, 410):
                yield GameSnapshot(source=self.name, external_id=ref.external_id, url=ref.url, status="gone", captured_at=now)
                continue
            g = parse_game_page(resp.text, ref.external_id)
            if g is None:
                log.warning("opengame: %s did not look like a game page; skipping", ref.url)
                continue
            yield GameSnapshot(
                source=self.name,
                external_id=ref.external_id,
                url=self.game_url(ref.external_id),
                title=g["title"],
                thumbnail_url=g["thumbnail"],
                creator_external_id=g["creator_handle"],
                creator_name=g["creator_handle"],
                creator_url=g["creator_url"] or (f"{SITE}/@{g['creator_handle']}" if g["creator_handle"] else None),
                plays_total=g["plays"],
                likes=g["likes"],
                tags=[g["genre"]] if g["genre"] else [],
                published_at=g["published_at"],
                status="ok",
                captured_at=now,
            )

    def platform_totals(self) -> dict | None:
        """Catalogue size and creator count from the sitemap (plays are summed from game pages later, per day)."""
        if not self._games:
            return None
        return {"games": len(self._games), "creators": len(self._creators) or None}
