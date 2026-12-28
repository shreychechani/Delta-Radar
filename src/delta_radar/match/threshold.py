"""Which candidates are good enough to show. Pure functions: no store, no network, no clock."""

from collections.abc import Mapping, Sequence
from typing import NamedTuple

from delta_radar.config import RadarConfig
from delta_radar.match.candidates import Candidate, reason


class Judged(NamedTuple):
    """What the model said about one paper."""

    score: int
    why: str | None
    """None: no usable why-line."""


class Choice(NamedTuple):
    candidate: Candidate
    score: float
    """What it was picked on: the local base, or the model's score."""
    why: str
    why_is_local: bool
    """True: why is our own fact (match.candidates.reason), never a model's words."""


def pick_local(candidates: Sequence[Candidate], radar: RadarConfig) -> list[Choice]:
    """The best papers by local score. Boosts order them but can't lift one over the cut."""
    kept = [c for c in candidates if c.base >= radar.basic_min_score]
    kept.sort(key=lambda c: (-c.score, -c.base, c.paper_id))
    return [Choice(c, c.base, reason(c), why_is_local=True) for c in kept[: radar.max_picks]]


def pick_judged(
    candidates: Sequence[Candidate], judged: Mapping[str, Judged], radar: RadarConfig
) -> list[Choice]:
    """The best papers by the model's score. A paper it did not judge is never picked."""
    kept = [
        (c, judged[c.paper_id])
        for c in candidates
        if c.paper_id in judged and judged[c.paper_id].score >= radar.min_score
    ]
    kept.sort(key=lambda pair: (-pair[1].score, -pair[0].score, pair[0].paper_id))
    return [
        Choice(c, verdict.score, reason(c), why_is_local=True)
        if verdict.why is None
        else Choice(c, verdict.score, verdict.why, why_is_local=False)
        for c, verdict in kept[: radar.max_picks]
    ]
