"""match/candidates.py: the local score."""

import math
from collections import Counter
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar.config import MatchConfig
from delta_radar.match.candidates import (
    SEED_RANGE,
    WORK_RANGE,
    Candidate,
    Mentioned,
    Work,
    read_mentions,
    reason,
    score_papers,
)
from delta_radar.profile.build import ProfileTechnique
from delta_radar.store import WindowPaper
from delta_radar.taxonomy.loader import Taxonomy, Technique

NOW = datetime(2030, 1, 31, tzinfo=UTC)
OLD = NOW - timedelta(days=100)  # no recency boost
DIM = 384


def paper(
    paper_id: str = "1",
    *,
    title: str = "A title",
    abstract: str = "An abstract.",
    authors: tuple[str, ...] = (),
    comment: str = "",
    journal_ref: str = "",
    published: datetime = OLD,
    code_url: str | None = None,
    upvotes: int | None = None,
) -> WindowPaper:
    return WindowPaper(
        paper_id,
        title,
        abstract,
        authors,
        comment,
        journal_ref,
        published,
        published,
        code_url,
        upvotes,
    )


def technique(slug: str, weight: float = 1.0) -> ProfileTechnique:
    return ProfileTechnique(slug=slug, name=slug.title(), weight=weight, yours=False, why=())


def unit(cosine: float, axis: int = 1) -> np.ndarray:
    """A unit vector whose cosine with the first axis is the one given."""
    vector = np.zeros(DIM, np.float32)
    vector[0] = cosine
    vector[axis] = math.sqrt(max(0.0, 1 - cosine * cosine))
    return vector


AXIS = unit(1.0)


def work(
    *slugs: str | ProfileTechnique,
    vector: np.ndarray | None = None,
    seeds: tuple[np.ndarray, ...] = (),
    seed_titles: tuple[str, ...] | None = None,
    authors: tuple[str, ...] = (),
    venues: tuple[str, ...] = (),
) -> Work:
    return Work(
        techniques=tuple(technique(s) if isinstance(s, str) else s for s in slugs),
        vector=vector,
        seed_vectors=np.array(seeds, np.float32).reshape(len(seeds), DIM),
        seed_titles=seed_titles or tuple(f"Seed {i}" for i in range(len(seeds))),
        trusted_authors=authors,
        trusted_venues=venues,
    )


def mentioned(*slugs: str, title: tuple[str, ...] = (), **counts: int) -> Mentioned:
    return Mentioned(Counter({**dict.fromkeys(slugs, 1), **counts}), frozenset(title))


def score(
    one: WindowPaper,
    profile: Work,
    *,
    seen: Mentioned | None = None,
    vector: np.ndarray | None = None,
    idf: dict[str, float] | None = None,
    weights: MatchConfig | None = None,
) -> Candidate:
    vector = np.zeros(DIM, np.float32) if vector is None else vector
    (found,) = score_papers(
        [one],
        vector.reshape(1, DIM),
        mentions={one.paper_id: seen or mentioned()},
        idf=idf or {},
        work=profile,
        weights=weights or MatchConfig(),
        now=NOW,
    )
    return found


# --- mentions ---


def test_read_mentions_counts_papers_and_titles():
    taxonomy = Taxonomy(
        [
            Technique(slug="reranking", name="reranking", group="g"),
            Technique(slug="distillation", name="distillation", group="g"),
        ]
    )
    counts, seen = read_mentions(
        taxonomy,
        [
            paper("a", title="Reranking", abstract="Reranking and distillation."),
            paper("b", title="Other", abstract="distillation"),
            paper("c"),
        ],
    )
    assert counts.total == 3
    assert counts.by_slug == {"reranking": 1, "distillation": 2}
    assert seen["a"] == Mentioned(Counter(reranking=2, distillation=1), frozenset({"reranking"}))
    assert seen["c"] == Mentioned(Counter(), frozenset())


def test_a_phrase_does_not_span_title_and_abstract():
    taxonomy = Taxonomy([Technique(slug="dense-retrieval", name="dense retrieval", group="g")])
    counts, _ = read_mentions(taxonomy, [paper(title="Dense", abstract="retrieval")])
    assert not counts.by_slug


# --- techniques ---


def test_title_or_two_mentions_beat_a_single_mention():
    profile = work("a", "b", "c")
    once = score(paper(), profile, seen=mentioned("a"))
    twice = score(paper(), profile, seen=mentioned(a=2))
    titled = score(paper(), profile, seen=mentioned("a", title=("a",)))
    assert once.parts.techniques == pytest.approx(0.6 / 3)
    assert twice.parts.techniques == titled.parts.techniques == pytest.approx(1 / 3)


def test_one_technique_profile_does_not_give_a_full_score_for_one_match():
    assert score(paper(), work("a"), seen=mentioned(a=2)).parts.techniques == 0.5


def test_a_rare_technique_beats_a_common_one():
    profile = work("a", "b", "c", "d")
    idf = {"a": 0.9, "b": 0.2, "c": 0.5, "d": 0.5}
    rare = score(paper(), profile, seen=mentioned("a"), idf=idf)
    common = score(paper(), profile, seen=mentioned("b"), idf=idf)
    assert rare.base > common.base


def test_techniques_part_is_at_most_one():
    profile = work(*"abcdef")
    full = score(paper(), profile, seen=Mentioned(Counter(dict.fromkeys("abcdef", 2)), frozenset()))
    assert full.parts.techniques == 1.0


def test_zero_divisor_gives_zero():
    found = score(paper(), work("a"), seen=mentioned("a"), idf={"a": 0.0})
    assert found.parts.techniques == 0.0
    assert found.matched == ()


def test_matched_is_strongest_first_and_at_most_four():
    profile = work(
        *(technique(s, w) for s, w in zip("abcde", (0.3, 0.9, 0.5, 0.7, 0.4), strict=True))
    )
    found = score(paper(), profile, seen=mentioned(*"abcde"))
    assert found.matched == ("B", "D", "C", "E")


# --- the parts a profile has ---


def test_only_techniques():
    found = score(paper(), work("a"), seen=mentioned(a=2), vector=AXIS)
    assert found.parts.work is None
    assert found.parts.seeds is None
    assert found.base == found.parts.techniques == 0.5


def test_only_notes():
    low, high = WORK_RANGE
    found = score(paper(), work(vector=AXIS), vector=unit((low + high) / 2))
    assert found.parts.techniques is None
    assert found.parts.seeds is None
    assert found.base == found.parts.work == pytest.approx(0.5, abs=1e-5)


def test_only_seeds_takes_the_closest():
    low, high = SEED_RANGE
    profile = work(seeds=(unit(0.0), AXIS), seed_titles=("Far", "Near"))
    found = score(paper(), profile, vector=unit((low + high) / 2))
    assert found.parts.techniques is None
    assert found.parts.work is None
    assert found.base == found.parts.seeds == pytest.approx(0.5, abs=1e-5)
    assert found.closest_seed == "Near"


def test_cosines_are_clipped_to_the_range():
    assert score(paper(), work(vector=AXIS), vector=AXIS).parts.work == 1.0
    assert score(paper(), work(vector=AXIS), vector=unit(0.1)).parts.work == 0.0


def test_a_paper_without_a_vector_counts_as_cosine_zero():
    found = score(paper(), work(vector=AXIS, seeds=(AXIS,)))
    assert (found.parts.work, found.parts.seeds, found.base) == (0.0, 0.0, 0.0)
    assert found.closest_seed is None


def test_a_broken_vector_counts_as_cosine_zero():
    broken = np.full(DIM, np.nan, np.float32)
    found = score(paper(), work(vector=AXIS, seeds=(AXIS,)), vector=broken)
    assert (found.parts.work, found.parts.seeds, found.score) == (0.0, 0.0, 0.0)


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_one_bad_value_breaks_the_whole_vector(bad: float):
    broken = AXIS.copy()
    broken[-1] = bad
    found = score(paper(), work(vector=AXIS, seeds=(AXIS,)), vector=broken)
    assert (found.parts.work, found.parts.seeds, found.score) == (0.0, 0.0, 0.0)


def test_base_is_the_weighted_mean_of_the_parts_present():
    found = score(paper(), work("a", vector=AXIS), seen=mentioned(a=2), vector=AXIS)
    assert found.base == pytest.approx((0.45 * 0.5 + 0.30 * 1.0) / 0.75)


def test_nothing_to_compare_or_no_weight_gives_base_zero():
    assert score(paper(), work(), vector=AXIS).base == 0.0
    weights = MatchConfig(techniques=0, work=0, seeds=1)
    assert score(paper(), work("a"), seen=mentioned(a=2), weights=weights).base == 0.0


# --- boosts ---


def test_every_boost_and_the_cap():
    profile = work(authors=("Ada Byron",), venues=("NeurIPS",))
    loaded = paper(
        authors=("Ada Byron",),
        comment="Accepted at NeurIPS",
        code_url="https://example.org/code",
        upvotes=10_000,
        published=NOW,
    )
    found = score(loaded, profile)
    assert found.base == 0.0
    assert found.score == pytest.approx(0.15)
    assert found.trusted == ("author", "venue")


def test_votes_and_recency_scale():
    nothing = MatchConfig(code=0, votes=0.04, recency=0.02)
    votes = score(paper(upvotes=10), work(), weights=nothing).score
    assert votes == pytest.approx(0.04 * math.log1p(10) / math.log1p(100))
    assert score(paper(upvotes=0), work()).score == 0.0
    assert score(paper(upvotes=None), work()).score == 0.0
    recent = score(paper(published=NOW - timedelta(days=15)), work()).score
    assert recent == pytest.approx(0.01)
    assert score(paper(published=NOW + timedelta(days=5)), work()).score == pytest.approx(0.02)


# --- trusted names ---


@pytest.mark.parametrize(
    ("trusted", "author", "matches"),
    [
        ("José García", "Garcia, Jose", True),
        ("José García", "J. Garcia", False),
        ("J. Garcia", "Jose Garcia", False),
        ("DeepSeek-AI", "DeepSeek-AI", True),
        ("deepseek ai", "DeepSeek-AI", True),
        ("Ada Byron", "Ada King Byron", True),
        ("Ada Byron", "Ada Lovelace", False),
        ("Byron", "Ada Byron", False),
        ("Byron", "byron", True),
        ("--", "--", False),
    ],
)
def test_trusted_author(trusted, author, matches):
    found = score(paper(authors=("Someone Else", author)), work(authors=(trusted,)))
    assert found.trusted == (("author",) if matches else ())


@pytest.mark.parametrize(
    ("venue", "comment", "journal_ref", "matches"),
    [
        ("NeurIPS", "Accepted at NeurIPS", "", True),
        ("NeurIPS", "Submitted to NeurIPS", "", False),
        ("NeurIPS", "Under review at NeurIPS", "", False),
        ("NeurIPS", "In submission, NeurIPS", "", False),
        ("NeurIPS", "Submitted to NeurIPS", "Proc. NeurIPS 2029", True),
        ("Nature Machine Intelligence", "", "Nature Machine Intelligence 5 (2029)", True),
        ("Nature Intelligence", "", "Nature Machine Intelligence 5", False),
        ("ACL", "Accepted at NAACL", "", False),
        ("--", "Accepted --", "", False),
    ],
)
def test_trusted_venue(venue, comment, journal_ref, matches):
    found = score(paper(comment=comment, journal_ref=journal_ref), work(venues=(venue,)))
    assert found.trusted == (("venue",) if matches else ())


# --- order and reason ---


def test_order_is_score_then_base_then_id():
    papers = [paper("c"), paper("b"), paper("a", code_url="u"), paper("d", title="hit")]
    found = score_papers(
        papers,
        np.zeros((4, DIM), np.float32),
        mentions={p.paper_id: mentioned("x") if p.paper_id == "d" else mentioned() for p in papers},
        idf={},
        work=work("x"),
        weights=MatchConfig(),
        now=NOW,
    )
    assert [c.paper_id for c in found] == ["d", "a", "b", "c"]


def test_reason_names_the_matched_techniques():
    found = score(paper(), work("reranking", "dense"), seen=mentioned("reranking", "dense"))
    assert reason(found) == "Matches your work on: Reranking, Dense"


def test_reason_names_the_closest_seed():
    found = score(paper(), work(vector=AXIS, seeds=(AXIS,), seed_titles=("BERT",)), vector=AXIS)
    assert reason(found) == "Close to a paper you value: BERT"


@pytest.mark.parametrize(
    ("notes_cosine", "seed_cosine"),
    [(1.0, 0.7), (1.0, 0.0)],
)
def test_reason_falls_back_to_notes(notes_cosine, seed_cosine):
    seed = unit(seed_cosine, axis=2)
    paper_vector = unit(notes_cosine)
    found = score(paper(), work(vector=AXIS, seeds=(seed,)), vector=paper_vector)
    assert reason(found) == "Close to your notes and techniques"


def test_reason_without_seeds_or_vector():
    assert reason(score(paper(), work())) == "Close to your notes and techniques"


# --- properties ---

SLUGS = "abcdef"
slug_sets = st.sets(st.sampled_from(SLUGS))
cosines = st.floats(-1, 1)
weight = st.floats(0, 1)


@st.composite
def cases(draw):
    techniques = tuple(technique(s, draw(weight)) for s in sorted(draw(slug_sets)))
    seeds = tuple(unit(draw(cosines), axis=2) for _ in range(draw(st.integers(0, 3))))
    profile = work(
        *techniques,
        vector=draw(st.sampled_from([None, AXIS])),
        seeds=seeds,
        authors=("Ada Byron",),
        venues=("NeurIPS",),
    )
    weights = MatchConfig(
        techniques=draw(weight),
        work=draw(weight),
        seeds=draw(st.floats(0.01, 1)),
        trusted_author=draw(st.floats(0, 0.2)),
        trusted_venue=draw(st.floats(0, 0.2)),
        code=draw(st.floats(0, 0.2)),
        votes=draw(st.floats(0, 0.2)),
        recency=draw(st.floats(0, 0.2)),
    )
    counts = {s: draw(st.integers(1, 3)) for s in draw(slug_sets)}
    seen = Mentioned(Counter(counts), frozenset())
    one = paper(
        authors=draw(st.sampled_from([(), ("Ada Byron",)])),
        comment=draw(st.sampled_from(["", "NeurIPS"])),
        code_url=draw(st.sampled_from([None, "u"])),
        upvotes=draw(st.none() | st.integers(0, 10**6)),
        published=NOW - timedelta(days=draw(st.integers(-5, 60))),
    )
    idf = {s: draw(weight) for s in SLUGS}
    return one, profile, weights, seen, idf


def run(case, *, seen: Mentioned | None = None, vector: np.ndarray = AXIS) -> Candidate:
    one, profile, weights, counted, idf = case
    return score(one, profile, seen=seen or counted, vector=vector, idf=idf, weights=weights)


@given(case=cases(), cosine=cosines)
def test_bounds(case, cosine):
    found = run(case, vector=unit(cosine))
    parts = [p for p in found.parts.model_dump().values() if p is not None]
    assert all(0 <= p <= 1 for p in parts)
    assert 0 <= found.base <= 1
    assert found.base <= found.score <= 1.15
    if found.base == 0:
        assert found.score <= 0.15


@given(case=cases(), slug=st.sampled_from(SLUGS))
def test_one_more_mention_never_lowers_the_score(case, slug):
    seen = case[3]
    more = Mentioned(seen.counts + Counter({slug: 1}), seen.in_title)
    assert run(case, seen=more).score >= run(case).score


@given(case=cases(), low=cosines, high=cosines)
def test_a_higher_cosine_never_lowers_the_score(case, low, high):
    low, high = sorted((low, high))
    one, profile, weights, seen, idf = case
    # The paper vector moves; the seeds sit on the same axis as the work vector.
    profile = profile._replace(seed_vectors=np.tile(AXIS, (len(profile.seed_vectors), 1)))
    moved = (one, profile, weights, seen, idf)
    assert run(moved, vector=unit(high)).score >= run(moved, vector=unit(low)).score - 1e-9


@given(case=cases())
def test_a_boost_never_lowers_the_score(case):
    one, profile, weights, seen, idf = case
    boosted = one._replace(
        authors=("Ada Byron",), comment="NeurIPS", code_url="u", upvotes=10**6, published=NOW
    )
    assert run((boosted, profile, weights, seen, idf)).score >= run(case).score


@given(case=cases(), order=st.permutations(range(6)), data=st.data())
def test_shuffling_the_papers_changes_nothing(case, order, data):
    _, profile, weights, _, idf = case
    papers = [paper(str(i), code_url=data.draw(st.sampled_from([None, "u"]))) for i in range(6)]
    vectors = np.array([unit(data.draw(cosines), axis=2) for _ in range(6)])
    seen = {str(i): mentioned(*data.draw(slug_sets)) for i in range(6)}

    def ranked(indices):
        return score_papers(
            [papers[i] for i in indices],
            vectors[list(indices)],
            mentions=seen,
            idf=idf,
            work=profile,
            weights=weights,
            now=NOW,
        )

    assert ranked(range(6)) == ranked(order)


def test_no_papers():
    nothing = np.empty((0, DIM), np.float32)
    found = score_papers(
        [], nothing, mentions={}, idf={}, work=work("a"), weights=MatchConfig(), now=NOW
    )
    assert found == []
