"""match/work.py: from a profile and the store to candidates."""

import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from delta_radar.config import MatchConfig
from delta_radar.embed import MODEL_ID, Embedder, to_blob
from delta_radar.match import work as work_module
from delta_radar.match.work import Window, build_work, find_candidates
from delta_radar.profile.build import ProfileTechnique, ProfileView, Seed
from delta_radar.sources.base import Paper
from delta_radar.store import PaperText, Store, WindowPaper
from delta_radar.taxonomy.loader import Taxonomy, Technique

NOW = datetime(2030, 1, 31, tzinfo=UTC)
START = NOW - timedelta(days=7)
LAST_RUN = NOW - timedelta(days=6)
WEIGHTS = MatchConfig()

TAXONOMY = Taxonomy([Technique(slug="reranking", name="reranking", group="g")])


def _technique(slug: str, weight: float) -> ProfileTechnique:
    return ProfileTechnique(slug=slug, name=slug, weight=weight, yours=False, why=())


def _view(**changes: Any) -> ProfileView:
    fields: dict[str, Any] = {
        "name": "my-project",
        "scanned_files": None,
        "scanned_at": None,
        "techniques": (_technique("reranking", 1.0),),
        "notes": "",
        "seeds": (),
        "trusted_authors": (),
        "trusted_venues": (),
        "warnings": (),
    }
    return ProfileView(**(fields | changes))


def _axis(index: int) -> np.ndarray:
    vector = np.zeros(384, np.float32)
    vector[index] = 1.0
    return vector


class FakeEmbedder(Embedder):
    def __init__(self) -> None:  # no model is loaded
        self.texts: list[str] = []

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        self.texts.extend(texts)
        return np.stack([_axis(0)] * len(texts)) if texts else np.empty((0, 384), np.float32)


@pytest.fixture
def store(tmp_path: Path):
    with Store(tmp_path / "delta.db") as opened:
        yield opened


def _add(
    store: Store,
    paper_id: str,
    *,
    title: str = "On reranking",
    days_ago: float = 1,
    seen: datetime = NOW,
    vector: np.ndarray | None = None,
) -> None:
    paper = Paper(
        id=paper_id,
        source="arxiv",
        title=title,
        abstract="An abstract.",
        published=NOW - timedelta(days=days_ago),
    )
    store.save_papers([paper], at=seen)
    if vector is not None:
        text = PaperText(paper_id, 1, title, "An abstract.")
        store.save_embeddings(MODEL_ID, [(text, to_blob(vector))])


def _find(
    store: Store, view: ProfileView | None = None, window: Window | None = None, **kwargs: Any
):
    work = build_work(
        view or _view(), store, kwargs.pop("embedder", None), **kwargs.pop("work", {})
    )
    return find_candidates(
        store,
        work,
        TAXONOMY,
        window or Window(START),
        excluded=kwargs.pop("excluded", ()),
        weights=WEIGHTS,
        now=NOW,
    )


def _ids(found: Any) -> set[str]:
    return {candidate.paper_id for candidate in found.candidates}


def _window_paper(days_ago: float, first_seen: datetime) -> WindowPaper:
    published = NOW - timedelta(days=days_ago)
    return WindowPaper("1", "t", "a", (), "", "", published, first_seen, None, None)


@pytest.mark.parametrize(
    ("days_ago", "first_seen", "held"),
    [
        (1, NOW - timedelta(days=30), True),  # new by date, however long ago it arrived
        (7, NOW - timedelta(days=30), True),  # published exactly at the start
        (9, NOW, True),  # late, and first seen after the last run
        (9, LAST_RUN, False),  # late, but seen at the last run
        (14, NOW, True),  # published exactly at late_start
        (15, NOW, False),  # too old even for a late paper
    ],
)
def test_what_a_window_holds(days_ago: float, first_seen: datetime, held: bool):
    window = Window(START, NOW - timedelta(days=14), LAST_RUN)

    assert window.holds(_window_paper(days_ago, first_seen)) is held


def test_a_window_without_late_papers_holds_only_new_ones():
    assert not Window(START).holds(_window_paper(9, NOW))


def test_late_arrivals_are_in_and_old_ones_seen_before_are_out(store: Store):
    _add(store, "2000.00001", days_ago=1)
    _add(store, "2000.00002", days_ago=9, seen=NOW)
    _add(store, "2000.00003", days_ago=9, seen=LAST_RUN - timedelta(days=1))

    found = _find(store, window=Window(START, START - timedelta(days=7), LAST_RUN))

    assert _ids(found) == {"2000.00001", "2000.00002"}
    assert found.considered == 2


def test_late_papers_older_than_thirty_days_are_loaded(store: Store):
    _add(store, "2000.00001", days_ago=33)
    start = NOW - timedelta(days=30)

    found = _find(store, window=Window(start, start - timedelta(days=7), LAST_RUN))

    assert _ids(found) == {"2000.00001"}


def test_excluded_papers_never_appear_and_dont_count(store: Store):
    _add(store, "2000.00001")
    _add(store, "2000.00002")

    found = _find(store, excluded={"2000.00002"})

    assert _ids(found) == {"2000.00001"}
    assert found.considered == 1


def test_a_paper_with_base_zero_is_considered_but_not_a_candidate(store: Store):
    _add(store, "2000.00001", title="Nothing in common")

    found = _find(store)

    assert found.considered == 1
    assert found.candidates == ()


def test_candidates_are_best_first(store: Store):
    _add(store, "2000.00001", title="Other", vector=_axis(0))
    _add(store, "2000.00002", vector=_axis(0))
    embedder = FakeEmbedder()

    found = _find(store, _view(notes="notes"), embedder=embedder)

    assert [c.paper_id for c in found.candidates] == ["2000.00002", "2000.00001"]


def test_an_empty_store(store: Store):
    found = _find(store)

    assert found.considered == 0
    assert found.candidates == ()


def test_idf_counts_the_last_thirty_days(store: Store, monkeypatch: pytest.MonkeyPatch):
    loaded: list[datetime] = []
    real = store.window_papers

    def spy(since: datetime, limit: int = 50_000):
        loaded.append(since)
        return real(since, limit)

    monkeypatch.setattr(store, "window_papers", spy)
    _find(store)
    _find(store, window=Window(NOW - timedelta(days=60)))

    assert loaded == [NOW - timedelta(days=30), NOW - timedelta(days=60)]


def test_idf_counts_papers_outside_the_window(store: Store, monkeypatch: pytest.MonkeyPatch):
    _add(store, "2000.00001", days_ago=20)
    _add(store, "2000.00002")
    counted: list[list[str]] = []
    real = work_module.read_mentions

    def spy(taxonomy: Taxonomy, papers: Sequence[WindowPaper]):
        counted.append(sorted(p.paper_id for p in papers))
        return real(taxonomy, papers)

    monkeypatch.setattr(work_module, "read_mentions", spy)

    assert _find(store).considered == 1
    assert counted == [["2000.00001", "2000.00002"]]


def test_the_work_text_has_the_ten_strongest_names_then_the_notes(store: Store):
    techniques = tuple(_technique(f"t{i:02}", i / 20) for i in range(12))
    embedder = FakeEmbedder()

    work = build_work(_view(techniques=techniques, notes="My notes."), store, embedder)

    names = ", ".join(f"t{i:02}" for i in range(11, 1, -1))
    assert embedder.texts == [f"{names}\nMy notes."]
    assert work.vector is not None
    assert work.techniques == techniques


def test_nothing_to_say_gives_no_vector(store: Store):
    embedder = FakeEmbedder()

    work = build_work(_view(techniques=()), store, embedder)

    assert work.vector is None
    assert work.seed_vectors.shape == (0, 384)
    assert embedder.texts == []


def test_trusted_names_come_from_the_view(store: Store):
    view = _view(trusted_authors=("Ada Lovelace",), trusted_venues=("NeurIPS",))

    work = build_work(view, store, None)

    assert work.trusted_authors == ("Ada Lovelace",)
    assert work.trusted_venues == ("NeurIPS",)


def test_without_an_embedder_seed_similarity_still_works(store: Store):
    _add(store, "2000.00009", title="The seed", days_ago=100, vector=_axis(3))
    _add(store, "2000.00001", title="Other", vector=_axis(3))
    view = _view(seeds=(Seed(id="2000.00009", title="The seed"),), notes="notes")

    work = build_work(view, store, None)
    found = _find(store, view, excluded={"2000.00009"})

    assert work.vector is None
    assert work.seed_titles == ("The seed",)
    [candidate] = found.candidates
    assert candidate.closest_seed == "The seed"
    assert candidate.parts.seeds == 1.0


def test_useful_papers_act_as_seeds(store: Store):
    _add(store, "2000.00008", title="Liked", vector=_axis(5))
    _add(store, "2000.00009", title="The seed", vector=_axis(3))
    view = _view(seeds=(Seed(id="2000.00009", title="The seed"),))

    work = build_work(view, store, None, useful=("2000.00008", "2000.00009"))

    assert work.seed_titles == ("The seed", "Liked")
    np.testing.assert_array_equal(work.seed_vectors, np.stack([_axis(3), _axis(5)]))


def test_a_seed_without_a_vector_is_left_out(store: Store):
    _add(store, "2000.00009", title="No vector")
    view = _view(
        seeds=(Seed(id="2000.00009", title="No vector"), Seed(id="2000.00007", title=None))
    )

    work = build_work(view, store, FakeEmbedder())

    assert work.seed_titles == ()
    assert work.seed_vectors.shape == (0, 384)


def test_the_first_fifty_seed_titles_are_embedded(store: Store):
    view = _view(techniques=(), seeds=tuple(Seed(id=None, title=f"T{i}") for i in range(60)))
    embedder = FakeEmbedder()

    work = build_work(view, store, embedder)
    without = build_work(view, store, None)

    assert work.seed_titles == tuple(f"T{i}" for i in range(50))
    assert embedder.texts == list(work.seed_titles)
    assert work.seed_vectors.shape == (50, 384)
    assert without.seed_titles == ()


@pytest.mark.slow
def test_a_large_window_is_quick(store: Store):
    slugs = [f"technique{i:02}" for i in range(25)]
    taxonomy = Taxonomy([Technique(slug=s, name=s, group="g") for s in slugs])
    random = np.random.default_rng(1)
    vectors = random.standard_normal((16_000, 384)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    words = " ".join(f"word{i}" for i in range(150))
    papers = [
        Paper(
            id=f"2001.{i:05}",
            source="arxiv",
            title=f"Paper {i} on {slugs[i % 25]}",
            abstract=f"{words} {slugs[(i * 7) % 25]}",
            published=NOW - timedelta(minutes=i),
        )
        for i in range(16_000)
    ]
    store.save_papers(papers, at=NOW)
    store.save_embeddings(
        MODEL_ID,
        [
            (PaperText(p.id, 1, p.title, p.abstract), to_blob(v))
            for p, v in zip(papers, vectors, strict=True)
        ],
    )
    view = _view(techniques=tuple(_technique(s, 0.5) for s in slugs), notes="notes")
    embedder = FakeEmbedder()

    started = time.perf_counter()
    work = build_work(view, store, embedder)
    found = find_candidates(
        store,
        work,
        taxonomy,
        Window(NOW - timedelta(days=30)),
        excluded=(),
        weights=WEIGHTS,
        now=NOW,
    )

    assert time.perf_counter() - started < 30
    assert found.considered == 16_000
    assert len(found.candidates) == 16_000
