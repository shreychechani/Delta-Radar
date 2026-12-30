"""The local score: how much a paper matters to a profile, without a model call.

Pure functions: no store, no network, no clock.
"""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Literal, NamedTuple

import numpy as np
from pydantic import BaseModel, ConfigDict

from delta_radar.config import MatchConfig
from delta_radar.profile.build import ProfileTechnique
from delta_radar.store import WindowPaper
from delta_radar.taxonomy.idf import PaperCounts
from delta_radar.taxonomy.loader import Taxonomy

# Cosine -> 0..1. Fixed ranges, not ranks, so that a week can be quiet.
WORK_RANGE = (0.67, 0.79)
SEED_RANGE = (0.72, 0.86)
_MAX_BOOST = 0.15
_MAX_MATCHED = 4
_RECENT_DAYS = 30
_MANY_VOTES = 100
_NOT_YET_ACCEPTED = ("submitted", "under review", "in submission")
_WORD = re.compile(r"[^\W_]+")

_MODEL = ConfigDict(extra="forbid", frozen=True)


class Work(NamedTuple):
    """What papers are matched against. Never leaves the machine."""

    techniques: tuple[ProfileTechnique, ...]
    vector: np.ndarray | None
    """Techniques and notes as one text."""
    seed_vectors: np.ndarray
    """(n, 384), n may be 0."""
    seed_titles: tuple[str, ...]
    """Same order as seed_vectors."""
    trusted_authors: tuple[str, ...]
    trusted_venues: tuple[str, ...]


class Mentioned(NamedTuple):
    counts: Counter[str]
    in_title: frozenset[str]


class Parts(BaseModel):
    """Each 0..1. None: the profile has nothing to compare."""

    model_config = _MODEL

    techniques: float | None
    work: float | None
    seeds: float | None


class Candidate(BaseModel):
    model_config = _MODEL

    paper_id: str
    title: str
    abstract: str
    published: datetime
    code_url: str | None
    parts: Parts
    base: float
    """0..1, without boosts."""
    score: float
    """base plus boosts, at most 1.15."""
    matched: tuple[str, ...]
    """Technique names, strongest first."""
    closest_seed: str | None
    """A title."""
    trusted: tuple[Literal["author", "venue"], ...]


def read_mentions(
    taxonomy: Taxonomy, papers: Sequence[WindowPaper]
) -> tuple[PaperCounts, dict[str, Mentioned]]:
    """One pass over the papers: how many mention each technique, and what each one mentions."""
    by_slug: Counter[str] = Counter()
    seen: dict[str, Mentioned] = {}
    for paper in papers:
        # Apart, so that no phrase runs from the title into the abstract.
        title = taxonomy.mentions(paper.title)
        counts = title + taxonomy.mentions(paper.abstract)
        by_slug.update(counts.keys())
        seen[paper.paper_id] = Mentioned(counts, frozenset(title))
    return PaperCounts(len(papers), by_slug), seen


# --- trusted names ---


def _words(text: str) -> list[str]:
    """Words without case or accents."""
    folded = unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", text).casefold())
    return _WORD.findall("".join(c for c in folded if not unicodedata.combining(c)))


def _name(text: str) -> list[str]:
    last, comma, first = text.partition(",")
    return _words(f"{first} {last}" if comma else text)


def _same_name(one: list[str], other: list[str]) -> bool:
    if not one or not other:
        return False
    if one == other:
        return True
    return min(len(one), len(other)) >= 2 and (one[0], one[-1]) == (other[0], other[-1])


def _holds(words: list[str], run: list[str]) -> bool:
    return bool(run) and any(words[i : i + len(run)] == run for i in range(len(words)))


def _at_venue(paper: WindowPaper, venues: Sequence[list[str]]) -> bool:
    comment = " ".join(paper.comment.casefold().split())
    places = [_words(paper.journal_ref)]
    if not any(phrase in comment for phrase in _NOT_YET_ACCEPTED):
        places.append(_words(paper.comment))
    return any(_holds(words, venue) for words in places for venue in venues)


# --- the score ---


def _unit(rows: np.ndarray) -> np.ndarray:
    """Rows of length 1. A row of zeros, or a broken one, becomes zeros."""
    rows = np.asarray(rows, np.float64)
    rows = np.where(np.isfinite(rows).all(axis=-1, keepdims=True), rows, 0.0)
    lengths = np.linalg.norm(rows, axis=-1, keepdims=True)
    return np.divide(rows, lengths, out=np.zeros_like(rows), where=lengths > 0)


def _scaled(cosine: float, bounds: tuple[float, float]) -> float:
    low, high = bounds
    return min(max((cosine - low) / (high - low), 0.0), 1.0)


def _techniques(
    work: Work, seen: Mentioned, idf: Mapping[str, float]
) -> tuple[float | None, tuple[str, ...]]:
    """The techniques part, and the names that made it."""
    if not work.techniques:
        return None, ()
    values = [t.weight * idf.get(t.slug, 1.0) for t in work.techniques]
    hits: list[tuple[float, str]] = []
    for technique, value in zip(work.techniques, values, strict=True):
        count = seen.counts[technique.slug]
        if count:
            strength = 1.0 if technique.slug in seen.in_title or count >= 2 else 0.6
            hits.append((value * strength, technique.name))
    largest = sorted(values, reverse=True)[:3]
    # Twice the largest: one match can't fill the score of a one-technique profile.
    divisor = max(sum(largest), 2 * largest[0])
    if divisor <= 0:
        return 0.0, ()
    part = min(sum(value for value, _ in hits) / divisor, 1.0)
    strongest = sorted((hit for hit in hits if hit[0] > 0), key=lambda hit: -hit[0])
    return part, tuple(name for _, name in strongest[:_MAX_MATCHED])


def _base(parts: Parts, weights: MatchConfig) -> float:
    """The weighted mean of the parts the profile has."""
    present = [
        (weight, part)
        for weight, part in (
            (weights.techniques, parts.techniques),
            (weights.work, parts.work),
            (weights.seeds, parts.seeds),
        )
        if part is not None
    ]
    total = sum(weight for weight, _ in present)
    if total <= 0:
        return 0.0
    return min(sum(weight * part for weight, part in present) / total, 1.0)


def _boost(
    paper: WindowPaper,
    trusted: Sequence[str],
    weights: MatchConfig,
    now: datetime,
) -> float:
    """Never below 0: a missing signal is not a penalty."""
    boost = 0.0
    if "author" in trusted:
        boost += weights.trusted_author
    if "venue" in trusted:
        boost += weights.trusted_venue
    if paper.code_url:
        boost += weights.code
    if paper.upvotes and paper.upvotes > 0:
        boost += weights.votes * min(math.log1p(paper.upvotes) / math.log1p(_MANY_VOTES), 1.0)
    age_days = (now - paper.published).total_seconds() / 86_400
    boost += weights.recency * min(max(1 - age_days / _RECENT_DAYS, 0.0), 1.0)
    return min(boost, _MAX_BOOST)


def score_papers(
    papers: Sequence[WindowPaper],
    vectors: np.ndarray,
    *,
    mentions: Mapping[str, Mentioned],
    idf: Mapping[str, float],
    work: Work,
    weights: MatchConfig,
    now: datetime,
) -> list[Candidate]:
    """Every paper with its score, best first.

    vectors has one row per paper; a row of zeros means the paper has no vector.
    """
    target = None if work.vector is None else _unit(work.vector)
    seeds = _unit(work.seed_vectors)
    authors = [_name(name) for name in work.trusted_authors]
    venues = [_words(venue) for venue in work.trusted_venues]
    found: list[Candidate] = []
    # One row at a time: a paper's cosines don't depend on where it stands in the list.
    for paper, row in zip(papers, vectors, strict=True):
        vector = _unit(row)
        technique_part, matched = _techniques(work, mentions[paper.paper_id], idf)
        work_part = None if target is None else _scaled(float(target @ vector), WORK_RANGE)
        seed_part, closest = None, None
        if len(seeds):
            cosines = seeds @ vector
            best = int(np.argmax(cosines))
            seed_part = _scaled(float(cosines[best]), SEED_RANGE)
            if vector.any():
                closest = work.seed_titles[best] or None
        parts = Parts(techniques=technique_part, work=work_part, seeds=seed_part)
        trusted: list[Literal["author", "venue"]] = []
        listed = [_name(author) for author in paper.authors] if authors else []
        if any(_same_name(name, author) for author in listed for name in authors):
            trusted.append("author")
        if venues and _at_venue(paper, venues):
            trusted.append("venue")
        base = _base(parts, weights)
        found.append(
            Candidate(
                paper_id=paper.paper_id,
                title=paper.title,
                abstract=paper.abstract,
                published=paper.published,
                code_url=paper.code_url,
                parts=parts,
                base=base,
                score=base + _boost(paper, trusted, weights, now),
                matched=matched,
                closest_seed=closest,
                trusted=tuple(trusted),
            )
        )
    found.sort(key=lambda c: (-c.score, -c.base, c.paper_id))
    return found


def reason(candidate: Candidate) -> str:
    """One line on why the paper matched, from local facts only."""
    if candidate.matched:
        return f"Matches your work on: {', '.join(candidate.matched)}"
    seeds, work = candidate.parts.seeds, candidate.parts.work
    if candidate.closest_seed and seeds and seeds >= (work or 0.0):
        return f"Close to a paper you value: {candidate.closest_seed}"
    return "Close to your notes and techniques"
