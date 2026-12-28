"""One radar run: what is new for a profile, the best of it, remembered.

Nothing about a profile leaves the machine from here: the only requests are the fetch's.
A RadarError is for the terminal.
"""

import hashlib
import json
import math
import uuid
from collections.abc import Sequence
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict

from delta_radar import __version__
from delta_radar.config import Config, Mode
from delta_radar.embed import Embedder, EmbedError
from delta_radar.ingest import Progress, load_embedder, prepare, refresh
from delta_radar.match.threshold import Choice, pick_local
from delta_radar.match.work import Found, Window, build_work, find_candidates
from delta_radar.profile.build import ProfileView, fingerprint, load_view, rescan
from delta_radar.profile.model import find_root, load_profile, load_scan, registered
from delta_radar.profile.repo_scan import _same
from delta_radar.sources.base import SourceError
from delta_radar.store import Run, Shown, Store
from delta_radar.taxonomy.loader import Taxonomy, load_taxonomy

SHORTLIST = 20

_FIRST_RUN = timedelta(days=7)
_CADENCE = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
_FURTHEST_BACK = timedelta(days=30)
_LATE = timedelta(days=7)  # arXiv announces a paper days after it was submitted
_OLD_SCAN = timedelta(days=7)
_DAY = timedelta(days=1)
_RANKED_BY = "basic"

_NO_MODEL = (
    "The matching model is not on this machine, so only technique names and seed papers "
    "were compared."
)
_REBUILD = (
    'To rebuild them, run: sqlite3 ~/.cache/delta/delta.db "DELETE FROM embeddings WHERE length(vector) != 1536", '
    "then dradar radar."
)
_EMPTY = (
    "This profile is empty. Add a sentence to notes, or a few seed papers, in .delta/profile.yaml."
)

_MODEL = ConfigDict(extra="forbid", frozen=True)


class RadarError(Exception):
    """A radar run can't be made. For the terminal."""


class Target(NamedTuple):
    ref: str
    root: Path


class Options(NamedTuple):
    days: int | None = None
    basic: bool = False
    fetch: bool = True
    again: bool = False


class Pick(BaseModel):
    model_config = _MODEL

    paper_id: str
    title: str
    abstract: str
    published: datetime
    code_url: str | None
    why: str
    why_is_local: bool = False  # set only for our own reason lines; else labelled as a model's
    matched: tuple[str, ...]
    score: float
    trusted: tuple[str, ...]


class RadarResult(BaseModel):
    model_config = _MODEL

    ref: str
    name: str
    """For this machine only."""
    run_id: str
    made_at: datetime
    start: datetime
    days: int
    ranked_by: str
    """ "basic" or "key:<model>"."""
    considered: int
    picks: tuple[Pick, ...]
    repeated: bool = False


class Outcome(NamedTuple):
    results: tuple[RadarResult, ...]
    warnings: tuple[str, ...]


class _Pending(NamedTuple):
    """A profile that needs a new run."""

    target: Target
    window: Window
    days: int
    fingerprint: str


def current_target(start: Path) -> Target:
    """The registered profile of the project start is in."""
    root = find_root(start)
    if root is None:
        raise RadarError("No profile here. Run dradar init in your project folder.")
    for ref, folder in registered():
        if _same(folder, root):
            return Target(ref, root)
    # A cloned repo can bring a profile: only the ones set up here are used.
    raise RadarError("This project is not set up on this machine. Run dradar init.")


def make_window(
    cadence: str, days: int | None, last_run: datetime | None, now: datetime
) -> tuple[Window, int]:
    """What is new, and how many days to fetch for it."""
    if days is not None:
        return Window(now - timedelta(days=days)), days
    if last_run is None:
        return Window(now - _FIRST_RUN), _FIRST_RUN.days
    start = max(min(last_run, now - _CADENCE[cadence]), now - _FURTHEST_BACK)
    fetch = math.ceil((now - start) / _DAY) + _LATE.days
    return Window(start, start - _LATE, last_run), fetch


def _local_midnight(now: datetime) -> datetime:
    return datetime.combine(now.astimezone().date(), time()).astimezone()


def _days_since(start: datetime, moment: datetime) -> int:
    return round((moment - start) / _DAY)


def _prepare_profile(root: Path, now: datetime) -> None:
    """Stop on a broken profile file, and read the project again if the scan is old."""
    load_profile(root)
    saved = load_scan(root)
    if saved is None or now - saved[1] > _OLD_SCAN:
        rescan(root, load_taxonomy(), now=now)


def _fingerprint(store: Store, config: Config, target: Target, options: Options) -> str:
    """Everything that would make a run of the same day come out differently."""
    said = [
        fingerprint(target.root),
        store.feedback(target.ref),
        config.match.model_dump(mode="json"),
        config.radar.model_dump(mode="json"),
        config.categories,
        options.days,
        _RANKED_BY,
        __version__,
    ]
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def _saved_result(run: Run, ref: str, name: str) -> RadarResult | None:
    """A saved run as a result. None if it can't be read back or something was missing."""
    if run.params.get("complete") is not True:
        return None
    try:
        start = datetime.fromisoformat(str(run.params["start"]))
        return RadarResult.model_validate(
            {
                "ref": ref,
                "name": name,
                "run_id": run.run_id,
                "made_at": run.created_at,
                "start": start,
                "days": _days_since(start, run.created_at),
                "ranked_by": _RANKED_BY,
                "considered": run.params["considered"],
                "picks": run.picks,
                "repeated": True,
            }
        )
    except (KeyError, TypeError, ValueError):
        return None


def _bring_papers(
    store: Store,
    config: Config,
    pending: Sequence[_Pending],
    options: Options,
    *,
    now: datetime,
    seeds: Sequence[str],
    progress: Progress | None,
) -> tuple[Embedder | None, bool, tuple[str, ...]]:
    """One fetch for all profiles, then the matching model. None: match without it.

    The bool: a fetch was asked for, arXiv answered and the model can be used.
    """
    report = progress or (lambda label, done, total: None)
    warnings: tuple[str, ...] = ()
    answered = options.fetch
    try:
        if options.fetch:
            try:
                days = max(item.days for item in pending)
                warnings = refresh(
                    store, config, days=days, now=now, progress=progress, seeds=seeds
                ).warnings
            except SourceError as error:
                earliest = min(item.window.late_start or item.window.start for item in pending)
                if not store.count_papers(earliest):
                    raise
                answered = False
                warnings = (f"{error} Matched the papers already on this machine.",)
                prepare(store, report)  # the days saved before the failure have no vectors
        else:
            prepare(store, report, download=False)
        embedder = load_embedder(download=options.fetch)
        if embedder is not None:
            embedder.embed(["ready"])  # so that a model that can't run shows here
    except EmbedError as error:
        embedder = None
        warnings += error.warnings
    if embedder is None:
        return None, False, (*warnings, _NO_MODEL)
    return embedder, answered, warnings


def _pick(choice: Choice) -> Pick:
    paper = choice.candidate
    return Pick(
        paper_id=paper.paper_id,
        title=paper.title,
        abstract=paper.abstract,
        published=paper.published,
        code_url=paper.code_url,
        why=choice.why,
        why_is_local=choice.why_is_local,
        matched=paper.matched,
        score=choice.score,
        trusted=paper.trusted,
    )


def _candidates(
    store: Store,
    config: Config,
    ref: str,
    view: ProfileView,
    taxonomy: Taxonomy,
    window: Window,
    embedder: Embedder | None,
    now: datetime,
) -> Found:
    """The scored papers, without those that must not be offered."""
    feedback = store.feedback(ref)
    useful = sorted(paper for paper, value in feedback.items() if value == "useful")
    # Skipped papers never come back, and a useful one would only match itself.
    excluded = {seed.id for seed in view.seeds if seed.id is not None}
    excluded |= store.shown_ids(ref, _local_midnight(now)) | set(feedback)

    # A damaged stored vector is not a missing model: it ends the run.
    try:
        work = build_work(view, store, embedder, useful=useful)
        return find_candidates(
            store, work, taxonomy, window, excluded=excluded, weights=config.match, now=now
        )
    except EmbedError as error:
        problem = str(error)
    raise RadarError(f"{problem} {_REBUILD}")


def _match(
    store: Store,
    config: Config,
    item: _Pending,
    embedder: Embedder | None,
    options: Options,
    now: datetime,
    *,
    complete: bool,
) -> tuple[RadarResult, tuple[str, ...]]:
    """One profile's run, saved. Also what could not be read from the profile."""
    ref, root = item.target
    view, taxonomy = load_view(root, load_taxonomy(), store)  # after the fetch: seed titles
    found = _candidates(store, config, ref, view, taxonomy, item.window, embedder, now)
    choices = pick_local(found.candidates, config.radar)
    result = RadarResult(
        ref=ref,
        name=view.name,
        run_id=uuid.uuid4().hex,
        made_at=now,
        start=item.window.start,
        days=_days_since(item.window.start, now),
        ranked_by=_RANKED_BY,
        considered=found.considered,
        picks=tuple(_pick(choice) for choice in choices),
    )
    run = Run(
        run_id=result.run_id,
        kind="radar",
        run_mode="basic",
        profile=ref,
        created_at=now,
        params={
            "fingerprint": item.fingerprint,
            "days": options.days,
            "start": item.window.start.isoformat(),
            "considered": found.considered,
            "complete": complete,
            "match": config.match.model_dump(mode="json"),
            "radar": config.radar.model_dump(mode="json"),
        },
        shortlist=[
            {
                "id": c.paper_id,
                "base": c.base,
                "score": c.score,
                "parts": c.parts.model_dump(mode="json"),
                "matched": list(c.matched),
            }
            for c in found.candidates[:SHORTLIST]
        ],
        picks=[pick.model_dump(mode="json") for pick in result.picks],
    )
    store.save_run(run, [Shown(c.candidate.paper_id, c.why, c.score, _RANKED_BY) for c in choices])
    return result, tuple(f"Profile {ref}: {warning}" for warning in view.warnings)


def run(
    store: Store,
    config: Config,
    targets: Sequence[Target],
    options: Options,
    *,
    now: datetime,
    seeds: Sequence[str] = (),
    progress: Progress | None = None,
) -> Outcome:
    """A basic-mode run for each target, or today's saved one if nothing has changed."""
    if config.mode is Mode.KEY and not options.basic:
        raise RadarError("Key mode is not ready yet. Use --basic.")
    midnight = _local_midnight(now)
    results: dict[str, RadarResult] = {}
    pending: list[_Pending] = []
    for target in targets:
        _prepare_profile(target.root, now)
        view, _ = load_view(target.root, load_taxonomy(), store)
        if not (view.techniques or view.notes or view.seeds):
            raise RadarError(_EMPTY)
        mark = _fingerprint(store, config, target, options)
        if not options.again and (saved := store.find_run(target.ref, midnight, mark)):
            result = _saved_result(saved, target.ref, view.name)
            if result is not None:
                results[target.ref] = result
                continue
        # Runs from today don't count: a rerun looks at the same papers.
        last = store.last_run(target.ref, before=midnight)
        window, days = make_window(config.radar.cadence, options.days, last, now)
        pending.append(_Pending(target, window, days, mark))

    warnings: tuple[str, ...] = ()
    if pending:
        embedder, complete, warnings = _bring_papers(
            store, config, pending, options, now=now, seeds=seeds, progress=progress
        )
        for item in pending:
            results[item.target.ref], more = _match(
                store, config, item, embedder, options, now, complete=complete
            )
            warnings += more
    return Outcome(tuple(results[target.ref] for target in targets), warnings)
