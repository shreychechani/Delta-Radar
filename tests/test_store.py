import sqlite3
import stat
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from delta_radar import store as store_module
from delta_radar.store import MIGRATIONS, Store, StoreError, default_db_path

TABLES = {
    "papers",
    "embeddings",
    "sentences",
    "runs",
    "cards",
    "claims",
    "sets",
    "shown",
    "feedback",
    "usage",
    "fetched_days",
    "hf_signals",
    "full_texts",
}


def _snapshot(path: Path) -> tuple[int, list[tuple[str, str | None]]]:
    db = sqlite3.connect(path)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        schema = db.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
    finally:
        db.close()
    return version, schema


def _add_card(store: Store, profile: str) -> int:
    store._db.execute(
        "INSERT OR IGNORE INTO papers (id, source, title, abstract, published, fetched_at)"
        " VALUES ('2512.01234', 'arxiv', 'T', 'A', '2026-01-01', '2026-01-02')"
    )
    card_id = store._db.execute(
        "INSERT INTO cards (paper_id, profile, json, written_by, created_at)"
        " VALUES ('2512.01234', ?, '{}', 'key', '2026-01-02')",
        (profile,),
    ).lastrowid
    assert card_id is not None
    return card_id


def _add_claim(store: Store, card_id: int, verified: int, verified_by: str | None) -> None:
    store._db.execute(
        "INSERT INTO claims (card_id, idx, text, sid, quote, verified, verified_by)"
        " VALUES (?, 0, 'claim', 's1', 'quote', ?, ?)",
        (card_id, verified, verified_by),
    )


def _log(store: Store, task: str = "rerank", model: str = "m", cost: float | None = 0.5) -> None:
    store.log_usage(
        task=task, provider="anthropic", model=model, in_tokens=10, out_tokens=2, cost_usd=cost
    )


def test_default_path_is_under_the_home_cache(tmp_path: Path):
    assert default_db_path() == tmp_path / ".cache/delta/delta.db"


def test_fresh_database_reaches_version_5(tmp_path: Path):
    path = tmp_path / "new/folder/delta.db"

    with Store(path):
        pass

    version, schema = _snapshot(path)
    assert version == 5
    assert {name for name, _ in schema} >= TABLES
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_no_path_uses_the_default(tmp_path: Path):
    with Store():
        pass

    assert (tmp_path / ".cache/delta/delta.db").is_file()


def test_connection_uses_wal_and_foreign_keys(tmp_path: Path):
    with Store(tmp_path / "delta.db") as store:
        assert store._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert store._db.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_reopening_changes_nothing(tmp_path: Path):
    path = tmp_path / "delta.db"
    with Store(path) as store:
        _log(store)
    before = _snapshot(path)

    with Store(path) as store:
        rows = store.usage_since(datetime(2000, 1, 1, tzinfo=UTC))

    assert _snapshot(path) == before
    assert [row.calls for row in rows] == [1]


def test_failing_migration_rolls_back_fully(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "delta.db"
    with Store(path):
        pass
    before = _snapshot(path)
    broken = ("CREATE TABLE extra (x)", "this is not SQL")
    monkeypatch.setattr(store_module, "MIGRATIONS", (*MIGRATIONS, broken))

    with pytest.raises(StoreError):
        Store(path)

    assert _snapshot(path) == before


def test_failing_first_migration_leaves_an_empty_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "delta.db"
    monkeypatch.setattr(store_module, "MIGRATIONS", (("CREATE TABLE extra (x)", "nonsense"),))

    with pytest.raises(StoreError):
        Store(path)

    assert _snapshot(path) == (0, [])


def test_newer_database_is_refused(tmp_path: Path):
    path = tmp_path / "delta.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()

    with pytest.raises(StoreError) as error:
        Store(path)

    assert str(error.value) == (
        "This database was made by a newer delta-radar. Update delta-radar."
    )
    assert _snapshot(path) == (99, [])


def test_a_file_that_is_not_a_database_is_a_store_error(tmp_path: Path):
    path = tmp_path / "delta.db"
    path.write_text("not a database " * 100)

    with pytest.raises(StoreError, match=r"delta\.db"):
        Store(path)


def test_a_folder_that_cannot_be_made_is_a_store_error(tmp_path: Path):
    (tmp_path / "file").write_text("")

    with pytest.raises(StoreError):
        Store(tmp_path / "file/delta.db")


def test_using_a_closed_store_is_a_store_error(tmp_path: Path):
    store = Store(tmp_path / "delta.db")
    store.close()

    with pytest.raises(StoreError):
        _log(store)
    with pytest.raises(StoreError):
        store.usage_since(datetime(2000, 1, 1, tzinfo=UTC))


def test_verified_claim_needs_verified_by(tmp_path: Path):
    with Store(tmp_path / "delta.db") as store:
        card_id = _add_card(store, "p")

        with pytest.raises(sqlite3.IntegrityError):
            _add_claim(store, card_id, verified=1, verified_by=None)
        _add_claim(store, card_id, verified=1, verified_by="agent")


def test_deleting_a_card_deletes_its_claims(tmp_path: Path):
    with Store(tmp_path / "delta.db") as store:
        card_id = _add_card(store, "p")
        _add_claim(store, card_id, verified=0, verified_by=None)

        store._db.execute("DELETE FROM cards WHERE id = ?", (card_id,))

        assert store._db.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == 0


def test_two_profiles_can_each_hold_a_card_for_one_paper(tmp_path: Path):
    with Store(tmp_path / "delta.db") as store:
        assert _add_card(store, "a") != _add_card(store, "b")
        with pytest.raises(sqlite3.IntegrityError):
            _add_card(store, "a")


def test_usage_is_grouped_by_task_provider_and_model(tmp_path: Path):
    with Store(tmp_path / "delta.db") as store:
        _log(store, cost=0.25)
        _log(store, cost=0.5)
        _log(store, cost=None)
        _log(store, task="card", model="other", cost=None)

        rows = store.usage_since(datetime(2000, 1, 1, tzinfo=UTC))

    assert [row.model_dump() for row in rows] == [
        {
            "task": "card",
            "provider": "anthropic",
            "model": "other",
            "calls": 1,
            "in_tokens": 10,
            "out_tokens": 2,
            "cost_usd": 0.0,
            "unpriced_calls": 1,
        },
        {
            "task": "rerank",
            "provider": "anthropic",
            "model": "m",
            "calls": 3,
            "in_tokens": 30,
            "out_tokens": 6,
            "cost_usd": 0.75,
            "unpriced_calls": 1,
        },
    ]


def test_usage_is_filtered_by_time_in_any_zone(tmp_path: Path):
    with Store(tmp_path / "delta.db") as store:
        _log(store)
        store._db.execute("UPDATE usage SET at = '2026-03-01T12:00:00.000000+00:00'")
        noon = datetime(2026, 3, 1, 12, tzinfo=UTC)
        east = timezone(timedelta(hours=5))

        assert len(store.usage_since(noon.astimezone(east))) == 1
        assert store.usage_since((noon + timedelta(seconds=1)).astimezone(east)) == []


def test_usage_time_is_stored_as_utc_iso_8601(tmp_path: Path):
    with Store(tmp_path / "delta.db") as store:
        _log(store)
        at = store._db.execute("SELECT at FROM usage").fetchone()[0]

    assert datetime.fromisoformat(at).utcoffset() == timedelta(0)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_database_is_private_inside_an_existing_open_folder(tmp_path: Path):
    folder = tmp_path / "open"
    folder.mkdir()
    folder.chmod(0o755)

    with Store(folder / "delta.db") as store:
        _log(store)
        assert {_mode(file) for file in folder.iterdir()} == {0o600}

    assert _mode(folder) == 0o755


def test_an_existing_database_is_made_private(tmp_path: Path):
    path = tmp_path / "delta.db"
    with Store(path):
        pass
    path.chmod(0o644)

    with Store(path):
        pass

    assert _mode(path) == 0o600


def test_a_failed_chmod_is_a_store_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError("not yours")

    monkeypatch.setattr(Path, "chmod", refuse)

    with pytest.raises(StoreError, match="not yours"):
        Store(tmp_path / "delta.db")


def test_a_refused_newer_database_is_not_modified(tmp_path: Path):
    path = tmp_path / "delta.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    before = path.read_bytes()

    with pytest.raises(StoreError, match="newer delta-radar"):
        Store(path)

    assert path.read_bytes() == before
