"""ingest.py: which days to ask for, and one refresh of the database."""

import logging
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fake_net import FakeEmbedder, FakeNet, install, paper_id
from hypothesis import given
from hypothesis import strategies as st

from delta_radar import ingest
from delta_radar.config import Config
from delta_radar.embed import MODEL_ID, EmbedError
from delta_radar.ingest import FetchReport, SeedReport, fetch_seeds, needs_fetch, refresh
from delta_radar.profile.model import Profile
from delta_radar.profile.seeds import read_seeds
from delta_radar.sources.base import SourceError
from delta_radar.store import FetchedDay, Store, StoreError

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)
TODAY = NOW.date()
DAY = date(2026, 12, 1)
END = datetime(2026, 12, 2, tzinfo=UTC)
CONFIG = Config(categories=("cs.LG", "cs.IR"))
HF_WARNING = (
    "Hugging Face Daily Papers did not answer, so its votes and code links are missing for now."
)


def _days(first_ago: int, last_ago: int = 0, today: date = TODAY) -> list[str]:
    """Newest first."""
    return [str(today - timedelta(days=ago)) for ago in range(last_ago, first_ago + 1)]


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeNet:
    return install(monkeypatch)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "delta.db") as opened:
        yield opened


def _dump(store: Store) -> list[str]:
    return list(store._db.iterdump())


@pytest.mark.parametrize(
    ("last", "trust_empty", "expected"),
    [
        (None, False, True),
        (FetchedDay(5, NOW - timedelta(hours=11)), False, False),
        (FetchedDay(0, NOW - timedelta(hours=11)), False, False),
        (FetchedDay(5, END + timedelta(days=1)), False, True),  # not settled
        (FetchedDay(5, END + timedelta(days=7)), False, False),  # settled
        (FetchedDay(0, END + timedelta(days=7)), False, True),  # an empty answer may be wrong
        (FetchedDay(0, END + timedelta(days=7)), True, False),
        (FetchedDay(5, NOW + timedelta(hours=1)), False, True),  # future is not trusted
        (FetchedDay(0, NOW + timedelta(hours=1)), False, True),
        (FetchedDay(0, NOW + timedelta(hours=1)), True, True),
    ],
)
def test_needs_fetch(last: FetchedDay | None, trust_empty: bool, expected: bool):
    assert needs_fetch(DAY, last, NOW, trust_empty=trust_empty) is expected


@given(
    after=st.timedeltas(min_value=timedelta(days=7), max_value=timedelta(days=400)),
    later=st.timedeltas(min_value=timedelta(), max_value=timedelta(days=36_500)),
    papers=st.integers(min_value=1, max_value=10_000),
)
def test_a_settled_day_is_never_asked_for_again(after: timedelta, later: timedelta, papers: int):
    fetched_at = END + after
    assert needs_fetch(DAY, FetchedDay(papers, fetched_at), fetched_at + later) is False


def test_a_day_fetched_with_a_clock_set_ahead_is_asked_for_once_more(store: Store, net: FakeNet):
    refresh(store, CONFIG, days=1, now=NOW)
    ahead = NOW + timedelta(days=30)
    for name, categories in (("arxiv", CONFIG.categories), ("hf_daily", ())):
        for day in (TODAY, TODAY - timedelta(days=1)):
            if categories:
                store.save_day([], source=name, day=day, categories=categories, at=ahead)
            else:
                store.save_signals([], source=name, day=day, at=ahead)
    net.requests.clear()

    refresh(store, CONFIG, days=1, now=NOW)
    refresh(store, CONFIG, days=1, now=NOW)

    assert net.asked() == _days(1)
    assert net.asked("huggingface.co") == _days(1)


def test_backfill_then_rerun_is_a_no_op(store: Store, net: FakeNet):
    report = refresh(store, CONFIG, days=30, now=NOW)

    assert report == FetchReport(days=30, new=31, updated=0, embedded=31, ready=31, warnings=())
    assert net.asked() == _days(30)
    assert net.asked("huggingface.co") == _days(30)
    assert store.count_to_embed(MODEL_ID) == 0
    assert store._db.execute("SELECT COUNT(*) FROM papers WHERE hf_upvotes = 7").fetchone() == (31,)

    before, sent = _dump(store), len(net.requests)
    again = refresh(store, CONFIG, days=30, now=NOW)

    assert again == FetchReport(days=30, new=0, updated=0, embedded=0, ready=31, warnings=())
    assert len(net.requests) == sent
    assert _dump(store) == before


def test_13_hours_later_only_unsettled_days_are_asked_for(store: Store, net: FakeNet):
    refresh(store, CONFIG, days=30, now=NOW)
    net.requests.clear()

    report = refresh(store, CONFIG, days=30, now=NOW + timedelta(hours=13))

    expected = ["2026-12-21", *_days(7)]  # 13 to 20 December have not settled
    assert net.asked() == expected
    assert net.asked("huggingface.co") == expected
    assert report.new == 1


def test_a_new_category_fetches_only_that_category(store: Store, net: FakeNet):
    refresh(store, CONFIG, days=1, now=NOW)
    net.requests.clear()

    refresh(store, Config(categories=("cs.LG", "cs.IR", "cs.CL")), days=1, now=NOW)

    queries = [
        r.url.params["search_query"] for r in net.requests if r.url.host == "export.arxiv.org"
    ]
    assert [q.split(" AND ")[0] for q in queries] == ["(cat:cs.CL)", "(cat:cs.CL)"]


def test_arxiv_failing_keeps_the_days_already_saved(store: Store, net: FakeNet):
    net.arxiv_down = {TODAY - timedelta(days=2)}

    with pytest.raises(SourceError, match="HTTP 403"):
        refresh(store, CONFIG, days=4, now=NOW)

    assert sorted({day for _, day in store.fetched_days("arxiv", DAY)}) == [
        TODAY - timedelta(days=1),
        TODAY,
    ]
    net.arxiv_down = set()
    net.requests.clear()
    refresh(store, CONFIG, days=4, now=NOW)
    assert net.asked() == _days(4, 2)


def test_hugging_face_failing_is_a_warning_and_is_asked_once(store: Store, net: FakeNet):
    net.hf_down = True

    report = refresh(store, CONFIG, days=3, now=NOW)

    assert report.warnings == (HF_WARNING,)
    assert report.new == report.embedded == 4
    assert net.asked("huggingface.co") == [str(TODAY)]
    assert store.fetched_days("hf_daily", DAY) == {}


def test_hf_daily_off_sends_nothing_to_hugging_face(store: Store, net: FakeNet):
    refresh(store, Config(hf_daily=False), days=3, now=NOW)

    assert {request.url.host for request in net.requests} == {"export.arxiv.org"}


def test_papers_are_prepared_in_batches_and_progress_is_reported(
    store: Store, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(ingest, "_BATCH", 3)
    seen: list[tuple[str, int, int]] = []

    report = refresh(store, CONFIG, days=6, now=NOW, progress=lambda *step: seen.append(step))

    assert report.embedded == 7
    assert FakeEmbedder.batches == [3, 3, 1]
    assert [s for s in seen if s[0] == "Fetching papers"][-1] == ("Fetching papers", 7, 7)
    assert [s for s in seen if s[0] == "Reading Hugging Face"][-1] == ("Reading Hugging Face", 7, 7)
    assert [s for s in seen if s[0] == "Preparing papers"][-1] == ("Preparing papers", 7, 7)


def test_the_download_is_announced_only_when_needed(
    store: Store,
    net: FakeNet,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    downloads: list[int] = []
    monkeypatch.setattr(ingest, "model_ready", lambda: False)
    monkeypatch.setattr(ingest, "download_model", lambda: downloads.append(1))

    with caplog.at_level(logging.WARNING):
        refresh(store, CONFIG, days=1, now=NOW)
        refresh(store, CONFIG, days=1, now=NOW)  # nothing to prepare: no model needed

    assert downloads == [1]
    assert caplog.messages == ["Downloading the matching model once (67 MB)."]


def test_a_failed_model_keeps_the_papers(
    store: Store, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    def broken() -> None:
        raise EmbedError("no model")

    monkeypatch.setattr(ingest, "Embedder", broken)

    with pytest.raises(EmbedError):
        refresh(store, CONFIG, days=1, now=NOW)

    assert store.count_papers(datetime(2026, 1, 1, tzinfo=UTC)) == 2


class _Plugin:
    name = "arxiv"
    rate_limit_seconds = 0.0

    def __init__(self, answer: object) -> None:
        self.answer = answer

    def fetch_new(self, since, until, categories):
        if isinstance(self.answer, Exception):
            raise self.answer
        yield self.answer

    def search(self, query, window, limit):
        yield from ()


@pytest.mark.parametrize(
    ("answer", "kind"),
    [(RuntimeError("/secret/path"), "RuntimeError"), ({"id": paper_id(DAY)}, "TypeError")],
)
def test_a_broken_source_is_a_source_error(
    store: Store,
    net: FakeNet,
    monkeypatch: pytest.MonkeyPatch,
    answer: object,
    kind: str,
):
    monkeypatch.setattr(ingest, "load_source", lambda name: _Plugin(answer))

    with pytest.raises(SourceError) as error:
        refresh(store, CONFIG, days=1, now=NOW)

    assert str(error.value) == f'The source "arxiv" failed ({kind}).'
    assert error.value.__context__ is None


@pytest.mark.parametrize("fetched_at", ["not a time", "2026-12-01T00:00:00"])
def test_a_damaged_fetch_record_is_a_store_error(store: Store, fetched_at: str):
    store._db.execute(
        "INSERT INTO fetched_days VALUES ('arxiv', 'cs.LG', '2026-12-01', 1, ?)", (fetched_at,)
    )

    with pytest.raises(StoreError):
        store.fetched_days("arxiv", DAY)


# --- seed papers ---

SEED_WARNING = "The seed papers could not be looked up. They are tried again with the next fetch."


def _missing(found: str) -> str:
    return f"arXiv has no paper {found}. Check the seeds in .delta/profile.yaml."


def _id_lists(net: FakeNet) -> list[str]:
    return [r.url.params["id_list"] for r in net.requests if "id_list" in r.url.params]


def test_seeds_are_saved_and_asked_for_only_once(store: Store, net: FakeNet):
    report = fetch_seeds(store, ["2106.09685", "1706.03762"], now=NOW)

    assert report == SeedReport(found=2, missing=())
    assert set(store.papers_by_id(["2106.09685", "1706.03762"])) == {"2106.09685", "1706.03762"}
    net.requests.clear()

    assert fetch_seeds(store, ["1706.03762", "2106.09685"], now=NOW) == report
    assert not net.requests


def test_only_the_seeds_the_store_lacks_are_asked_for(store: Store, net: FakeNet):
    fetch_seeds(store, ["2106.09685"], now=NOW)
    net.requests.clear()
    net.unknown = {"2106.99999"}

    report = fetch_seeds(store, ["2106.09685", "2106.99999", "2106.99999"], now=NOW)

    assert report == SeedReport(found=1, missing=("2106.99999",))
    assert _id_lists(net) == ["2106.99999"]


def test_refresh_gives_seeds_their_vectors(store: Store, net: FakeNet):
    report = refresh(store, CONFIG, days=1, now=NOW, seeds=["2106.09685"])

    assert (report.embedded, report.ready, report.warnings) == (3, 2, ())
    assert store.count_to_embed(MODEL_ID) == 0


def test_refresh_without_seeds_sends_no_id_list(store: Store, net: FakeNet):
    refresh(store, CONFIG, days=1, now=NOW)
    assert _id_lists(net) == []


def test_refresh_names_the_first_five_missing_seeds(store: Store, net: FakeNet):
    wanted = [f"2106.9999{n}" for n in range(7)]
    net.unknown = set(wanted)

    report = refresh(store, CONFIG, days=1, now=NOW, seeds=wanted)

    assert report.warnings == tuple(map(_missing, wanted[:5]))


def test_a_failed_seed_lookup_is_a_warning(store: Store, net: FakeNet):
    net.ids_down = True

    report = refresh(store, CONFIG, days=1, now=NOW, seeds=["2106.09685"])

    assert report.warnings == (SEED_WARNING,)
    assert report.new == report.embedded == 2


def test_an_old_seed_with_a_subject_class_is_found_under_arxivs_name(
    store: Store, net: FakeNet, tmp_path: Path
):
    profile = Profile(name="demo", seeds=("math.GT/0309136",))
    wanted = read_seeds(tmp_path, profile).ids

    report = fetch_seeds(store, wanted, now=NOW)

    assert report == SeedReport(found=1, missing=())
    assert _id_lists(net) == ["math/0309136"]  # FakeNet answers math/0309136v1
    assert set(store.papers_by_id(wanted)) == {"math/0309136"}
    net.requests.clear()
    assert fetch_seeds(store, wanted, now=NOW) == report
    assert not net.requests


def test_the_embedder_is_loaded_without_a_download_when_the_model_is_there(net: FakeNet):
    assert isinstance(ingest.load_embedder(download=False), FakeEmbedder)


def test_a_missing_model_is_not_downloaded_without_permission(
    store: Store, net: FakeNet, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    refresh(store, CONFIG, days=1, now=NOW)
    store._db.execute("DELETE FROM embeddings")
    downloads: list[int] = []
    monkeypatch.setattr(ingest, "model_ready", lambda: False)
    monkeypatch.setattr(ingest, "download_model", lambda: downloads.append(1))
    steps: list[tuple[str, int, int]] = []

    assert ingest.load_embedder(download=False) is None
    assert ingest.prepare(store, lambda *step: steps.append(step), download=False) == 0
    assert (downloads, steps, caplog.messages) == ([], [], [])

    with caplog.at_level(logging.WARNING):
        assert ingest.prepare(store, lambda *step: None) == 2
    assert downloads == [1]
    assert caplog.messages == ["Downloading the matching model once (67 MB)."]
