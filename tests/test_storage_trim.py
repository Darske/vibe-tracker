"""Nov 30 storage trim: which daily rows count as 'nothing happened', and the CrazyGames per-game history cap."""
from datetime import date

from tracker.metrics import DailyRow, is_empty_day


def test_is_empty_day():
    d = date(2026, 11, 30)
    assert is_empty_day(DailyRow(day=d, captures=1, plays_delta=0, likes_delta=0))
    assert is_empty_day(DailyRow(day=d, captures=1, plays_delta=0))                    # unknown likes are fine
    assert not is_empty_day(DailyRow(day=d, captures=1))                               # first day / no counters: keep
    assert not is_empty_day(DailyRow(day=d, captures=1, plays_delta=0, likes_delta=3))
    assert not is_empty_day(DailyRow(day=d, captures=1, plays_delta=0, ccu_peak=2))    # people online: keep
    assert not is_empty_day(DailyRow(day=d, captures=1, plays_delta=None, reset_flag=True))
    assert is_empty_day(DailyRow(day=d, captures=1, plays_delta=0, ccu_peak=0))


def test_crazygames_keeps_top_n_plus_listed_games():
    from tracker.models import GameRef
    from tracker.sources.crazygames import CrazyGames
    cg = CrazyGames.__new__(CrazyGames)
    cg.name = "crazygames"
    cg.snapshot_top_n = 2
    cg._rows = {str(i): {"id": i, "totalPlays": 1000 - i, "slug": f"g{i}", "status": "PUBLISHED"} for i in range(6)}
    cg._listed = {"5"}
    assert cg.keep_ids() == {"0", "1", "5"}
    snaps = list(cg.fetch([GameRef(source="crazygames", external_id=str(i), url=f"u{i}") for i in range(6)]))
    assert sorted(s.external_id for s in snaps) == ["0", "1", "5"]
    cg.snapshot_top_n = 50  # catalogue smaller than the cap: keep everything
    assert cg.keep_ids() is None


def test_empty_days_migration_matches_the_rule_and_vacuum_failure_is_not_fatal(monkeypatch):
    import os
    from datetime import date, timedelta

    import psycopg
    import pytest
    from psycopg.rows import dict_row

    from tracker import db
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    c = psycopg.connect(url, row_factory=dict_row)
    c.execute("drop schema public cascade; create schema public;")
    c.commit()
    monkeypatch.setattr(db, "MIGRATIONS", [])          # schema only first
    db.init(c)
    c.execute("insert into sources (name, display_name, base_url, segment) values ('t','T','https://t','creation')")
    gid = c.execute("insert into games (source, external_id, url) values ('t','g','u') returning id").fetchone()["id"]
    old = date.today() - timedelta(days=5)
    rows = [(old, 0, None, None, False), (old + timedelta(days=1), None, None, None, False), (old + timedelta(days=2), 0, None, 3, False),
            (old + timedelta(days=3), 5, 0, None, False), (old + timedelta(days=4), 0, 0, None, True)]
    for d, p, l, ccu, reset in rows:
        c.execute("insert into game_daily (game_id, day, captures, plays_delta, likes_delta, ccu_peak, reset_flag) values (%s,%s,1,%s,%s,%s,%s)",
                  (gid, d, p, l, ccu, reset))
    c.commit()
    import importlib
    importlib.reload(db)                                # restore the real migrations
    real = [m for m in db.MIGRATIONS if m[0] in ("empty_days_v1", "vacuum_full_v2")]
    monkeypatch.setattr(db, "MIGRATIONS", real)
    orig = psycopg.Connection.execute

    def boom(self, sql, *a, **k):
        if isinstance(sql, str) and sql.startswith("VACUUM FULL snapshots"):
            raise psycopg.errors.QueryCanceled("simulated timeout")
        return orig(self, sql, *a, **k)
    monkeypatch.setattr(psycopg.Connection, "execute", boom)
    done = db.migrate(c)
    assert done == ["empty_days_v1"]                    # vacuum migration not recorded after the failure
    left = {r["day"] for r in c.execute("select day from game_daily").fetchall()}
    # only day 0 (plays 0, nothing else, no reset) is deleted: day 1 has no counters, day 2 had people online,
    # day 3 had plays, day 4 is a counter reset
    assert left == {old + timedelta(days=k) for k in (1, 2, 3, 4)}
    monkeypatch.setattr(psycopg.Connection, "execute", orig)
    assert db.migrate(c) == ["vacuum_full_v2"]          # retried and recorded next time
    c.close()
