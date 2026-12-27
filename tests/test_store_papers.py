from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar import store as store_module
from delta_radar.sources.base import Paper, PaperSignal
from delta_radar.store import (
    MIGRATIONS,
    FetchedDay,
    PaperText,
    SaveCounts,
    Store,
    StoreError,
    WindowPaper,
)

AT = datetime(2026, 3, 10, 12, tzinfo=UTC)
LATER = AT + timedelta(hours=13)
DAY = date(2026, 3, 9)
LINK = "https://github.com/a/b"
MODEL = "model-1"


def _paper(paper_id: str = "2603.00001", **changes: Any) -> Paper:
    fields: dict[str, Any] = {
        "id": paper_id,
        "version": 2,
        "source": "arxiv",
        "title": "A title",
        "abstract": "An abstract",
        "authors": ("Ada Lovelace", "Émile"),
        "categories": ("cs.IR",),
        "published": datetime(2026, 3, 9, 8, tzinfo=UTC),
    }
    return Paper(**(fields | changes))


def _rows(store: Store, sql: str) -> list[tuple[Any, ...]]:
    return store._db.execute(sql).fetchall()


def _dump(store: Store) -> list[str]:
    return list(store._db.iterdump())


def _embed(store: Store, *paper_ids: str) -> None:
    texts = [t for t in store.papers_to_embed(MODEL, 100) if t.paper_id in paper_ids]
    store.save_embeddings(MODEL, [(text, b"vector") for text in texts])


@pytest.fixture
def store(tmp_path: Path):
    with Store(tmp_path / "delta.db") as opened:
        yield opened


def test_a_new_paper_is_inserted(store: Store):
    paper = _paper(code_url=LINK, published=datetime(2026, 3, 9, 8, tzinfo=timezone.max))

    assert store.save_papers([paper], at=AT) == SaveCounts(new=1, updated=0)

    assert _rows(store, "SELECT * FROM papers") == [
        (
            "2603.00001",
            2,
            "arxiv",
            "A title",
            "An abstract",
            '["Ada Lovelace", "Émile"]',
            '["cs.IR"]',
            "2026-03-08T08:01:00.000000+00:00",
            LINK,
            "2026-03-10T12:00:00.000000+00:00",
            None,
            "",
            "",
            "2026-03-10T12:00:00.000000+00:00",
        )
    ]


def test_an_older_version_is_ignored(store: Store):
    store.save_papers([_paper(version=3)], at=AT)
    before = _dump(store)

    counts = store.save_papers([_paper(version=2, title="Old", code_url=LINK)], at=LATER)

    assert counts == SaveCounts(0, 0)
    assert _dump(store) == before


def test_the_same_paper_again_writes_nothing(store: Store):
    store.save_papers([_paper(code_url=LINK)], at=AT)
    changes = store._db.total_changes

    assert store.save_papers([_paper(code_url=LINK)], at=LATER) == SaveCounts(0, 0)

    assert store._db.total_changes == changes


@pytest.mark.parametrize(
    "change",
    [
        {"categories": ("cs.IR", "cs.LG")},
        {"authors": ("Ada Lovelace",)},
        {"title": "Another"},
        {"code_url": LINK},
        {"published": datetime(2026, 3, 1, tzinfo=UTC)},
        {"version": 3},
    ],
)
def test_a_changed_paper_is_updated(store: Store, change: dict[str, Any]):
    store.save_papers([_paper()], at=AT)

    assert store.save_papers([_paper(**change)], at=LATER) == SaveCounts(new=0, updated=1)

    assert _rows(store, "SELECT COUNT(*), fetched_at FROM papers") == [
        (1, "2026-03-11T01:00:00.000000+00:00")
    ]
    assert store.save_papers([_paper(**change)], at=LATER) == SaveCounts(0, 0)


@pytest.mark.parametrize("version", [2, 3])
def test_a_missing_code_link_never_removes_a_stored_one(store: Store, version: int):
    store.save_papers([_paper(code_url=LINK)], at=AT)

    counts = store.save_papers([_paper(version=version)], at=LATER)

    assert counts == SaveCounts(0, 1 if version == 3 else 0)
    assert _rows(store, "SELECT code_url FROM papers") == [(LINK,)]


def test_a_paper_returned_twice_counts_once(store: Store):
    assert store.save_papers(iter([_paper(), _paper()]), at=AT) == SaveCounts(1, 0)


_texts = st.sampled_from(["one", "two", "three"])
_contents = st.fixed_dictionaries(
    {"title": _texts, "abstract": _texts, "categories": st.lists(_texts, max_size=2).map(tuple)}
)


@given(data=st.data())
def test_any_order_of_versions_ends_with_the_highest(
    tmp_path_factory: pytest.TempPathFactory, data: st.DataObject
):
    # A version's content never changes on arXiv, so it is drawn once per version.
    # code_url is left out: a kept link makes the result depend on the order.
    versions: dict[int, dict[str, Any]] = data.draw(
        st.dictionaries(st.integers(1, 5), _contents, min_size=1)
    )
    papers = [_paper(version=number, **content) for number, content in versions.items()]
    saves = data.draw(st.permutations(papers + papers))
    highest = max(papers, key=lambda paper: paper.version)

    folder = tmp_path_factory.mktemp("order")
    with Store(folder / "any.db") as mixed, Store(folder / "one.db") as only:
        for paper in saves:
            mixed.save_papers([paper], at=AT)
        only.save_papers([highest], at=AT)

        assert _dump(mixed) == _dump(only)


def test_saving_a_day_writes_papers_and_one_row_per_category(store: Store):
    counts = store.save_day(
        [_paper(), _paper("2603.00002"), _paper()],
        source="arxiv",
        day=DAY,
        categories=["cs.IR", "cs.LG"],
        at=AT,
    )

    assert counts == SaveCounts(new=2, updated=0)
    assert store.fetched_days("arxiv", DAY) == {
        ("cs.IR", DAY): FetchedDay(papers=2, fetched_at=AT),
        ("cs.LG", DAY): FetchedDay(papers=2, fetched_at=AT),
    }


def test_saving_a_day_twice_changes_nothing(store: Store):
    def save() -> SaveCounts:
        return store.save_day(
            [_paper()], source="arxiv", day=DAY, categories=["cs.IR", "cs.IR"], at=AT
        )

    save()
    before = _dump(store)

    assert save() == SaveCounts(0, 0)
    assert _dump(store) == before


def test_a_later_fetch_of_a_day_replaces_its_row(store: Store):
    store.save_day([], source="arxiv", day=DAY, categories=["cs.IR"], at=AT)
    store.save_day([_paper()], source="arxiv", day=DAY, categories=["cs.IR"], at=LATER)

    assert store.fetched_days("arxiv", DAY) == {("cs.IR", DAY): FetchedDay(1, LATER)}


def test_fetched_days_are_filtered_by_source_and_first_day(store: Store):
    for source, day in [("arxiv", DAY), ("arxiv", DAY - timedelta(1)), ("other", DAY)]:
        store.save_day([], source=source, day=day, categories=["cs.IR"], at=AT)

    assert list(store.fetched_days("arxiv", DAY)) == [("cs.IR", DAY)]


@pytest.mark.parametrize("table", ["papers", "fetched_days"])
def test_a_failed_day_stores_neither_papers_nor_the_day(store: Store, table: str):
    store.save_papers([_paper("2603.00009")], at=AT)
    condition = "WHEN new.id = '2603.00002'" if table == "papers" else ""
    store._db.execute(
        f"CREATE TRIGGER boom BEFORE INSERT ON {table} {condition}"
        " BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    before = _dump(store)

    with pytest.raises(StoreError, match="boom"):
        store.save_day(
            [_paper(), _paper("2603.00002")],
            source="arxiv",
            day=DAY,
            categories=["cs.IR"],
            at=AT,
        )

    assert _dump(store) == before
    assert not store._db.in_transaction


def test_signals_set_votes_and_fill_only_an_empty_code_link(store: Store):
    store.save_papers([_paper(), _paper("2603.00002", code_url=LINK)], at=AT)
    other = "https://github.com/c/d"

    store.save_signals(
        [
            PaperSignal(paper_id="2603.00001", upvotes=7, code_url=other),
            PaperSignal(paper_id="2603.00002", upvotes=0, code_url=other),
            PaperSignal(paper_id="2603.99999", upvotes=3),
        ],
        source="hf_daily",
        day=DAY,
        at=AT,
    )

    assert _rows(store, "SELECT id, hf_upvotes, code_url FROM papers ORDER BY id") == [
        ("2603.00001", 7, other),
        ("2603.00002", 0, LINK),
    ]
    assert store.fetched_days("hf_daily", DAY) == {("*", DAY): FetchedDay(3, AT)}
    # A later arXiv answer without a link keeps the one from the signal.
    assert store.save_papers([_paper()], at=LATER) == SaveCounts(0, 0)


def test_a_comment_and_journal_reference_are_stored_and_updated(store: Store):
    store.save_papers([_paper(comment="Submitted to NeurIPS")], at=AT)
    sql = "SELECT comment, journal_ref FROM papers"

    changed = _paper(comment="Accepted at NeurIPS", journal_ref="Proc. 2026")
    assert store.save_papers([changed], at=LATER) == SaveCounts(0, 1)

    assert _rows(store, sql) == [("Accepted at NeurIPS", "Proc. 2026")]
    before = _dump(store)
    assert store.save_papers([changed], at=LATER + timedelta(days=1)) == SaveCounts(0, 0)
    assert _dump(store) == before


@pytest.mark.parametrize(("own", "expected"), [(None, "https://github.com/c/d"), (LINK, LINK)])
def test_a_signal_saved_before_its_paper_applies_when_it_arrives(
    store: Store, own: str | None, expected: str
):
    signal = PaperSignal(paper_id="2603.00001", upvotes=7, code_url="https://github.com/c/d")
    store.save_signals([signal], source="hf_daily", day=DAY, at=AT)

    store.save_papers([_paper(code_url=own), _paper("2603.00002")], at=LATER)

    assert _rows(store, "SELECT id, hf_upvotes, code_url FROM papers ORDER BY id") == [
        ("2603.00001", 7, expected),
        ("2603.00002", None, None),
    ]
    assert store.save_papers([_paper(code_url=own)], at=LATER) == SaveCounts(0, 0)


def test_the_newest_signal_for_a_missing_paper_is_the_one_kept(store: Store):
    for votes in (3, 9):
        signal = PaperSignal(paper_id="2603.00001", upvotes=votes)
        store.save_signals([signal], source="hf_daily", day=DAY, at=AT)

    store.save_papers([_paper()], at=LATER)

    assert _rows(store, "SELECT hf_upvotes, code_url FROM papers") == [(9, None)]


def test_first_seen_survives_an_update(store: Store):
    store.save_papers([_paper()], at=AT)

    store.save_papers([_paper(version=3)], at=LATER)

    assert _rows(store, "SELECT first_seen, fetched_at FROM papers") == [
        ("2026-03-10T12:00:00.000000+00:00", "2026-03-11T01:00:00.000000+00:00")
    ]


def test_a_changed_abstract_or_title_removes_the_vector(store: Store):
    store.save_papers([_paper(), _paper("2603.00002"), _paper("2603.00003")], at=AT)
    _embed(store, "2603.00001", "2603.00002", "2603.00003")

    store.save_papers(
        [
            _paper(abstract="New"),
            _paper("2603.00002", version=3, title="New"),
            _paper("2603.00003", version=3, categories=("cs.LG",)),
        ],
        at=LATER,
    )

    assert _rows(store, "SELECT paper_id FROM embeddings") == [("2603.00003",)]


@pytest.mark.parametrize("change", [{"abstract": "New"}, {"title": "New"}, {"version": 3}])
def test_a_vector_of_a_changed_paper_is_not_saved(store: Store, change: dict[str, Any]):
    store.save_papers([_paper()], at=AT)
    [text] = store.papers_to_embed(MODEL, 10)
    store.save_papers([_paper(**change)], at=LATER)

    store.save_embeddings(MODEL, [(text, b"stale")])

    assert store.count_to_embed(MODEL) == 1


def test_saving_a_vector_again_replaces_it(store: Store):
    store.save_papers([_paper()], at=AT)
    [text] = store.papers_to_embed(MODEL, 10)

    store.save_embeddings(MODEL, [(text, b"first")])
    store.save_embeddings(MODEL, [(text, b"second")])

    assert _rows(store, "SELECT * FROM embeddings") == [("2603.00001", MODEL, b"second")]


def test_papers_to_embed_are_newest_published_first(store: Store):
    store.save_papers(
        [
            _paper(f"2603.0000{day}", published=datetime(2026, 3, day, tzinfo=UTC))
            for day in (2, 3, 1)
        ],
        at=AT,
    )

    assert store.count_to_embed(MODEL) == 3
    assert store.papers_to_embed(MODEL, 2) == [
        PaperText("2603.00003", 2, "A title", "An abstract"),
        PaperText("2603.00002", 2, "A title", "An abstract"),
    ]
    _embed(store, "2603.00003")
    assert store.count_to_embed(MODEL) == 2
    assert store.count_to_embed("another-model") == 3
    assert [t.paper_id for t in store.papers_to_embed(MODEL, 10)] == ["2603.00002", "2603.00001"]


def test_papers_are_counted_by_published_time_in_any_zone(store: Store):
    store.save_papers([_paper()], at=AT)
    published = _paper().published.astimezone(timezone(timedelta(hours=5)))

    assert store.count_papers(published) == 1
    assert store.count_papers(published + timedelta(seconds=1)) == 0


def test_using_a_closed_store_is_a_store_error(tmp_path: Path):
    store = Store(tmp_path / "delta.db")
    store.close()

    calls = [
        lambda: store.save_papers([_paper()], at=AT),
        lambda: store.save_day([], source="arxiv", day=DAY, categories=["cs.IR"], at=AT),
        lambda: store.save_signals([], source="hf_daily", day=DAY, at=AT),
        lambda: store.fetched_days("arxiv", DAY),
        lambda: store.count_papers(AT),
        lambda: store.count_to_embed(MODEL),
        lambda: store.papers_to_embed(MODEL, 1),
        lambda: store.save_embeddings(MODEL, []),
    ]
    for call in calls:
        with pytest.raises(StoreError, match=r"delta\.db"):
            call()


def test_a_version_1_database_upgrades_and_keeps_its_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "delta.db"
    with monkeypatch.context() as patched:
        patched.setattr(store_module, "MIGRATIONS", MIGRATIONS[:1])
        with Store(path) as old:
            old._db.execute(
                "INSERT INTO papers (id, source, title, abstract, published, fetched_at)"
                " VALUES ('2512.01234', 'arxiv', 'T', 'A', '2026-01-01', '2026-01-02')"
            )
            old._db.execute(
                "INSERT INTO cards (paper_id, profile, json, written_by, created_at)"
                " VALUES ('2512.01234', 'p', '{}', 'key', '2026-01-02')"
            )
            old.log_usage(
                task="t", provider="p", model="m", in_tokens=1, out_tokens=1, cost_usd=None
            )

    with Store(path) as new:
        assert _rows(new, "PRAGMA user_version") == [(len(MIGRATIONS),)]
        assert _rows(new, "SELECT id, hf_upvotes FROM papers") == [("2512.01234", None)]
        assert _rows(new, "SELECT paper_id FROM cards") == [("2512.01234",)]
        assert _rows(new, "SELECT COUNT(*) FROM usage") == [(1,)]
        assert _rows(new, "SELECT name FROM sqlite_master WHERE name = 'papers_by_published'")


def test_a_version_2_database_upgrades_keeps_its_rows_and_asks_for_days_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "delta.db"
    with monkeypatch.context() as patched:
        patched.setattr(store_module, "MIGRATIONS", MIGRATIONS[:2])
        with Store(path) as old:
            old._db.execute(
                "INSERT INTO papers (id, source, title, abstract, published, fetched_at)"
                " VALUES ('2512.01234', 'arxiv', 'T', 'A', '2026-01-01', '2026-01-02')"
            )
            old._db.execute(
                "INSERT INTO embeddings VALUES ('2512.01234', ?, ?)", (MODEL, b"vector")
            )
            old._db.execute(
                "INSERT INTO runs (run_id, kind, run_mode, step, created_at)"
                " VALUES ('r', 'radar', 'basic', 'done', '2026-01-02')"
            )
            old._db.execute(
                "INSERT INTO fetched_days VALUES ('arxiv', 'cs.IR', '2026-03-09', 1, ?)",
                ("2026-03-10T12:00:00+00:00",),
            )

    with Store(path) as new:
        assert _rows(new, "PRAGMA user_version") == [(len(MIGRATIONS),)]
        assert _rows(new, "SELECT id, comment, journal_ref, first_seen FROM papers") == [
            ("2512.01234", "", "", "2026-01-02")
        ]
        assert _rows(new, "SELECT COUNT(*) FROM embeddings") == [(1,)]
        assert _rows(new, "SELECT run_id, params_json FROM runs") == [("r", "{}")]
        assert new.fetched_days("arxiv", DAY) == {}


def test_recent_texts_are_the_newest_first(store: Store):
    days = {"2603.00001": 7, "2603.00002": 9, "2603.00003": 8}
    papers = [
        _paper(paper_id, published=datetime(2026, 3, day, tzinfo=UTC))
        for paper_id, day in days.items()
    ]
    store.save_papers(papers, at=AT)
    since = datetime(2026, 3, 8, tzinfo=UTC)
    texts = store.recent_texts(since)
    assert [text.paper_id for text in texts] == ["2603.00002", "2603.00003"]
    assert texts[0] == PaperText("2603.00002", 2, "A title", "An abstract")
    assert [text.paper_id for text in store.recent_texts(since, limit=1)] == ["2603.00002"]


def test_papers_by_id_gives_only_the_stored_ones(store: Store):
    store.save_papers([_paper("2603.00001"), _paper("2603.00002")], at=AT)

    found = store.papers_by_id(["2603.00002", "2603.00009", "2603.00002"])

    assert found == {"2603.00002": PaperText("2603.00002", 2, "A title", "An abstract")}
    assert store.papers_by_id([]) == {}


def test_window_papers_are_newest_first_with_what_the_score_reads(store: Store):
    old = _paper("2603.00001", published=AT - timedelta(days=9))
    new = _paper(
        "2603.00002",
        published=AT - timedelta(days=1),
        comment="Accepted",
        journal_ref="J 1",
        code_url=LINK,
    )
    store.save_papers([old, new], at=AT)
    store.save_signals([PaperSignal(paper_id=new.id, upvotes=4)], source="hf", day=DAY, at=AT)

    found = store.window_papers(AT - timedelta(days=9))

    assert [paper.paper_id for paper in found] == [new.id, old.id]
    assert found[0] == WindowPaper(
        new.id,
        "A title",
        "An abstract",
        ("Ada Lovelace", "Émile"),
        "Accepted",
        "J 1",
        AT - timedelta(days=1),
        AT,
        LINK,
        4,
    )
    assert [p.paper_id for p in store.window_papers(AT - timedelta(days=2))] == [new.id]
    assert [p.paper_id for p in store.window_papers(AT - timedelta(days=9), limit=1)] == [new.id]


@pytest.mark.parametrize(
    "damage",
    [
        "authors = 'secret'",
        "authors = '3'",
        "authors = '[3]'",
        "published = 'secret'",
        "first_seen = ''",
        "first_seen = '2026-03-09T08:00:00'",
    ],
)
def test_a_damaged_paper_is_a_store_error_that_quotes_nothing(store: Store, damage: str):
    store.save_papers([_paper()], at=AT)
    store._db.execute(f"UPDATE papers SET {damage}")  # noqa: S608 (constants above)

    with pytest.raises(StoreError, match="damaged paper record") as caught:
        store.window_papers(AT - timedelta(days=30))

    assert "secret" not in str(caught.value)
    assert caught.value.__context__ is None


def test_vectors_of_one_model_for_the_asked_papers(store: Store):
    store.save_papers([_paper("2603.00001"), _paper("2603.00002")], at=AT)
    _embed(store, "2603.00001", "2603.00002")

    assert store.vectors(MODEL, ["2603.00001", "2603.00009"]) == {"2603.00001": b"vector"}
    assert store.vectors("other", ["2603.00001"]) == {}
    assert store.vectors(MODEL, []) == {}
