"""OpenGame adapter against recorded fixtures (tests/fixtures/opengame/, Nov 30 2026; no network)."""

from __future__ import annotations

from pathlib import Path

from tracker.models import GameRef
from tracker.sources.opengame import CATALOG_POSITION_OFFSET, OpenGame, parse_game_page, parse_sitemap

FIX = Path(__file__).parent / "fixtures"


class Resp:
    def __init__(self, status_code: int, text: str = ""):
        self.status_code, self.text = status_code, text


class OpenGameHttp:
    def __init__(self):
        self.urls: list[str] = []

    def get(self, url, **kw):
        self.urls.append(url)
        if url.endswith("/sitemap.xml"):
            return Resp(200, (FIX / "opengame/sitemap.xml").read_text())
        if url.endswith("/games"):
            return Resp(200, (FIX / "opengame/games.html").read_text())
        if url.endswith("/g/eaxgsymmvm"):
            return Resp(200, (FIX / "opengame/game_eaxgsymmvm.html").read_text())
        return Resp(404)


def test_opengame_sitemap_games_and_creators_deduped():
    games, creators = parse_sitemap((FIX / "opengame/sitemap.xml").read_text())
    assert games == ["eaxgsymmvm", "b9fuu6wq9z", "x47fy6qazv", "dnu4cd3k4a", "bvuimsttc9"]  # repeated <url> dropped
    assert creators == ["fieldnote", "Bakaa12", "himanshu748"]


def test_opengame_game_page_fields():
    g = parse_game_page((FIX / "opengame/game_eaxgsymmvm.html").read_text(), "eaxgsymmvm")
    assert g["title"] == "Spindle" and g["genre"] == "Platformer"
    assert g["plays"] == 1 and g["likes"] is None
    assert g["creator_handle"] == "fieldnote" and g["creator_url"] == "https://opengame.io/@fieldnote"
    assert g["published_at"].year == 2026 and g["thumbnail"].startswith("https://")


def test_opengame_not_a_game_page():
    assert parse_game_page("<html>nothing</html>", "abc") is None


def test_opengame_discover_and_fetch():
    a = OpenGame(OpenGameHttp(), {"name": "opengame"})
    found = list(a.discover(["featured", "catalog"], 3000))
    featured = [p for _, p in found if p.list_name == "featured"]
    catalog = [p for _, p in found if p.list_name == "catalog"]
    assert len(featured) == 14 and featured[0].position == 1
    assert [p.external_id for p in catalog][:1] == ["eaxgsymmvm"]
    assert all(p.position > CATALOG_POSITION_OFFSET for p in catalog)  # never stored as a ranking
    snaps = list(a.fetch([GameRef(source="opengame", external_id="eaxgsymmvm", url="u"), GameRef(source="opengame", external_id="zzzz", url="u")]))
    assert snaps[0].plays_total == 1 and snaps[0].creator_external_id == "fieldnote" and snaps[0].tags == ["Platformer"]
    assert snaps[1].status == "gone"
    assert a.platform_totals() == {"games": 5, "creators": 3}
