"""One refresh of the database: fetch the days that need it, then prepare new papers.

arXiv announces a paper up to several days after it is submitted, and its API filters on
the submission date. So each UTC day is asked for again until it has settled.
"""

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import NamedTuple

from pydantic import BaseModel

from delta_radar.config import Config
from delta_radar.embed import (
    MODEL_ID,
    Embedder,
    EmbedError,
    download_model,
    model_ready,
    paper_text,
    to_blob,
)
from delta_radar.sources.arxiv import ArxivSource
from delta_radar.sources.base import Paper, Source, SourceError, load_source
from delta_radar.sources.hf_daily import HFDaily
from delta_radar.store import FetchedDay, Store

SETTLE = timedelta(days=7)
RECHECK = timedelta(hours=12)
Progress = Callable[[str, int, int], None]  # label, done, total

_BATCH = 256
_HF_WARNING = (
    "Hugging Face Daily Papers did not answer, so its votes and code links are missing for now."
)

_SEED_WARNING = "The seed papers could not be looked up. They are tried again with the next fetch."
_MAX_NAMED = 5  # missing seeds named in warnings

_log = logging.getLogger(__name__)


class FetchReport(BaseModel):
    days: int
    new: int
    updated: int
    embedded: int
    ready: int
    warnings: tuple[str, ...]


class SeedReport(NamedTuple):
    found: int
    missing: tuple[str, ...]
    """IDs arXiv has no paper for."""


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def needs_fetch(
    day: date, last: FetchedDay | None, now: datetime, *, trust_empty: bool = False
) -> bool:
    """Whether to ask for a UTC day again. An empty answer is believed only with trust_empty."""
    if last is None or last.fetched_at > now:  # a time in the future is not trusted
        return True
    if now - last.fetched_at < RECHECK:
        return False
    settled = last.fetched_at >= _midnight(day + timedelta(days=1)) + SETTLE
    return not (settled and (last.papers > 0 or trust_empty))


def _fetch_day(source: Source, day: date, categories: list[str]) -> list[Paper]:
    """One day's papers. A source may be a plugin, so anything it does is checked."""
    # Raise outside the except block: a plugin's exception must not stay attached.
    try:
        since = _midnight(day)
        papers = list(source.fetch_new(since, since + timedelta(days=1), categories))
        if not all(isinstance(paper, Paper) for paper in papers):
            raise TypeError
    except SourceError:
        raise
    except Exception as error:
        problem = type(error).__name__
    else:
        return papers
    raise SourceError(f'The source "{source.name}" failed ({problem}).')


def _fetch_papers(
    store: Store,
    config: Config,
    days: list[date],
    now: datetime,
    report: Progress,
) -> tuple[int, int]:
    sources = [load_source(name) for name in config.sources]
    new = updated = done = 0
    total = len(days) * len(sources)
    for source in sources:
        known = store.fetched_days(source.name, days[-1])
        for day in days:
            wanted = [c for c in config.categories if needs_fetch(day, known.get((c, day)), now)]
            if wanted:
                counts = store.save_day(
                    _fetch_day(source, day, wanted),
                    source=source.name,
                    day=day,
                    categories=wanted,
                    at=now,
                )
                new += counts.new
                updated += counts.updated
            done += 1
            report("Fetching papers", done, total)
    return new, updated


def _read_hugging_face(
    store: Store, days: list[date], now: datetime, report: Progress
) -> tuple[str, ...]:
    """Votes and code links. Optional: stop at the first failure and say so."""
    signal = HFDaily()
    known = store.fetched_days(signal.name, days[-1])
    for done, day in enumerate(days, start=1):
        if needs_fetch(day, known.get(("*", day)), now, trust_empty=True):
            try:
                signals = signal.signals(day)
            except SourceError:
                return (_HF_WARNING,)
            store.save_signals(signals, source=signal.name, day=day, at=now)
        report("Reading Hugging Face", done, len(days))
    return ()


def fetch_seeds(store: Store, ids: Sequence[str], *, now: datetime) -> SeedReport:
    """Ask arXiv for the seed papers the store doesn't have, and save them."""
    wanted = list(dict.fromkeys(ids))
    stored = store.papers_by_id(wanted)
    absent = [item for item in wanted if item not in stored]
    missing: tuple[str, ...] = ()
    if absent:
        papers = list(ArxivSource().by_ids(absent))
        store.save_papers(papers, at=now)
        found = {paper.id for paper in papers}
        missing = tuple(item for item in absent if item not in found)
    return SeedReport(len(wanted) - len(missing), missing)


def look_up_seeds(store: Store, ids: Sequence[str], now: datetime) -> tuple[str, ...]:
    """fetch_seeds as warnings: a fetch never fails because of the seeds."""
    try:
        report = fetch_seeds(store, ids, now=now)
    except SourceError:
        return (_SEED_WARNING,)
    return tuple(
        f"arXiv has no paper {item}. Check the seeds in .delta/profile.yaml."
        for item in report.missing[:_MAX_NAMED]
    )


def load_embedder(*, download: bool = True) -> Embedder | None:
    """The matching model. None: it is not on this machine and download is False."""
    if not model_ready():
        if not download:
            return None
        _log.warning("Downloading the matching model once (67 MB).")
        download_model()
    return Embedder()


def prepare(store: Store, report: Progress, *, download: bool = True) -> int:
    """A matching vector for every paper that has none. The model is loaded only for that."""
    total = store.count_to_embed(MODEL_ID)
    if not total:
        return 0
    embedder = load_embedder(download=download)
    if embedder is None:
        return 0
    done = 0
    report("Preparing papers", done, total)
    while batch := store.papers_to_embed(MODEL_ID, _BATCH):
        vectors = embedder.embed([paper_text(text.title, text.abstract) for text in batch])
        rows = [(text, to_blob(vector)) for text, vector in zip(batch, vectors, strict=True)]
        store.save_embeddings(MODEL_ID, rows)
        done += len(batch)
        report("Preparing papers", done, total)
    return done


def refresh(
    store: Store,
    config: Config,
    *,
    days: int,
    now: datetime,
    progress: Progress | None = None,
    seeds: Sequence[str] = (),
) -> FetchReport:
    """Bring the last days of papers into the store, newest first.

    A SourceError from a paper source ends the run; days already saved stay saved.
    """
    report = progress or (lambda label, done, total: None)
    today = now.astimezone(UTC).date()
    wanted_days = [today - timedelta(days=ago) for ago in range(days + 1)]
    new, updated = _fetch_papers(store, config, wanted_days, now, report)
    warnings = _read_hugging_face(store, wanted_days, now, report) if config.hf_daily else ()
    if seeds:  # before the vectors are made, so that seeds get theirs
        warnings += look_up_seeds(store, seeds, now)
    try:
        embedded = prepare(store, report)
    except EmbedError as error:
        error.warnings = warnings  # or what Hugging Face and the seeds had to say is lost
        raise
    return FetchReport(
        days=days,
        new=new,
        updated=updated,
        embedded=embedded,
        ready=store.count_papers(_midnight(wanted_days[-1])),
        warnings=warnings,
    )
