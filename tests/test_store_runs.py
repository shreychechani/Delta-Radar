from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from delta_radar.sources.base import Paper
from delta_radar.store import Run, Shown, Store, StoreError

AT = datetime(2026, 3, 10, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
PAPER = "2603.00001"
OTHER = "2603.00002"


def _run(run_id: str = "r1", **changes: Any) -> Run:
    fields: dict[str, Any] = {
        "run_id": run_id,
        "kind": "radar",
        "run_mode": "basic",
        "profile": "p1",
        "created_at": AT,
        "params": {"fingerprint": "f1", "days": None, "complete": True},
        "shortlist": [{"id": PAPER, "base": 0.5, "matched": ["reranking"]}],
        "picks": [{"paper_id": PAPER, "why": "Émile"}],
    }
    return Run(**(fields | changes))


def _shown(paper_id: str = PAPER) -> Shown:
    return Shown(paper_id, "why", 0.5, "basic")


@pytest.fixture
def store(tmp_path: Path):
    with Store(tmp_path / "delta.db") as opened:
        opened.save_papers(
            [
                Paper(
                    id=paper_id,
                    version=1,
                    source="arxiv",
                    title="A title",
                    abstract="An abstract",
                    authors=(),
                    categories=("cs.IR",),
                    published=AT,
                )
                for paper_id in (PAPER, OTHER)
            ],
            at=AT,
        )
        yield opened


def _rows(store: Store, sql: str) -> list[tuple[Any, ...]]:
    return store._db.execute(sql).fetchall()


def test_a_run_is_saved_done_with_its_shown_papers(store: Store):
    store.save_run(_run(), [_shown()])

    assert _rows(store, "SELECT run_id, kind, run_mode, profile, step FROM runs") == [
        ("r1", "radar", "basic", "p1", "done")
    ]
    assert _rows(
        store,
        "SELECT paper_id, profile, mode, set_name, why, score, shown_at, run_id, ranked_by"
        " FROM shown",
    ) == [
        (
            PAPER,
            "p1",
            "radar",
            None,
            "why",
            0.5,
            "2026-03-10T12:00:00.000000+00:00",
            "r1",
            "basic",
        )
    ]


def test_a_saved_run_reads_back_the_same(store: Store):
    store.save_run(_run(), [])

    assert store.find_run("p1", AT, "f1") == _run()


def test_save_run_is_all_or_nothing(store: Store):
    with pytest.raises(StoreError):
        store.save_run(_run(), [_shown(), _shown("2699.99999")])

    assert _rows(store, "SELECT * FROM runs") == []
    assert _rows(store, "SELECT * FROM shown") == []


def test_last_run_is_the_newest_radar_run_before(store: Store):
    store.save_run(_run("old", created_at=AT - 2 * HOUR), [])
    store.save_run(_run("new", created_at=AT - HOUR), [])
    store.save_run(_run("at", created_at=AT), [])
    store.save_run(_run("search", kind="search", created_at=AT - HOUR / 2), [])
    store.save_run(_run("p2", profile="p2", created_at=AT - HOUR / 2), [])

    assert store.last_run("p1", AT) == AT - HOUR
    assert store.last_run("p1", AT - 2 * HOUR) is None


def test_last_run_compares_moments_not_clock_faces(store: Store):
    store.save_run(_run(), [])
    ahead = timezone(timedelta(hours=5))

    assert store.last_run("p1", (AT + HOUR).astimezone(ahead)) == AT
    assert store.last_run("p1", AT.astimezone(ahead)) is None


def test_last_run_ignores_runs_with_days(store: Store):
    store.save_run(_run("week", created_at=AT - HOUR), [])
    store.save_run(_run("day", params={"days": 1, "complete": True}), [])

    assert store.last_run("p1", AT + HOUR) == AT - HOUR


def test_last_run_is_the_newest_complete_run_else_the_oldest(store: Store):
    partial = {"days": None, "complete": False}
    store.save_run(_run("first", created_at=AT - 3 * HOUR, params=partial), [])
    store.save_run(_run("second", created_at=AT - HOUR, params={"days": None}), [])

    assert store.last_run("p1", AT + HOUR) == AT - 3 * HOUR

    store.save_run(_run("whole", created_at=AT - 2 * HOUR), [])

    assert store.last_run("p1", AT + HOUR) == AT - 2 * HOUR


def test_last_run_ignores_unfinished_runs(store: Store):
    store.save_run(_run(), [])
    store._db.execute("UPDATE runs SET step = 'ranking'")

    assert store.last_run("p1", AT + HOUR) is None
    assert store.find_run("p1", AT, "f1") is None


def test_find_run_takes_the_newest_match_since(store: Store):
    store.save_run(_run("a"), [])
    store.save_run(_run("b", created_at=AT + HOUR), [])
    store.save_run(_run("c", created_at=AT + 2 * HOUR, params={"fingerprint": "f2"}), [])
    # A run with --days can be repeated, though last_run doesn't count it.
    store.save_run(_run("d", profile="p2", params={"fingerprint": "f1", "days": 3}), [])

    found = store.find_run("p1", AT, "f1")

    assert found is not None
    assert found.run_id == "b"
    assert store.find_run("p1", AT + 2 * HOUR, "f1") is None
    assert store.find_run("p2", AT, "f1") is not None
    assert store.find_run("p1", AT, "nothing") is None


@pytest.mark.parametrize(
    "damage",
    [
        "params_json = '{'",
        "params_json = '[1]'",
        "picks_json = 'not json'",
        "shortlist_json = '{}'",
        "picks_json = X'ff'",
        "picks_json = CAST(X'5bff5d' AS TEXT)",
        "picks_json = replace(hex(zeroblob(50000)), '00', '[')",
        "created_at = '2026-99-99'",
    ],
)
def test_a_damaged_run_is_treated_as_not_found(store: Store, damage: str):
    store.save_run(_run("good", created_at=AT - HOUR), [])
    store.save_run(_run("bad"), [])
    store._db.execute(f"UPDATE runs SET {damage} WHERE run_id = 'bad'")  # noqa: S608

    assert store.last_run("p1", datetime(2027, 1, 1, tzinfo=UTC)) == AT - HOUR
    found = store.find_run("p1", AT - HOUR, "f1")
    assert found is not None
    assert found.run_id == "good"


def test_shown_ids_are_per_profile_and_before(store: Store):
    store.save_run(_run("a", created_at=AT - HOUR), [_shown(PAPER)])
    store.save_run(_run("b"), [_shown(OTHER)])

    assert store.shown_ids("p1", AT) == {PAPER}
    assert store.shown_ids("p1", AT + HOUR) == {PAPER, OTHER}
    assert store.shown_ids("p2", AT + HOUR) == set()


def test_feedback_is_replaced_and_separate_per_profile(store: Store):
    store.set_feedback(PAPER, "p1", "useful", AT)
    store.set_feedback(PAPER, "p2", "useful", AT)
    store.set_feedback(PAPER, "p1", "skip", AT + HOUR)
    store.set_feedback(OTHER, "p1", "useful", AT)

    assert store.feedback("p1") == {PAPER: "skip", OTHER: "useful"}
    assert store.feedback("p2") == {PAPER: "useful"}
    assert store.feedback("p3") == {}
    assert _rows(store, "SELECT at FROM feedback WHERE profile = 'p1' ORDER BY paper_id")[0] == (
        "2026-03-10T13:00:00.000000+00:00",
    )


def test_feedback_on_an_unknown_paper_is_an_error(store: Store):
    with pytest.raises(StoreError):
        store.set_feedback("2699.99999", "p1", "useful", AT)
