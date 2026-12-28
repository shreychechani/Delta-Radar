from datetime import UTC, datetime
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from delta_radar.config import RadarConfig
from delta_radar.match.candidates import Candidate, Parts, reason
from delta_radar.match.threshold import Choice, Judged, pick_judged, pick_local

RADAR = RadarConfig()
CUT = RADAR.basic_min_score
AT = datetime(2026, 3, 9, tzinfo=UTC)


def _candidate(paper_id: str = "p1", base: float = CUT, score: float | None = None) -> Candidate:
    fields: dict[str, Any] = {
        "paper_id": paper_id,
        "title": "A title",
        "abstract": "An abstract",
        "published": AT,
        "code_url": None,
        "parts": Parts(techniques=base, work=None, seeds=None),
        "base": base,
        "score": base if score is None else score,
        "matched": ("reranking",),
        "closest_seed": None,
        "trusted": (),
    }
    return Candidate(**fields)


def _ids(choices: list[Choice]) -> list[str]:
    return [choice.candidate.paper_id for choice in choices]


@st.composite
def _candidates(draw: st.DrawFn) -> list[Candidate]:
    share = st.floats(0, 1)
    ids = draw(st.lists(st.integers(0, 30), unique=True, max_size=12))
    found = []
    for number in ids:
        base = draw(share)
        found.append(_candidate(f"p{number}", base, base + draw(st.floats(0, 0.15))))
    return found


_radars = st.builds(
    RadarConfig,
    max_picks=st.integers(1, 3),
    min_score=st.sampled_from([1, 2]),
    basic_min_score=st.floats(0, 1),
)


@given(st.data(), _candidates(), _radars)
def test_local_picks_are_capped_above_the_cut_and_order_free(
    data: st.DataObject, candidates: list[Candidate], radar: RadarConfig
):
    picks = pick_local(candidates, radar)

    above = [c for c in candidates if c.base >= radar.basic_min_score]
    assert len(picks) == min(len(above), radar.max_picks)
    assert all(p.candidate.base >= radar.basic_min_score for p in picks)
    assert pick_local(data.draw(st.permutations(candidates)), radar) == picks


@given(st.data(), _candidates(), _radars)
def test_judged_picks_are_capped_at_the_model_score_and_order_free(
    data: st.DataObject, candidates: list[Candidate], radar: RadarConfig
):
    judged = data.draw(
        st.dictionaries(
            st.sampled_from([f"p{n}" for n in range(31)]),
            st.builds(Judged, score=st.integers(0, 2), why=st.none() | st.just("why")),
        )
    )
    picks = pick_judged(candidates, judged, radar)

    above = [
        c
        for c in candidates
        if c.paper_id in judged and judged[c.paper_id].score >= radar.min_score
    ]
    assert len(picks) == min(len(above), radar.max_picks)
    assert all(judged[p.candidate.paper_id].score >= radar.min_score for p in picks)
    assert pick_judged(data.draw(st.permutations(candidates)), judged, radar) == picks


def test_local_picks_go_by_score_and_report_the_base_and_reason():
    low = _candidate("low", CUT, CUT)
    boosted = _candidate("boosted", CUT, CUT + 0.1)

    picks = pick_local([low, boosted], RADAR)

    assert picks == [
        Choice(boosted, boosted.base, reason(boosted), why_is_local=True),
        Choice(low, low.base, reason(low), why_is_local=True),
    ]


def test_boosts_cannot_lift_a_paper_over_the_threshold():
    assert pick_local([_candidate("p1", CUT - 0.001, CUT + 0.15)], RADAR) == []


def test_judged_picks_go_by_model_score_then_local_score_then_id():
    candidates = [
        _candidate("d", 0.9),
        _candidate("c", 0.1),
        _candidate("b", 0.2),
        _candidate("a", 0.2),
    ]
    judged = {c.paper_id: Judged(2, "w") for c in candidates} | {"d": Judged(1, "w")}
    radar = RadarConfig(min_score=1)

    assert _ids(pick_judged(candidates, judged, radar)) == ["a", "b", "c"]


def test_a_judged_pick_keeps_the_models_score_and_why():
    candidate = _candidate("p1", 0.1)

    assert pick_judged([candidate], {"p1": Judged(2, "It helps.")}, RADAR) == [
        Choice(candidate, 2, "It helps.", why_is_local=False)
    ]


def test_a_missing_why_line_becomes_the_local_reason():
    candidate = _candidate("p1")

    picks = pick_judged([candidate], {"p1": Judged(2, None)}, RADAR)

    assert picks[0].why == reason(candidate)
    assert picks[0].why_is_local


def test_a_models_why_that_reads_like_a_local_reason_is_not_local():
    candidate = _candidate("p1")

    picks = pick_judged([candidate], {"p1": Judged(2, reason(candidate))}, RADAR)

    assert not picks[0].why_is_local


def test_unjudged_candidates_are_never_picked_and_unknown_judgements_are_ignored():
    judged = {"someone-else": Judged(2, "w")}

    assert pick_judged([_candidate("p1", 1.0)], judged, RADAR) == []
