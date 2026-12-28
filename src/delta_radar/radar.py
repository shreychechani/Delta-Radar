"""One radar run: what is new for a profile, the best of it, remembered.

In basic mode nothing about a profile leaves the machine: the only requests are the fetch's.
In key mode the ranking prompt also goes to the user's provider (match.rerank says what is in
it). A RadarError is for the terminal, and so is the LLMError of a model call.
"""

import hashlib
import json
import math
import os
import uuid
from collections.abc import Sequence
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, JsonValue

from delta_radar import __version__
from delta_radar.config import Config, Mode, Provider
from delta_radar.embed import Embedder, EmbedError
from delta_radar.ingest import Progress, load_embedder, prepare, refresh
from delta_radar.llm import LLM, LLMError
from delta_radar.match.candidates import Candidate
from delta_radar.match.rerank import rerank
from delta_radar.match.threshold import Choice, Judged, pick_judged, pick_local
from delta_radar.match.work import Found, Window, build_work, find_candidates
from delta_radar.profile.build import ProfileView, facts, fingerprint, load_view, rescan
from delta_radar.profile.model import (
    ProfileError,
    find_root,
    load_profile,
    load_scan,
    registered,
)
from delta_radar.profile.repo_scan import ScanError, _same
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
    stopped: str | None = None
    """The model error that ended a run of several profiles. The results are those finished."""


class _Key(NamedTuple):
    """The user's model, in key mode."""

    llm: LLM
    provider: Provider
    ranked_by: str


def _ranked_by(key: _Key | None) -> str:
    return "basic" if key is None else key.ranked_by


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


def _skipped(ref: str, problem: object) -> str:
    said = str(problem)
    return f"Skipped profile {ref}: {said if said.endswith('.') else said + '.'}"


def all_targets() -> tuple[list[Target], tuple[str, ...]]:
    """Every profile set up on this machine that can be read, and why others can't."""
    targets: list[Target] = []
    warnings: list[str] = []
    for ref, folder in registered():
        if not os.path.isdir(folder):
            warnings.append(_skipped(ref, "its folder is gone"))
            continue
        try:
            load_profile(folder)
        except ProfileError as error:
            warnings.append(_skipped(ref, error))
            continue
        targets.append(Target(ref, folder))
    return targets, tuple(warnings)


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


def _fingerprint(
    store: Store, config: Config, target: Target, options: Options, ranked_by: str
) -> str:
    """Everything that would make a run of the same day come out differently."""
    said = [
        fingerprint(target.root),
        store.feedback(target.ref),
        config.match.model_dump(mode="json"),
        config.radar.model_dump(mode="json"),
        config.categories,
        options.days,
        ranked_by,
        __version__,
    ]
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def _saved_result(run: Run, ref: str, name: str, ranked_by: str) -> RadarResult | None:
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
                "ranked_by": ranked_by,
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


def _entry(candidate: Candidate, verdict: Judged | None) -> dict[str, JsonValue]:
    """One line of the saved shortlist. The model's part only if it judged the paper."""
    entry: dict[str, JsonValue] = {
        "id": candidate.paper_id,
        "base": candidate.base,
        "score": candidate.score,
        "parts": candidate.parts.model_dump(mode="json"),
        "matched": list(candidate.matched),
    }
    if verdict is not None:
        entry |= {"model_score": verdict.score, "why": verdict.why}
    return entry


def _match(
    store: Store,
    config: Config,
    item: _Pending,
    embedder: Embedder | None,
    options: Options,
    now: datetime,
    *,
    key: _Key | None,
    complete: bool,
) -> tuple[RadarResult, tuple[str, ...]]:
    """One profile's run, saved. Also what could not be read from the profile."""
    ref, root = item.target
    view, taxonomy = load_view(root, load_taxonomy(), store)  # after the fetch: seed titles
    found = _candidates(store, config, ref, view, taxonomy, item.window, embedder, now)
    shortlist = found.candidates[:SHORTLIST]
    run_id = uuid.uuid4().hex
    judged: dict[str, Judged] = {}
    if key is None:
        choices = pick_local(found.candidates, config.radar)
    else:
        if shortlist:
            judged = rerank(key.llm, key.provider, facts(view), shortlist, run_id=run_id)
        choices = pick_judged(shortlist, judged, config.radar)
    ranked_by = _ranked_by(key)
    result = RadarResult(
        ref=ref,
        name=view.name,
        run_id=run_id,
        made_at=now,
        start=item.window.start,
        days=_days_since(item.window.start, now),
        ranked_by=ranked_by,
        considered=found.considered,
        picks=tuple(_pick(choice) for choice in choices),
    )
    run = Run(
        run_id=result.run_id,
        kind="radar",
        run_mode="basic" if key is None else "key",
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
        shortlist=[_entry(c, judged.get(c.paper_id)) for c in shortlist],
        picks=[pick.model_dump(mode="json") for pick in result.picks],
    )
    store.save_run(run, [Shown(c.candidate.paper_id, c.why, c.score, ranked_by) for c in choices])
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
    """A run for each target, or today's saved one if nothing has changed."""
    key = None
    if config.mode is Mode.KEY and not options.basic:
        assert config.llm is not None  # noqa: S101  (Config makes sure of it)
        # Built before anything is fetched, so that a missing key shows at once.
        key = _Key(
            LLM(config.llm, store),
            config.llm.provider,
            f"key:{config.llm.model_for('rerank')}",
        )
    midnight = _local_midnight(now)
    several = len(targets) > 1  # then one profile's problem doesn't end the others' runs
    skipped: list[str] = []
    results: dict[str, RadarResult] = {}
    pending: list[_Pending] = []
    for target in targets:
        try:
            _prepare_profile(target.root, now)
            view, _ = load_view(target.root, load_taxonomy(), store)
            if not (view.techniques or view.notes or view.seeds):
                raise RadarError(_EMPTY)
            mark = _fingerprint(store, config, target, options, _ranked_by(key))
        except (ProfileError, ScanError, RadarError) as error:
            if not several:
                raise
            skipped.append(_skipped(target.ref, error))
            continue
        if not options.again and (saved := store.find_run(target.ref, midnight, mark)):
            result = _saved_result(saved, target.ref, view.name, _ranked_by(key))
            if result is not None:
                results[target.ref] = result
                continue
        # Runs from today don't count: a rerun looks at the same papers.
        last = store.last_run(target.ref, before=midnight)
        window, days = make_window(config.radar.cadence, options.days, last, now)
        pending.append(_Pending(target, window, days, mark))
    if skipped and not (results or pending):
        raise RadarError("\n".join(skipped))

    warnings = tuple(skipped)
    stopped: str | None = None
    if pending:
        embedder, complete, brought = _bring_papers(
            store, config, pending, options, now=now, seeds=seeds, progress=progress
        )
        warnings += brought
        for number, item in enumerate(pending):
            try:
                results[item.target.ref], more = _match(
                    store, config, item, embedder, options, now, key=key, complete=complete
                )
            except LLMError as error:
                if not several:
                    raise
                stopped = str(error)
                left = ", ".join(later.target.ref for later in pending[number:])
                warnings += (f"Not run: {left}.",)
                break
            except (ProfileError, ScanError, RadarError) as error:
                if not several:
                    raise
                skipped.append(_skipped(item.target.ref, error))
                warnings += (skipped[-1],)
                continue
            warnings += more
    if skipped and not results and stopped is None:
        raise RadarError("\n".join(skipped))
    finished = tuple(results[target.ref] for target in targets if target.ref in results)
    return Outcome(finished, warnings, stopped)
