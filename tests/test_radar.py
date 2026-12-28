"""radar.py: one radar run in basic mode."""

import json
import shutil
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fake_net import FakeEmbedder, FakeNet, install, install_model, paper_id

from delta_radar import ingest, radar
from delta_radar.config import Config, LLMConfig, Mode, RadarConfig
from delta_radar.embed import MODEL_ID, EmbedError
from delta_radar.llm import LLMError, MissingKeyError
from delta_radar.match.work import Window
from delta_radar.profile.model import Profile, create_profile, load_scan, register, save_scan
from delta_radar.profile.repo_scan import RepoScan
from delta_radar.radar import (
    Options,
    Outcome,
    RadarError,
    Target,
    all_targets,
    current_target,
    make_window,
    run,
)
from delta_radar.sources.base import Paper, SourceError
from delta_radar.store import PaperText, Store

NOW = datetime(2030, 1, 31, 12, tzinfo=UTC)
WEEK = timedelta(days=7)
NAME = "SecretProjectName"
NO_MODEL = (
    "The matching model is not on this machine, so only technique names and seed papers "
    "were compared."
)
CONFIG = Config(categories=("cs.LG",), hf_daily=False, radar=RadarConfig(basic_min_score=0.5))


@pytest.fixture(autouse=True)
def _utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Local midnight is the same on every machine."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeNet:
    return install(monkeypatch)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "delta.db") as opened:
        yield opened


def _project(tmp_path: Path, folder: str = "project", **fields: Any) -> Target:
    root = tmp_path / folder
    root.mkdir(exist_ok=True)
    fields = {"name": NAME, "notes": "Things that I care about.", **fields}
    create_profile(root, Profile.model_validate(fields))
    return Target(register(root), root)


@pytest.fixture
def target(tmp_path: Path) -> Target:
    return _project(tmp_path)


def _edit(target: Target, old: str, new: str) -> None:
    path = target.root / ".delta/profile.yaml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def _run(
    store: Store,
    target: Target,
    now: datetime = NOW,
    config: Config = CONFIG,
    **options: Any,
) -> Outcome:
    return run(store, config, [target], Options(**options), now=now)


def _ids(outcome: Outcome) -> list[str]:
    [result] = outcome.results
    return [pick.paper_id for pick in result.picks]


def _day(now: datetime, ago: int = 0) -> str:
    return paper_id((now - timedelta(days=ago)).date())


def _add(store: Store, paper: str, *, days_ago: float = 1, seen: datetime = NOW, **fields: Any):
    fields = {
        "id": paper,
        "source": "arxiv",
        "title": "A paper",
        "abstract": "An abstract.",
        "published": NOW - timedelta(days=days_ago),
        **fields,
    }
    store.save_papers([Paper.model_validate(fields)], at=seen)


def _rows(store: Store, table: str) -> list[tuple]:
    return store._db.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608


# --- which profile ---


def test_the_profile_of_a_folder_inside_the_project(target: Target):
    deeper = target.root / "src"
    deeper.mkdir()

    found = current_target(deeper)

    assert found.ref == target.ref
    assert found.root.samefile(target.root)


def test_no_profile_here(tmp_path: Path):
    with pytest.raises(RadarError) as raised:
        current_target(tmp_path)

    assert str(raised.value) == "No profile here. Run dradar init in your project folder."


def test_a_cloned_repo_profile_is_not_used(tmp_path: Path):
    root = tmp_path / "cloned"
    root.mkdir()
    create_profile(root, Profile(name="theirs"))

    with pytest.raises(RadarError) as raised:
        current_target(root)

    assert str(raised.value) == "This project is not set up on this machine. Run dradar init."


# --- the window ---


@pytest.mark.parametrize(
    ("cadence", "days", "last_run", "window", "fetch"),
    [
        ("weekly", 3, NOW - WEEK, Window(NOW - timedelta(days=3)), 3),
        ("weekly", None, None, Window(NOW - WEEK), 7),
        ("daily", None, None, Window(NOW - WEEK), 7),
        # A later run: from the last run or one cadence back, whichever is earlier.
        ("weekly", None, NOW - timedelta(days=2), 7, 14),
        ("daily", None, NOW - timedelta(hours=2), 1, 8),
        ("daily", None, NOW - timedelta(days=2, hours=1), 2 + 1 / 24, 10),
        ("weekly", None, NOW - timedelta(days=90), 30, 37),
    ],
)
def test_what_is_new(
    cadence: str,
    days: int | None,
    last_run: datetime | None,
    window: Window | float,
    fetch: int,
):
    if not isinstance(window, Window):
        start = NOW - timedelta(days=window)
        window = Window(start, start - WEEK, last_run)

    assert make_window(cadence, days, last_run, NOW) == (window, fetch)


# --- one run ---


def test_a_first_run(store: Store, target: Target, net: FakeNet):
    outcome = _run(store, target)

    [result] = outcome.results
    assert _ids(outcome) == [_day(NOW), _day(NOW, 1), _day(NOW, 2)]
    assert (result.ref, result.name, result.ranked_by) == (target.ref, NAME, "basic")
    assert (result.start, result.days, result.considered) == (NOW - WEEK, 7, 7)
    assert (result.made_at, result.repeated) == (NOW, False)
    assert outcome.warnings == ()
    pick = result.picks[0]
    assert pick.why == "Close to your notes and techniques"
    assert (pick.title, pick.abstract) == (f"Paper of {NOW.date()}", "An abstract.")
    assert pick.score == 1.0
    assert len(net.asked()) == 8

    [row] = store._db.execute(
        "SELECT kind, run_mode, profile, params_json, shortlist_json FROM runs"
    ).fetchall()
    assert row[:3] == ("radar", "basic", target.ref)
    params = json.loads(row[3])
    assert params["days"] is None
    assert params["considered"] == 7
    assert params["fingerprint"]
    assert params["match"]["work"] == CONFIG.match.work
    assert params["radar"]["basic_min_score"] == 0.5
    shortlist = json.loads(row[4])
    assert len(shortlist) == 7
    assert set(shortlist[0]) == {"id", "base", "score", "parts", "matched"}
    assert len(_rows(store, "shown")) == 3


def test_the_shortlist_is_cut(store: Store, target: Target, net: FakeNet):
    for number in range(30):
        _add(store, f"2000.{number:05}")

    _run(store, target)

    [(shortlist,)] = store._db.execute("SELECT shortlist_json FROM runs").fetchall()
    assert len(json.loads(shortlist)) == radar.SHORTLIST == 20


def test_the_name_is_never_saved(store: Store, target: Target, net: FakeNet):
    _run(store, target)

    dump = "\n".join(store._db.iterdump())
    assert NAME not in dump
    assert f"'{target.ref}'" in dump


def test_the_second_run_of_a_day_is_the_same(store: Store, target: Target, net: FakeNet):
    first = _run(store, target)
    sent = len(net.requests)

    again = _run(store, target, NOW + timedelta(hours=1))

    assert len(net.requests) == sent
    [before], [after] = first.results, again.results
    assert after == before.model_copy(update={"repeated": True})
    assert len(_rows(store, "runs")) == 1


def test_again_makes_a_new_run(store: Store, target: Target, net: FakeNet):
    first = _run(store, target)

    second = _run(store, target, NOW + timedelta(hours=1), again=True)

    assert not second.results[0].repeated
    assert _ids(second) == _ids(first)  # shown today stays in
    assert len(_rows(store, "runs")) == 2


def test_a_changed_note_makes_a_new_run(store: Store, target: Target, net: FakeNet):
    _run(store, target)
    _edit(target, "Things that I care about.", "Other things.")

    second = _run(store, target)

    assert not second.results[0].repeated


@pytest.mark.parametrize(
    "change",
    [
        {"radar": RadarConfig(basic_min_score=0.6)},
        {"categories": ("cs.LG", "cs.CL")},
    ],
)
def test_changed_settings_make_a_new_run(
    store: Store, target: Target, net: FakeNet, change: dict[str, Any]
):
    _run(store, target)

    second = _run(store, target, config=CONFIG.model_copy(update=change))

    assert not second.results[0].repeated


@pytest.mark.parametrize("value", ["skip", "useful"])
def test_feedback_makes_a_new_run_without_that_paper(
    store: Store, target: Target, net: FakeNet, value: Any
):
    first = _run(store, target)
    chosen = _ids(first)[0]
    store.set_feedback(chosen, target.ref, value, NOW)

    second = _run(store, target)

    assert not second.results[0].repeated
    assert chosen not in _ids(second)
    assert second.results[0].considered == 6


def test_next_week_leaves_out_shown_seed_and_skipped_papers(
    store: Store, tmp_path: Path, net: FakeNet
):
    later = NOW + WEEK
    seed, skipped = _day(later), _day(later, 1)
    target = _project(tmp_path, seeds=(seed,))
    first = _run(store, target)
    _add(store, skipped)  # feedback is only about stored papers
    store.set_feedback(skipped, target.ref, "skip", NOW)

    second = _run(store, target, later)

    assert not set(_ids(second)) & {seed, skipped, *_ids(first)}
    assert len(_ids(second)) == 3


def test_a_paper_announced_late_is_offered_once(store: Store, tmp_path: Path, net: FakeNet):
    target = _project(tmp_path, trusted_authors=("Grace Hopper",))
    _run(store, target)
    late = "2000.00001"
    _add(store, late, days_ago=2, seen=NOW + timedelta(days=3), authors=("Grace Hopper",))

    second = _run(store, target, NOW + WEEK)
    third = _run(store, target, NOW + 2 * WEEK)

    assert _ids(second)[0] == late
    assert second.results[0].picks[0].trusted == ("author",)
    assert late not in _ids(third)


def test_a_days_run_does_not_move_the_window(store: Store, target: Target, net: FakeNet):
    _run(store, target)
    _run(store, target, NOW + timedelta(days=8), days=1)

    third = _run(store, target, NOW + timedelta(days=10))

    assert third.results[0].start == NOW


def test_what_cannot_be_read_from_the_profile_is_warned(store: Store, tmp_path: Path, net: FakeNet):
    target = _project(tmp_path, notes_files=["gone.md"])

    outcome = _run(store, target)

    assert outcome.warnings == (f"Profile {target.ref}: Skipped notes file 1: no such file.",)


def test_a_quiet_run_is_saved(store: Store, tmp_path: Path, net: FakeNet):
    # No paper mentions the technique, so likeness alone stays under the cut.
    target = _project(tmp_path, notes="", techniques={"reranking": 0.9})

    outcome = _run(store, target)
    again = _run(store, target)

    assert _ids(outcome) == []
    assert outcome.results[0].considered == 7
    assert len(_rows(store, "runs")) == 1
    assert _rows(store, "shown") == []
    assert again.results[0].repeated


def test_a_damaged_saved_run_is_made_again(store: Store, target: Target, net: FakeNet):
    _run(store, target)
    store._db.execute("UPDATE runs SET picks_json = ?", ('[{"paper_id": 1}]',))

    second = _run(store, target)

    assert not second.results[0].repeated
    assert len(second.results[0].picks) == 3


# --- when something is missing ---


def test_arxiv_down_with_stored_papers(store: Store, target: Target, net: FakeNet):
    _run(store, target)
    later = NOW + timedelta(days=1)
    net.arxiv_down = {(later - timedelta(days=ago)).date() for ago in range(20)}

    outcome = _run(store, target, later)

    [warning] = outcome.warnings
    assert warning.endswith(" Matched the papers already on this machine.")
    assert outcome.results[0].considered > 0


def test_arxiv_down_without_stored_papers(store: Store, target: Target, net: FakeNet):
    net.arxiv_down = {(NOW - timedelta(days=ago)).date() for ago in range(20)}

    with pytest.raises(SourceError):
        _run(store, target)

    assert _rows(store, "runs") == []


def test_no_fetch_sends_nothing(store: Store, target: Target, net: FakeNet):
    _add(store, "2000.00001")

    outcome = _run(store, target, fetch=False)

    assert net.requests == []
    assert outcome.results[0].considered == 1
    assert outcome.warnings == ()


def test_no_fetch_without_the_model(store: Store, target: Target, monkeypatch: pytest.MonkeyPatch):
    net = install(monkeypatch, fake_model=False)
    _add(store, "2000.00001")

    outcome = _run(store, target, fetch=False)

    assert net.requests == []
    assert outcome.warnings == (NO_MODEL,)
    assert outcome.results[0].considered == 1


@pytest.mark.parametrize("fetch", [True, False])
def test_a_model_that_cannot_run(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch, fetch: bool
):
    class Broken(FakeEmbedder):
        def embed(self, texts: Sequence[str]) -> np.ndarray:
            raise EmbedError("broken")

    monkeypatch.setattr(ingest, "Embedder", Broken)
    _add(store, "2000.00001")

    outcome = _run(store, target, fetch=fetch)

    assert outcome.warnings == (NO_MODEL,)
    assert outcome.results[0].considered >= 1


def test_a_model_that_fails_only_after_preparing(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    class Broken(FakeEmbedder):
        def embed(self, texts: Sequence[str]) -> np.ndarray:
            raise EmbedError("broken")

    monkeypatch.setattr(ingest, "Embedder", Broken)

    outcome = _run(store, target, fetch=False)  # nothing to prepare

    assert outcome.warnings == (NO_MODEL,)


@pytest.mark.parametrize("fake_model", [True, False])
def test_a_damaged_stored_vector_is_not_a_missing_model(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_model: bool
):
    install(monkeypatch, fake_model=fake_model)
    target = _project(tmp_path, seeds=("2001.00009",))
    _add(store, "2001.00009", title="The seed")
    text = PaperText("2001.00009", 1, "The seed", "An abstract.")
    store.save_embeddings(MODEL_ID, [(text, b"damaged")])

    with pytest.raises(RadarError) as raised:
        _run(store, target, fetch=False)

    assert str(raised.value) == (
        "A stored matching vector is damaged. To rebuild them, run: "
        'sqlite3 ~/.cache/delta/delta.db "DELETE FROM embeddings WHERE length(vector) != 1536", then dradar radar.'
    )
    assert _rows(store, "runs") == []


def test_an_empty_profile(store: Store, tmp_path: Path, net: FakeNet):
    target = _project(tmp_path, notes="")

    with pytest.raises(RadarError) as raised:
        _run(store, target)

    assert str(raised.value) == (
        "This profile is empty. Add a sentence to notes, or a few seed papers, "
        "in .delta/profile.yaml."
    )
    assert net.requests == []


def test_an_old_scan_is_made_again(store: Store, target: Target, net: FakeNet):
    old = NOW - timedelta(days=8)
    save_scan(target.root, RepoScan(files=99, complete=True, hits=()), at=old)

    _run(store, target)

    saved = load_scan(target.root)
    assert saved is not None
    assert saved[1] == NOW


def test_a_recent_scan_is_kept(store: Store, target: Target, net: FakeNet):
    recent = NOW - timedelta(days=6)
    save_scan(target.root, RepoScan(files=99, complete=True, hits=()), at=recent)

    _run(store, target)

    saved = load_scan(target.root)
    assert saved is not None
    assert saved[1] == recent


def test_agent_mode_runs_as_basic(store: Store, target: Target, net: FakeNet):
    config = CONFIG.model_copy(update={"mode": Mode.AGENT})

    assert _run(store, target, config=config).results[0].ranked_by == "basic"


def test_two_profiles_share_one_fetch(store: Store, tmp_path: Path, net: FakeNet):
    one = _project(tmp_path, "one")
    two = _project(tmp_path, "two")

    outcome = run(store, CONFIG, [one, two], Options(), now=NOW)

    assert [result.ref for result in outcome.results] == [one.ref, two.ref]
    assert len(net.asked()) == 8


# --- an incomplete run is not replayed ---


def test_a_no_fetch_run_on_an_empty_store_is_not_replayed(
    store: Store, target: Target, net: FakeNet
):
    empty = _run(store, target, fetch=False)

    fetched = _run(store, target)

    assert empty.results[0].considered == 0
    assert not fetched.results[0].repeated
    assert len(fetched.results[0].picks) == 3


def test_a_run_made_while_arxiv_was_down_is_not_replayed(
    store: Store, target: Target, net: FakeNet
):
    _add(store, "2000.00001")
    net.arxiv_down = {(NOW - timedelta(days=ago)).date() for ago in range(20)}
    _run(store, target)
    still_down = _run(store, target)
    net.arxiv_down = set()

    back = _run(store, target)

    assert not still_down.results[0].repeated
    assert still_down.warnings != ()  # said again
    assert not back.results[0].repeated
    assert back.warnings == ()
    assert _run(store, target).results[0].repeated


def test_a_run_made_without_the_model_is_not_replayed(
    store: Store, target: Target, monkeypatch: pytest.MonkeyPatch
):
    install(monkeypatch, fake_model=False)
    _add(store, "2000.00001")
    _run(store, target, fetch=False)
    monkeypatch.setattr(ingest, "model_ready", lambda: True)

    second = _run(store, target)

    assert not second.results[0].repeated
    assert second.warnings == ()


def test_the_days_saved_before_arxiv_failed_are_prepared(
    store: Store, target: Target, net: FakeNet
):
    net.arxiv_down = {(NOW - timedelta(days=5)).date()}

    outcome = _run(store, target)

    assert outcome.warnings != ()
    assert store.count_papers(NOW - WEEK) == 5
    assert store.count_to_embed(MODEL_ID) == 0


def test_a_model_failure_keeps_the_fetch_warnings(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    class Broken(FakeEmbedder):
        def embed(self, texts: Sequence[str]) -> np.ndarray:
            raise EmbedError("broken")

    monkeypatch.setattr(ingest, "Embedder", Broken)
    net.hf_down = True
    net.unknown = {"2001.00009"}
    _edit(target, "seeds: []", 'seeds: ["2001.00009"]')

    outcome = run(
        store,
        CONFIG.model_copy(update={"hf_daily": True}),
        [target],
        Options(),
        now=NOW,
        seeds=("2001.00009",),
    )

    hugging_face, seed, model = outcome.warnings
    assert hugging_face.startswith("Hugging Face")
    assert "2001.00009" in seed
    assert model == NO_MODEL


# --- an incomplete run does not move the window ---


def test_a_day_without_the_model_loses_no_paper(
    store: Store, tmp_path: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    class Broken(FakeEmbedder):
        def embed(self, texts: Sequence[str]) -> np.ndarray:
            raise EmbedError("broken")

    target = _project(tmp_path, trusted_authors=("Grace Hopper",))
    _run(store, target)
    paper = "2000.00001"
    _add(store, paper, days_ago=-1, seen=NOW + WEEK, authors=("Grace Hopper",))
    with monkeypatch.context() as broken:
        broken.setattr(ingest, "Embedder", Broken)
        assert paper not in _ids(_run(store, target, NOW + WEEK))

    third = _run(store, target, NOW + 2 * WEEK)

    assert third.results[0].start == NOW
    assert _ids(third)[0] == paper


def test_a_week_without_arxiv_does_not_move_the_window(store: Store, target: Target, net: FakeNet):
    _run(store, target)
    net.arxiv_down = {(NOW + WEEK - timedelta(days=ago)).date() for ago in range(30)}
    _run(store, target, NOW + WEEK)
    net.arxiv_down = set()

    third = _run(store, target, NOW + 2 * WEEK)

    assert third.results[0].start == NOW


def test_without_any_fetch_the_first_run_stays_the_start(
    store: Store, target: Target, net: FakeNet
):
    for weeks in (0, 1):
        _run(store, target, NOW + weeks * WEEK, fetch=False)

    third = _run(store, target, NOW + 2 * WEEK, fetch=False)

    assert third.results[0].start == NOW
    assert net.requests == []


# --- key mode ---

KEY = CONFIG.model_copy(update={"mode": Mode.KEY, "llm": LLMConfig(provider="anthropic")})
RANKED = "key:claude-haiku-5-5"


def test_a_key_mode_run(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    calls = install_model(monkeypatch)

    outcome = _run(store, target, config=KEY)

    [result] = outcome.results
    assert result.ranked_by == RANKED
    assert _ids(outcome) == [_day(NOW), _day(NOW, 1), _day(NOW, 2)]
    pick = result.picks[0]
    assert (pick.why, pick.why_is_local, pick.score) == ("It touches your work.", False, 2)
    assert len(calls) == 1
    body = calls[0].content.decode()
    assert "Things that I care about" in body  # the profile reaches the model
    assert NAME not in body  # its name never does
    [(mode, run_id, shortlist)] = store._db.execute(
        "SELECT run_mode, run_id, shortlist_json FROM runs"
    ).fetchall()
    assert (mode, run_id) == ("key", result.run_id)
    first = json.loads(shortlist)[0]
    assert (first["model_score"], first["why"]) == (2, "It touches your work.")
    assert store._db.execute("SELECT DISTINCT ranked_by FROM shown").fetchall() == [(RANKED,)]
    assert store._db.execute("SELECT run_id FROM usage").fetchall() == [(run_id,)]


def test_the_model_reads_only_the_shortlist(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    calls = install_model(monkeypatch)
    for number in range(30):
        _add(store, f"2000.{number:05}")

    _run(store, target, config=KEY)

    [call] = calls
    content = json.loads(call.content)["messages"][0]["content"]
    assert content.count("<paper id=") == radar.SHORTLIST


def test_only_papers_the_model_scores_high_are_shown(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    install_model(monkeypatch, {_day(NOW, 3): 2, _day(NOW): 1})

    assert _ids(_run(store, target, config=KEY)) == [_day(NOW, 3)]


def test_a_quiet_key_mode_run_is_saved(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    install_model(monkeypatch, 1)

    outcome = _run(store, target, config=KEY)

    assert _ids(outcome) == []
    assert len(_rows(store, "runs")) == 1
    assert _rows(store, "shown") == []


def test_no_candidates_no_model_call(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    calls = install_model(monkeypatch)

    outcome = _run(store, target, config=KEY, fetch=False)

    assert calls == []
    assert _ids(outcome) == []
    assert outcome.results[0].ranked_by == RANKED


def test_a_missing_key_stops_before_any_fetch(store: Store, target: Target, net: FakeNet):
    with pytest.raises(MissingKeyError):
        _run(store, target, config=KEY)

    assert net.requests == []
    assert _rows(store, "runs") == []


def test_a_failing_model_saves_nothing(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    with monkeypatch.context() as broken:
        # Too few papers judged: the model's answer can't be used.
        install_model(broken)
        broken.setattr(radar, "rerank", _fail_to_rank)
        with pytest.raises(LLMError):
            _run(store, target, config=KEY)
    assert _rows(store, "runs") == []
    assert _rows(store, "shown") == []

    install_model(monkeypatch)

    assert _ids(_run(store, target, config=KEY)) == [_day(NOW), _day(NOW, 1), _day(NOW, 2)]


def _fail_to_rank(*args: object, **kwargs: object) -> None:
    raise LLMError("no")


def test_basic_in_key_mode_calls_no_model(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    calls = install_model(monkeypatch)

    outcome = _run(store, target, config=KEY, basic=True)

    assert outcome.results[0].ranked_by == "basic"
    assert calls == []


def test_a_key_mode_run_is_replayed_without_a_call(
    store: Store, target: Target, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    calls = install_model(monkeypatch)
    basic = _run(store, target)

    first = _run(store, target, config=KEY)
    again = _run(store, target, config=KEY)

    assert not first.results[0].repeated  # a basic result is not the model's
    assert basic.results[0].ranked_by == "basic"
    assert again.results[0] == first.results[0].model_copy(update={"repeated": True})
    assert len(calls) == 1


# --- all profiles ---


def test_all_targets_skips_a_gone_and_a_broken_profile(tmp_path: Path):
    good = _project(tmp_path, "good")
    gone = _project(tmp_path, "gone")
    broken = _project(tmp_path, "broken")
    shutil.rmtree(gone.root)
    (broken.root / ".delta/profile.yaml").write_text("nonsense: 1\n", encoding="utf-8")

    targets, warnings = all_targets()

    assert [target.ref for target in targets] == [good.ref]
    assert warnings[0] == f"Skipped profile {gone.ref}: its folder is gone."
    assert warnings[1].startswith(f"Skipped profile {broken.ref}: .delta/profile.yaml: ")


def test_each_profile_has_its_own_exclusions(store: Store, tmp_path: Path, net: FakeNet):
    first = _project(tmp_path, "first")
    second = _project(tmp_path, "second")
    skipped = _day(NOW, 1)
    _add(store, skipped)
    store.set_feedback(skipped, first.ref, "skip", NOW)

    outcome = run(store, CONFIG, [first, second], Options(), now=NOW)

    one, two = outcome.results
    assert skipped not in [pick.paper_id for pick in one.picks]
    assert skipped in [pick.paper_id for pick in two.picks]
    assert len(net.asked()) == len(set(net.asked()))  # one fetch for both


def test_an_empty_profile_among_several_is_a_warning(store: Store, tmp_path: Path, net: FakeNet):
    empty = _project(tmp_path, "empty", notes="")
    full = _project(tmp_path, "full")

    outcome = run(store, CONFIG, [empty, full], Options(), now=NOW)

    assert [result.ref for result in outcome.results] == [full.ref]
    assert any(w.startswith(f"Skipped profile {empty.ref}: ") for w in outcome.warnings)
    assert outcome.stopped is None


def test_no_profile_that_can_run_is_an_error(store: Store, tmp_path: Path, net: FakeNet):
    targets = [_project(tmp_path, "a", notes=""), _project(tmp_path, "b", notes="")]

    with pytest.raises(RadarError) as raised:
        run(store, CONFIG, targets, Options(), now=NOW)

    assert targets[0].ref in str(raised.value)
    assert targets[1].ref in str(raised.value)
    assert net.requests == []


def test_a_model_error_keeps_what_is_finished(
    store: Store, tmp_path: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    targets = [_project(tmp_path, name) for name in ("a", "b", "c")]
    install_model(monkeypatch)
    ranked = radar.rerank
    calls: list[int] = []

    def rank_once(*args: Any, **kwargs: Any):
        calls.append(1)
        if len(calls) > 1:
            raise LLMError("The model broke.")
        return ranked(*args, **kwargs)

    monkeypatch.setattr(radar, "rerank", rank_once)

    outcome = run(store, KEY, targets, Options(), now=NOW)

    assert [result.ref for result in outcome.results] == [targets[0].ref]
    assert outcome.stopped == "The model broke."
    assert f"Not run: {targets[1].ref}, {targets[2].ref}." in outcome.warnings
    assert len(calls) == 2
    assert len(_rows(store, "runs")) == 1


def _fail_match_of(monkeypatch: pytest.MonkeyPatch, *refs: str) -> None:
    real = radar._candidates

    def candidates(*args: Any, **kwargs: Any):
        if args[2] in refs:
            raise RadarError("It broke.")
        return real(*args, **kwargs)

    monkeypatch.setattr(radar, "_candidates", candidates)


def test_one_profile_failing_to_match_does_not_end_the_others(
    store: Store, tmp_path: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    targets = [_project(tmp_path, name) for name in ("a", "b", "c")]
    _fail_match_of(monkeypatch, targets[1].ref)

    outcome = run(store, CONFIG, targets, Options(), now=NOW)

    assert [result.ref for result in outcome.results] == [targets[0].ref, targets[2].ref]
    assert f"Skipped profile {targets[1].ref}: It broke." in outcome.warnings


def test_no_profile_that_can_be_matched_is_an_error(
    store: Store, tmp_path: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
):
    targets = [_project(tmp_path, name) for name in ("a", "b")]
    _fail_match_of(monkeypatch, *(target.ref for target in targets))

    with pytest.raises(RadarError) as raised:
        run(store, CONFIG, targets, Options(), now=NOW)

    assert str(raised.value) == "\n".join(f"Skipped profile {t.ref}: It broke." for t in targets)
