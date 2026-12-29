from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from delta_radar import store as store_module
from delta_radar.sources.base import Paper
from delta_radar.store import MIGRATIONS, HistoryRow, Run, Shown, Store, StoreError

AT = datetime(2026, 3, 10, 12, tzinfo=UTC)
DAY = timedelta(days=1)
FIRST = "2603.00001"
SECOND = "2603.00002"
THIRD = "2603.00003"

TEXTS = {
    FIRST: ("Late-interaction rerankers", "We study reranking latency."),
    SECOND: ("Sparse attention", "A résumé of the Schrödinger bridge."),
    THIRD: ("Graph neural networks", "Message passing over molecules."),
}


def _paper(paper_id: str, title: str, abstract: str) -> Paper:
    return Paper(
        id=paper_id,
        version=1,
        source="arxiv",
        title=title,
        abstract=abstract,
        authors=(),
        categories=("cs.IR",),
        published=AT,
    )


def _save(
    store: Store,
    run_id: str,
    paper_id: str,
    *,
    why: str = "",
    profile: str = "p1",
    at: datetime = AT,
    ranked_by: str = "basic",
) -> None:
    run = Run(
        run_id=run_id,
        kind="radar",
        run_mode="basic",
        profile=profile,
        created_at=at,
        params={},
        shortlist=[],
        picks=[],
    )
    store.save_run(run, [Shown(paper_id, why, 0.5, ranked_by)])


def _save_papers(store: Store) -> None:
    store.save_papers([_paper(paper_id, *text) for paper_id, text in TEXTS.items()], at=AT)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "delta.db") as opened:
        _save_papers(opened)
        yield opened


def _ids(rows: list[HistoryRow]) -> list[str]:
    return [row.paper_id for row in rows]


@pytest.fixture
def three(store: Store) -> Store:
    _save(store, "r1", FIRST, why="Matches your quokka pipeline", at=AT)
    _save(store, "r2", SECOND, at=AT + DAY)
    _save(store, "r3", THIRD, profile="p2", at=AT + 2 * DAY)
    return store


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (["quokka"], FIRST),  # only in the why-line
        (["interaction"], FIRST),  # title
        (["molecules"], THIRD),  # abstract
        (["rera"], FIRST),  # a word start
        (["reranker"], FIRST),  # another form of the word
        (["resume", "schrodinger"], SECOND),  # without accents
        (["Schro\u0308dinger"], SECOND),  # a decomposed accent
        (["late-interaction_rerankers!"], FIRST),  # punctuation only splits
    ],
)
def test_a_paper_is_found_by_its_words(three: Store, words: list[str], expected: str):
    assert _ids(three.history(words=words)) == [expected]


def test_all_words_must_match(three: Store):
    assert three.history(words=["quokka", "molecules"]) == []
    assert three.history(words=["quokka molecules"]) == []


@pytest.mark.parametrize("words", [["quokka OR molecules"], ["quokka", "NOT", "molecules"]])
def test_words_are_never_query_syntax(three: Store, words: list[str]):
    assert three.history(words=words) == []


@pytest.mark.parametrize("words", [[""], ['"*():^-_'], [" ", "+"]])
def test_no_word_is_a_value_error(three: Store, words: list[str]):
    with pytest.raises(ValueError, match="word"):
        three.history(words=words)


def test_very_many_words_are_not_an_error(three: Store):
    assert three.history(words=["quokka"] * 5000) == three.history(words=["quokka"])


def test_a_row_holds_what_was_shown(three: Store):
    three.set_feedback(FIRST, "p1", "useful", AT)

    assert three.history(words=["quokka"]) == [
        HistoryRow(
            paper_id=FIRST,
            title="Late-interaction rerankers",
            profile="p1",
            mode="radar",
            set_name=None,
            why="Matches your quokka pipeline",
            score=0.5,
            shown_at=AT,
            ranked_by="basic",
            feedback="useful",
        )
    ]


def test_without_words_the_newest_is_first(three: Store):
    assert _ids(three.history()) == [THIRD, SECOND, FIRST]


def test_a_match_in_the_why_line_ranks_above_one_in_the_abstract(store: Store):
    _save(store, "r1", SECOND, why="about molecules", at=AT)
    _save(store, "r2", THIRD, at=AT + DAY)

    assert _ids(store.history(words=["molecules"])) == [SECOND, THIRD]


def test_one_row_per_paper_and_profile_the_newest(store: Store):
    _save(store, "r1", FIRST, why="old", at=AT)
    _save(store, "r2", FIRST, why="new", at=AT + DAY)
    _save(store, "r3", FIRST, why="other", profile="p2", at=AT)

    assert [(row.profile, row.why) for row in store.history()] == [("p1", "new"), ("p2", "other")]
    assert [row.profile for row in store.history(words=["rerankers"])] == ["p1", "p2"]


def test_the_limit_counts_rows_after_repeats_are_dropped(store: Store):
    _save(store, "r1", SECOND, at=AT)
    _save(store, "r2", FIRST, at=AT + DAY)
    _save(store, "r3", FIRST, at=AT + 2 * DAY)

    assert _ids(store.history(limit=2)) == [FIRST, SECOND]
    assert _ids(store.history(limit=1)) == [FIRST]


@pytest.mark.parametrize("words", [[], ["a"]])
def test_each_filter_and_two_together(three: Store, words: list[str]):
    three.set_feedback(FIRST, "p1", "useful", AT)
    three.set_feedback(SECOND, "p1", "skip", AT)
    three.set_feedback(THIRD, "p1", "useful", AT)  # not the profile it was shown in

    def found(**filters: object) -> set[str]:
        return set(_ids(three.history(words=words, **filters)))  # pyright: ignore[reportArgumentType]

    assert found(profile="p2") <= {THIRD}
    assert found(since=AT + DAY) <= {SECOND, THIRD}
    assert found(feedback="useful") <= {FIRST}
    assert found(feedback="skip") <= {SECOND}
    assert found(profile="p1", since=AT + DAY) <= {SECOND}
    assert found(feedback="useful", since=AT + DAY) == set()
    if words:  # only SECOND has a word that starts with "a"
        assert found(feedback="skip") == {SECOND}
        assert found(profile="p2") == set()
    else:
        assert found(profile="p2") == {THIRD}
        assert found(since=AT + DAY) == {SECOND, THIRD}
        assert found(feedback="useful") == {FIRST}
        assert found(feedback="skip") == {SECOND}
        assert found(profile="p1", since=AT + DAY) == {SECOND}


def test_shown_in_lists_refs_oldest_first(store: Store):
    _save(store, "r1", FIRST, profile="p2", at=AT)
    _save(store, "r2", FIRST, profile="p1", at=AT + DAY)
    _save(store, "r3", FIRST, profile="p2", at=AT + 2 * DAY)

    assert store.shown_in(FIRST) == ["p2", "p1"]
    assert store.shown_in(SECOND) == []


def test_rows_from_before_the_migration_are_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "delta.db"
    with monkeypatch.context() as patched:
        patched.setattr(store_module, "MIGRATIONS", MIGRATIONS[:3])
        with Store(path) as old:
            _save_papers(old)
            _save(old, "r1", FIRST, why="quokka")
            _save(old, "r2", SECOND)
            old._db.execute("UPDATE shown SET why = NULL WHERE paper_id = ?", (SECOND,))

    with Store(path) as new:
        assert _ids(new.history(words=["quokka"])) == [FIRST]
        assert [row.why for row in new.history(words=["attention"])] == [""]
        _save(new, "r3", THIRD, why="wombat")  # the trigger, after an upgrade
        assert _ids(new.history(words=["wombat"])) == [THIRD]


def test_a_python_without_full_text_search_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    broken = ("CREATE VIRTUAL TABLE t USING fts5_is_missing(x)",)
    monkeypatch.setattr(store_module, "MIGRATIONS", (*MIGRATIONS, broken))

    with pytest.raises(StoreError) as caught:
        Store(tmp_path / "delta.db")

    assert str(caught.value) == (
        "This Python's SQLite has no full-text search (FTS5)."
        " Install delta-radar with uv, which can bring its own Python."
    )
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE shown SET shown_at = 'PRIVATE'",
        "UPDATE shown SET why = CAST(x'50524956415445FF' AS TEXT)",
        "UPDATE feedback SET value = CAST(x'50524956415445FF' AS TEXT)",
    ],
)
def test_a_damaged_row_is_a_store_error_that_quotes_nothing(three: Store, damage: str):
    three.set_feedback(FIRST, "p1", "useful", AT)
    three._db.execute("PRAGMA ignore_check_constraints = ON")
    three._db.execute(damage)

    with pytest.raises(StoreError) as caught:
        three.history()

    assert "PRIVATE" not in str(caught.value)
    assert caught.value.__context__ is None


def test_a_damaged_profile_ref_is_quoted_by_no_error(three: Store):
    three._db.execute("UPDATE shown SET profile = CAST(x'50524956415445FF' AS TEXT)")

    with pytest.raises(StoreError) as caught:
        three.shown_in(FIRST)

    assert "PRIVATE" not in str(caught.value)
    assert caught.value.__context__ is None


_PIECES = st.sampled_from(
    [
        '"',
        "*",
        "(",
        ")",
        ":",
        "^",
        "+",
        "-",
        "_",
        " ",
        "AND",
        "OR",
        "NOT",
        "NEAR",
        "title",
        "é",
        "a",
    ]
)


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])  # reads only
@given(
    words=st.lists(
        st.one_of(
            st.text(st.characters(codec=None)),
            st.lists(_PIECES).map("".join),
        ),
        max_size=5,
    )
)
@example(words=["\ud800", "a\x00b"])
@example(words=['title : "a" *', "NEAR(a b)"])
def test_any_text_gives_rows_or_a_value_error(three: Store, words: list[str]):
    try:
        rows = three.history(words=words)
    except ValueError:
        return
    assert all(isinstance(row, HistoryRow) for row in rows)
