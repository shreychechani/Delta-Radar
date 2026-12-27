"""From a profile and the store to scored candidates. Nothing here leaves the machine."""

from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from typing import NamedTuple

import numpy as np

from delta_radar.config import MatchConfig
from delta_radar.embed import DIMENSIONS, MODEL_ID, Embedder, from_blob
from delta_radar.match.candidates import Candidate, Work, read_mentions, score_papers
from delta_radar.profile.build import ProfileView
from delta_radar.store import Store, WindowPaper
from delta_radar.taxonomy.idf import idf
from delta_radar.taxonomy.loader import Taxonomy

_TOP_NAMES = 10  # the model reads only 512 tokens, so names come first and are few
_MAX_SEED_TITLES = 50
_IDF_DAYS = timedelta(days=30)  # keeps the rarity counts steady when the window is a week


class Window(NamedTuple):
    start: datetime
    """Published at or after this is new."""
    late_start: datetime | None = None
    """Published from here to start is new too..."""
    seen_after: datetime | None = None
    """...if it first arrived after this."""

    def holds(self, paper: WindowPaper) -> bool:
        if paper.published >= self.start:
            return True
        if self.late_start is None or self.seen_after is None:
            return False
        return paper.published >= self.late_start and paper.first_seen > self.seen_after


class Found(NamedTuple):
    considered: int
    """Papers in the window, after exclusions."""
    candidates: tuple[Candidate, ...]
    """Base above 0, best first."""


def build_work(
    view: ProfileView,
    store: Store,
    embedder: Embedder | None,
    *,
    useful: Sequence[str] = (),
) -> Work:
    """What papers are matched against. Papers you marked useful count as seed papers."""
    strongest = sorted(view.techniques, key=lambda t: -t.weight)[:_TOP_NAMES]
    text = "\n".join(part for part in (", ".join(t.name for t in strongest), view.notes) if part)
    vector = embedder.embed([text])[0] if embedder is not None and text else None

    seed_ids = [seed.id for seed in view.seeds if seed.id is not None]
    ids = list(dict.fromkeys([*seed_ids, *useful]))
    blobs = store.vectors(MODEL_ID, ids)
    papers = store.papers_by_id(ids)
    titles = [papers[paper_id].title for paper_id in ids if paper_id in blobs]
    rows = [from_blob(blobs[paper_id]) for paper_id in ids if paper_id in blobs]

    unknown = [seed.title for seed in view.seeds if seed.id is None and seed.title]
    unknown = unknown[:_MAX_SEED_TITLES]
    if embedder is not None and unknown:
        titles += unknown
        rows += list(embedder.embed(unknown))

    return Work(
        techniques=view.techniques,
        vector=vector,
        seed_vectors=np.stack(rows) if rows else np.empty((0, DIMENSIONS), np.float32),
        seed_titles=tuple(titles),
        trusted_authors=view.trusted_authors,
        trusted_venues=view.trusted_venues,
    )


def find_candidates(
    store: Store,
    work: Work,
    taxonomy: Taxonomy,
    window: Window,
    *,
    excluded: Collection[str],
    weights: MatchConfig,
    now: datetime,
) -> Found:
    """Score the papers the window holds. excluded: seeds, shown and skipped papers."""
    # late_start is part of the window: it can lie more than 30 days back.
    earliest = window.start if window.late_start is None else min(window.start, window.late_start)
    loaded = store.window_papers(min(now - _IDF_DAYS, earliest))
    counts, mentions = read_mentions(taxonomy, loaded)
    excluded = set(excluded)
    papers = [p for p in loaded if window.holds(p) and p.paper_id not in excluded]

    blobs = store.vectors(MODEL_ID, [paper.paper_id for paper in papers])
    vectors = np.zeros((len(papers), DIMENSIONS), np.float32)  # zeros: no vector
    for row, paper in enumerate(papers):
        blob = blobs.get(paper.paper_id)
        if blob is not None:
            vectors[row] = from_blob(blob)

    scored = score_papers(
        papers,
        vectors,
        mentions=mentions,
        idf=idf(taxonomy, counts),
        work=work,
        weights=weights,
        now=now,
    )
    return Found(len(papers), tuple(c for c in scored if c.base > 0))
