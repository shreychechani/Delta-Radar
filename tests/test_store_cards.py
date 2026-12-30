import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from delta_radar import store as store_module
from delta_radar.cards.model import Card, Claim
from delta_radar.cards.sentences import SPLITTER, Sentence
from delta_radar.sources.base import Paper
from delta_radar.store import (
    MIGRATIONS,
    ClaimRow,
    RunCost,
    Store,
    StoredPaper,
    StoredText,
    StoreError,
)

AT = datetime(2026, 3, 10, 12, tzinfo=UTC)
LATER = AT + timedelta(days=1)
FIRST = "2603.00001"

# Twelve, so that reading them back in text order would put s0.0.10 before s0.0.2.
SENTENCES = (
    *(Sentence(f"s0.0.{n}", "Abstract", f"Sentence {n}.", None, "Abstract") for n in range(1, 12)),
    Sentence("s1.1.1", "Setup", "We use one GPU.", "S1.SS1", "Experiments"),
)


def _paper(version: int = 1) -> Paper:
    return Paper(
        id=FIRST,
        version=version,
        source="arxiv",
        title="Late-interaction rerankers",
        abstract="We study reranking latency.",
        authors=("Ada Lovelace", "Kurt Gödel"),
        categories=("cs.IR",),
        published=AT,
        code_url="https://github.com/o/r",
    )


def _row(n: int, problem: str | None = None) -> ClaimRow:
    return ClaimRow(
        text=f"claim {n}",
        sid=f"s1.0.{n}",
        quote=f"quote {n}",
        section="Results",
        sentence=f"The sentence {n}.",
        anchor=None if n % 2 else f"S1.p{n}",
        problem=problem,
    )


def _claim(n: int, checked_by: str = "key") -> Claim:
    row = _row(n)
    return Claim.model_validate(
        {
            "text": row.text,
            "sid": row.sid,
            "section": row.section,
            "sentence": row.sentence,
            "anchor": row.anchor,
            "checked_by": checked_by,
        }
    )


def _card(*numbers: int, **changes: object) -> Card:
    ready = len(numbers) >= 2
    fields: dict[str, object] = {
        "paper_id": FIRST,
        "paper_version": 1,
        "state": "ready" if ready else "few_claims",
        "one_liner": "One line." if ready else "",
        "plain": "In plain words." if ready else "",
        "what_to_try": ("Try it.",) if ready else (),
        "read_first": ("Section 3.",) if ready else (),
        "claims": tuple(_claim(n) for n in numbers) if ready else (),
        "written": 3,
        "model": "m",
        "made_at": AT,
    }
    return Card.model_validate(fields | changes)


def _save(store: Store, *rows: ClaimRow, card: Card | None = None, profile: str = "p1") -> None:
    store.save_card(card or _card(1, 2), rows, profile=profile, written_by="key")


def _rows(store: Store, sql: str) -> list[tuple]:
    return store._db.execute(sql).fetchall()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "delta.db") as opened:
        opened.save_papers([_paper()], at=AT)
        yield opened


def test_a_paper_is_read_back(store: Store):
    assert store.paper(FIRST) == StoredPaper(
        paper_id=FIRST,
        version=1,
        source="arxiv",
        title="Late-interaction rerankers",
        abstract="We study reranking latency.",
        authors=("Ada Lovelace", "Kurt Gödel"),
        published=AT,
        code_url="https://github.com/o/r",
    )
    assert store.paper("2603.99999") is None


def test_a_text_is_read_back_in_the_order_saved(store: Store):
    store.save_text(FIRST, 1, "html", SENTENCES, at=AT)

    assert store.text(FIRST) == StoredText(1, "html", SPLITTER, AT, SENTENCES)


def test_saving_a_text_again_replaces_it(store: Store):
    store.save_text(FIRST, 1, "html", SENTENCES, at=AT)
    store.save_text(FIRST, 1, "none", (), at=LATER)

    assert store.text(FIRST) == StoredText(1, "none", SPLITTER, LATER, ())
    assert _rows(store, "SELECT * FROM sentences") == []


def test_no_text_is_none(store: Store):
    assert store.text(FIRST) is None


def test_a_text_for_an_unknown_paper_is_a_store_error(store: Store):
    with pytest.raises(StoreError):
        store.save_text("2603.99999", 1, "html", SENTENCES, at=AT)


@pytest.mark.parametrize("writer", ["key", "agent"])
def test_a_card_is_read_back(store: Store, writer: str):
    card = _card(1, 2, claims=(_claim(1, writer), _claim(2, writer)))
    rows = [_row(1), _row(3, "quote_missing"), _row(2)]

    store.save_card(card, rows, profile="p1", written_by=writer)  # pyright: ignore[reportArgumentType]

    assert store.card(FIRST, "p1") == card
    assert store.card(FIRST, "p2") is None
    assert store.card("2603.99999", "p1") is None


def test_a_few_claims_card_is_read_back_and_keeps_the_dropped_claims(store: Store):
    card = _card()

    _save(store, _row(1), _row(2, "not_supported"), card=card)

    assert store.card(FIRST, "p1") == _card()
    assert _rows(store, "SELECT idx, verified, reason, verified_by FROM claims ORDER BY idx") == [
        (0, 1, None, "key"),
        (1, 0, "not_supported", None),
    ]


@pytest.mark.parametrize("problem", ["", "quote_missing", "not_supported", "anything"])
def test_an_unchecked_claim_never_comes_back(store: Store, problem: str):
    _save(store, _row(1), _row(2), _row(3, problem))

    card = store.card(FIRST, "p1")

    assert card is not None
    assert [claim.text for claim in card.claims] == ["claim 1", "claim 2"]


def test_a_claim_without_its_sentence_never_comes_back(store: Store):
    _save(store, _row(1), _row(2), _row(3)._replace(sentence=""))

    card = store.card(FIRST, "p1")

    assert card is not None
    assert [claim.text for claim in card.claims] == ["claim 1", "claim 2"]


@pytest.mark.parametrize(
    "edit",
    [
        "UPDATE claims SET verified = 0 WHERE idx = 1",
        "UPDATE claims SET sentence = '' WHERE idx = 1",
        "DELETE FROM claims WHERE idx = 1",
    ],
)
def test_a_ready_card_with_one_checked_claim_reads_as_few_claims(store: Store, edit: str):
    _save(store, _row(1), _row(2))
    store._db.execute(edit)

    assert store.card(FIRST, "p1") == _card()


def test_a_card_stored_as_few_claims_shows_nothing(store: Store):
    _save(store, _row(1), _row(2))
    store._db.execute("UPDATE cards SET json = json_set(json, '$.state', 'few_claims')")

    assert store.card(FIRST, "p1") == _card()


def test_the_card_row_holds_no_claim(store: Store):
    _save(store, _row(1), _row(2))

    [(stored,)] = _rows(store, "SELECT json FROM cards")
    assert "claim 1" not in stored


def test_the_newest_card_wins(store: Store):
    newer = _card(3, 4, made_at=LATER, claims=(_claim(3, "agent"), _claim(4, "agent")))
    store.save_card(newer, [_row(3), _row(4)], profile="p1", written_by="agent")
    _save(store, _row(1), _row(2))

    assert store.card(FIRST, "p1") == newer


def test_replacing_a_card_leaves_no_old_claim(store: Store):
    _save(store, _row(1), _row(2), _row(3))
    card = _card(4, 5, made_at=LATER)

    _save(store, _row(4), _row(5), card=card)

    assert store.card(FIRST, "p1") == card
    assert _rows(store, "SELECT COUNT(*) FROM cards") == [(1,)]
    assert _rows(store, "SELECT text FROM claims ORDER BY idx") == [("claim 4",), ("claim 5",)]


def test_a_failed_replace_keeps_the_earlier_card(store: Store):
    _save(store, _row(1), _row(2))

    with pytest.raises(StoreError):
        _save(store, _row(4)._replace(text=None))  # pyright: ignore[reportArgumentType]

    assert store.card(FIRST, "p1") == _card(1, 2)


@pytest.mark.parametrize(
    "edit",
    [
        "UPDATE cards SET json = 'quokka words'",
        "UPDATE cards SET json = '[]'",
        "UPDATE claims SET text = CAST(x'ff71756f6b6b61' AS TEXT)",
        "UPDATE cards SET paper_version = 'quokka words'",
    ],
)
def test_a_damaged_card_is_a_store_error_that_quotes_nothing(store: Store, edit: str):
    _save(store, _row(1), _row(2))
    store._db.execute(edit)

    with pytest.raises(StoreError) as caught:
        store.card(FIRST, "p1")

    assert "quokka" not in str(caught.value)
    assert caught.value.__context__ is None


def _read_both(store: Store) -> None:
    store.paper(FIRST)
    store.text(FIRST)


@pytest.mark.parametrize(
    "edit",
    [
        "UPDATE papers SET authors = 'quokka words'",
        "UPDATE papers SET title = CAST(x'ff71756f6b6b61' AS TEXT)",
        "UPDATE papers SET published = '2026-01-01'",
        "UPDATE sentences SET text = CAST(x'ff71756f6b6b61' AS TEXT)",
        "UPDATE full_texts SET fetched_at = 'quokka words'",
    ],
)
def test_a_damaged_paper_or_text_is_a_store_error_that_quotes_nothing(store: Store, edit: str):
    store.save_text(FIRST, 1, "html", SENTENCES, at=AT)
    store._db.execute(edit)

    with pytest.raises(StoreError) as caught:
        _read_both(store)

    assert "quokka" not in str(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    "changes",
    [
        {"claims": (_claim(1),)},
        {"claims": ()},
        {"state": "few_claims"},
        {"state": "few_claims", "claims": (), "one_liner": "", "plain": "", "what_to_try": ()},
        {"state": "few_claims", "claims": (), "one_liner": "", "plain": "", "read_first": ()},
        {"state": "few_claims", "claims": (), "plain": "", "what_to_try": (), "read_first": ()},
        {"state": "few_claims", "claims": (), "one_liner": "", "what_to_try": (), "read_first": ()},
    ],
)
def test_the_card_model_refuses_the_wrong_shapes(changes: dict[str, object]):
    with pytest.raises(ValidationError) as caught:
        _card(1, 2, **changes)

    assert "In plain words." not in str(caught.value)


def test_a_new_version_drops_the_text_and_keeps_the_card(store: Store):
    store.save_text(FIRST, 1, "html", SENTENCES, at=AT)
    _save(store, _row(1), _row(2))

    store.save_papers([_paper(version=2)], at=LATER)

    assert store.text(FIRST) is None
    assert _rows(store, "SELECT * FROM sentences") == []
    assert store.card(FIRST, "p1") == _card(1, 2)


def test_the_same_version_keeps_the_text(store: Store):
    store.save_text(FIRST, 1, "html", SENTENCES, at=AT)

    store.save_papers([_paper().model_copy(update={"title": "Another title"})], at=LATER)

    assert store.text(FIRST) is not None


def test_run_cost(store: Store):
    for run_id, cost in (("r1", 0.25), ("r1", None), ("r1", 0.5), ("r2", 1.0)):
        store.log_usage(
            task="card",
            provider="anthropic",
            model="m",
            in_tokens=1,
            out_tokens=1,
            cost_usd=cost,
            run_id=run_id,
        )

    assert store.run_cost("r1") == RunCost(calls=3, usd=0.75, unpriced_calls=1)
    assert store.run_cost("r9") == RunCost(calls=0, usd=0.0, unpriced_calls=0)


def test_a_version_4_database_upgrades_and_keeps_its_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "delta.db"
    with monkeypatch.context() as patched:
        patched.setattr(store_module, "MIGRATIONS", MIGRATIONS[:4])
        with Store(path) as old:
            old.save_day([], source="arxiv", day=AT.date(), categories=["cs.IR"], at=AT)
    db = sqlite3.connect(path)
    with db:
        db.execute(
            "INSERT INTO papers (id, source, title, abstract, published, fetched_at)"
            " VALUES (?, 'arxiv', 'T', 'A', ?, ?)",
            (FIRST, AT.isoformat(), AT.isoformat()),
        )
        db.execute("INSERT INTO sentences VALUES (?, 's0.0.1', 'Abstract', 'Old.')", (FIRST,))
        db.execute(
            "INSERT INTO cards (paper_id, profile, json, written_by, created_at)"
            " VALUES (?, 'p1', '{}', 'key', ?)",
            (FIRST, AT.isoformat()),
        )
        db.execute(
            "INSERT INTO claims (card_id, idx, text, sid, quote, verified, verified_by)"
            " VALUES (1, 0, 'claim', 's0.0.1', 'Old.', 1, 'key')"
        )
    db.close()

    with Store(path) as new:
        assert _rows(new, "PRAGMA user_version") == [(5,)]
        assert _rows(new, "SELECT text, anchor, top FROM sentences") == [("Old.", None, "")]
        assert _rows(new, "SELECT paper_version FROM cards") == [(1,)]
        assert _rows(new, "SELECT text, sentence, section, anchor FROM claims") == [
            ("claim", "", "", None)
        ]
        assert new.paper(FIRST) is not None
        assert new.text(FIRST) is None
