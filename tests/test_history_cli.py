"""`dradar history`, `find`, `useful`, `skip`."""

import json
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fake_net import FakeNet, install
from typer.testing import CliRunner, Result

from delta_radar import cli, ingest
from delta_radar.match.candidates import WORK_RANGE
from delta_radar.profile.model import Profile, create_profile, register
from delta_radar.sources.base import Paper
from delta_radar.store import Run, Shown, Store

runner = CliRunner()
FIRST = "2512.01234"
SECOND = "2512.09999"
OPINION = "(model's opinion, not checked against the paper)"


@pytest.fixture(autouse=True)
def _utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


class _Noon(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> "_Noon":
        return super().now(tz).replace(hour=12, minute=0, second=0, microsecond=0)


@pytest.fixture(autouse=True)
def _at_noon(monkeypatch: pytest.MonkeyPatch) -> None:
    # The fake arXiv dates its papers at 10:00 UTC, and --days must not depend on the hour.
    monkeypatch.setattr(cli, "datetime", _Noon)
    monkeypatch.setenv("COLUMNS", "120")


def _now() -> datetime:
    return _Noon.now(UTC)


def _project(tmp_path: Path, folder: str, name: str) -> Path:
    root = tmp_path / folder
    root.mkdir()
    create_profile(root, Profile(name=name, notes="Things that I care about."))
    register(root)
    return root


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = _project(tmp_path, "my-rag-app", "my-rag-app")
    monkeypatch.chdir(root)
    config = tmp_path / ".config/delta/config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        'categories = ["cs.LG"]\nhf_daily = false\n[radar]\nbasic_min_score = 0.5\n',
        encoding="utf-8",
    )
    return root


def _save(
    paper_id: str,
    *,
    title: str = "Late-interaction rerankers",
    why: str = "Matches your work on: reranking",
    profile: str = "p1",
    ago: int = 0,
    ranked_by: str = "basic",
) -> None:
    at = _now() - timedelta(days=ago)
    paper = Paper(id=paper_id, source="arxiv", title=title, abstract="An abstract.", published=at)
    run = Run(
        run_id=f"{paper_id}-{profile}-{ago}",
        kind="radar",
        run_mode="basic",
        profile=profile,
        created_at=at,
        params={},
        shortlist=[],
        picks=[],
    )
    with Store() as store:
        store.save_papers([paper], at=at)
        store.save_run(run, [Shown(paper_id, why, 0.5, ranked_by)])


def dradar(*arguments: str) -> Result:
    return runner.invoke(cli.app, list(arguments))


def flat(result: Result) -> str:
    return " ".join(result.stdout.split())


def _day(ago: int = 0) -> str:
    moment = _now() - timedelta(days=ago)
    return f"{moment.day} {moment:%b %Y}"


def _feedback(profile: str = "p1") -> dict[str, str]:
    with Store() as store:
        return dict(store.feedback(profile))


# --- history and find ---


def test_the_screen(project: Path) -> None:
    _save(FIRST)
    assert dradar("useful", FIRST).exit_code == 0

    result = dradar("history")

    assert result.exit_code == 0, result.output
    lines = [line.rstrip() for line in result.stdout.splitlines()]
    column = " " * (len(_day()) + 2)
    assert lines == [
        "dradar · history · 1 paper",
        "",
        f"{_day()}  {FIRST}  Late-interaction rerankers",
        f"{column}my-rag-app · Matches your work on: reranking · basic mode · useful",
    ]


@pytest.mark.parametrize(
    ("ranked_by", "tag"), [("key:claude-haiku-5-5", "key mode"), ("agent", "agent mode")]
)
def test_a_models_why_is_labelled(project: Path, ranked_by: str, tag: str) -> None:
    _save(FIRST, why="It touches your work.", ranked_by=ranked_by)

    shown = flat(dradar("history"))

    assert f"Why for you: It touches your work. {OPINION} · {tag}" in shown


def test_newest_first_and_the_count(project: Path) -> None:
    _save(FIRST, ago=3)
    _save(SECOND, title="A second paper")

    shown = flat(dradar("history"))

    assert shown.startswith("dradar · history · 2 papers")
    assert shown.index(SECOND) < shown.index(FIRST)


def test_nothing_shown_yet(project: Path) -> None:
    result = dradar("history")

    assert result.exit_code == 0, result.output
    assert result.stdout == "Nothing shown yet. Run dradar radar.\n"


@pytest.mark.parametrize(
    "arguments",
    [
        ("find", "quokka"),
        ("history", "--useful"),
        ("history", "--skipped"),
        ("history", "--days", "1"),
        ("history", "--profile", "p9"),
    ],
)
def test_no_paper_matches(project: Path, arguments: tuple[str, ...]) -> None:
    _save(FIRST, ago=5)

    result = dradar(*arguments)

    assert result.exit_code == 0, result.output
    assert result.stdout == "No paper matches.\n"


def test_days(project: Path) -> None:
    _save(FIRST, ago=5)
    _save(SECOND)

    assert FIRST not in dradar("history", "--days", "2").stdout
    assert SECOND in dradar("history", "--days", "2").stdout
    assert FIRST in dradar("find", "rerankers", "--days", "6").stdout
    assert dradar("history", "--days", "999999999").exit_code == 0


@pytest.mark.parametrize("days", ["0", "-1", "x"])
@pytest.mark.parametrize("command", [("history",), ("find", "a")])
def test_bad_days(project: Path, command: tuple[str, ...], days: str) -> None:
    assert dradar(*command, "--days", days).exit_code == 2


def test_useful_and_skipped_filters(project: Path) -> None:
    _save(FIRST)
    _save(SECOND, title="A second paper")
    dradar("useful", FIRST)
    dradar("skip", SECOND)

    useful = flat(dradar("history", "--useful"))
    skipped = flat(dradar("find", "interaction", "--skipped"))
    assert FIRST in useful
    assert SECOND not in useful
    assert skipped == "No paper matches."
    assert "basic mode · skipped" in flat(dradar("history", "--skipped"))


def test_both_filters(project: Path) -> None:
    result = dradar("history", "--useful", "--skipped")

    assert result.exit_code == 1
    assert result.stderr == "Use --useful or --skipped, not both.\n"


def test_words_without_a_letter(project: Path) -> None:
    result = dradar("find", "!!")

    assert result.exit_code == 1
    assert result.stderr == "Give at least one word to search for.\n"


def test_paper_text_is_never_markup(project: Path) -> None:
    _save(FIRST, title="[red]big[/red] :smile:", why="[bold] :x:")

    shown = dradar("history").stdout

    assert "[red]big[/red] :smile:" in shown
    assert "[bold] :x:" in shown


def test_json(project: Path) -> None:
    _save(FIRST)

    result = dradar("history", "--json")

    assert result.exit_code == 0, result.output
    [paper] = json.loads(result.stdout)["papers"]
    assert paper["paper_id"] == FIRST
    assert (paper["profile"], paper["name"]) == ("p1", "my-rag-app")
    assert paper["feedback"] is None
    assert json.loads(dradar("find", "quokka", "--json").stdout) == {"papers": []}


def test_the_profile_filter(tmp_path: Path, project: Path) -> None:
    _project(tmp_path, "other", "other-app")
    _save(FIRST)
    _save(SECOND, profile="p2")

    for wanted in ("p2", "other-app"):
        shown = dradar("history", "--profile", wanted).stdout
        assert SECOND in shown
        assert FIRST not in shown


def test_a_name_used_twice(tmp_path: Path, project: Path) -> None:
    _project(tmp_path, "other", "other-app")
    _project(tmp_path, "copy", "my-rag-app")

    result = dradar("history", "--profile", "my-rag-app")

    assert result.exit_code == 1
    assert result.stderr == "Two profiles have this name. Use one of: p1, p3.\n"


def test_an_unknown_name(project: Path) -> None:
    result = dradar("history", "--profile", "nope")

    assert result.exit_code == 1
    assert result.stderr == "No profile has this name.\n"


def test_a_folder_that_is_gone_shows_its_ref(tmp_path: Path, project: Path) -> None:
    other = _project(tmp_path, "other", "other-app")
    _save(FIRST, profile="p2")
    other.rename(tmp_path / "moved")

    assert "p2 · Matches" in dradar("history").stdout


# --- useful and skip ---


def test_the_answers_and_the_last_value_wins(project: Path) -> None:
    _save(FIRST)

    useful = dradar("useful", FIRST)
    assert useful.stdout == "Marked useful. Papers close to it will rank higher.\n"
    assert _feedback() == {FIRST: "useful"}

    skipped = dradar("skip", f"https://arxiv.org/abs/{FIRST}v2")
    assert skipped.stdout == "Skipped. It won't be shown again.\n"
    assert _feedback() == {FIRST: "skip"}


@pytest.mark.parametrize("unknown", [SECOND, "not-an-id"])
def test_a_paper_never_shown_saves_nothing(project: Path, unknown: str) -> None:
    _save(FIRST)

    result = dradar("skip", FIRST, unknown)

    assert result.exit_code == 1
    assert result.stderr == f"dradar has not shown you {unknown}.\n"
    assert result.stdout == ""
    assert _feedback() == {}


def test_not_shown_in_the_named_profile(tmp_path: Path, project: Path) -> None:
    _project(tmp_path, "other", "other-app")
    _save(FIRST)

    result = dradar("useful", FIRST, "--profile", "p2")

    assert result.exit_code == 1
    assert result.stderr == f"dradar has not shown you {FIRST}.\n"


def test_this_folders_profile_comes_first(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = _project(tmp_path, "other", "other-app")
    _save(FIRST)
    _save(FIRST, profile="p2")

    monkeypatch.chdir(other)
    assert dradar("skip", FIRST).exit_code == 0

    assert (_feedback("p1"), _feedback("p2")) == ({}, {FIRST: "skip"})


def test_the_only_profile_it_was_shown_in(tmp_path: Path, project: Path) -> None:
    _project(tmp_path, "other", "other-app")
    _save(FIRST, profile="p2")

    assert dradar("skip", FIRST).exit_code == 0

    assert _feedback("p2") == {FIRST: "skip"}


def test_shown_in_more_than_one_profile(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _project(tmp_path, "other", "other-app")
    _save(FIRST)
    _save(FIRST, profile="p2")
    monkeypatch.chdir(tmp_path)

    result = dradar("skip", FIRST)

    assert result.exit_code == 1
    assert result.stderr == "Shown in more than one profile. Add --profile p1 or p2.\n"
    assert (_feedback("p1"), _feedback("p2")) == ({}, {})
    assert dradar("skip", FIRST, "--profile", "other-app").exit_code == 0
    assert _feedback("p2") == {FIRST: "skip"}


# --- with a real radar run ---


class _Embedder:
    """The notes point one way, papers only partly that way, and all papers the same way."""

    # Three quarters up the range: close enough to be picked, with room to rise.
    CLOSE = WORK_RANGE[0] + 0.75 * (WORK_RANGE[1] - WORK_RANGE[0])

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        rows = np.zeros((len(texts), 384), np.float32)
        for row, text in zip(rows, texts, strict=True):
            paper = (self.CLOSE, (1 - self.CLOSE**2) ** 0.5)
            row[:2] = paper if "abstract" in text else (1.0, 0.0)
        return rows


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeNet:
    net = install(monkeypatch)
    monkeypatch.setattr(ingest, "Embedder", _Embedder)
    return net


def _picks(*arguments: str) -> dict[str, dict[str, Any]]:
    result = dradar("radar", "--json", *arguments)
    assert result.exit_code == 0, result.output
    [one] = json.loads(result.stdout)["results"]
    return {pick["paper_id"]: pick for pick in one["picks"]}


def test_find_a_paper_by_a_word_in_its_why_line(project: Path, net: FakeNet) -> None:
    picks = _picks()
    first = next(iter(picks.values()))
    word = first["why"].split()[-1]
    assert word.lower() not in (first["title"] + first["abstract"]).lower()

    result = dradar("find", word)

    assert result.exit_code == 0, result.output
    assert first["paper_id"] in result.stdout
    assert first["why"] in flat(result)


def test_a_skipped_paper_is_gone_from_the_next_run(project: Path, net: FakeNet) -> None:
    skipped = next(iter(_picks()))

    assert dradar("skip", skipped).exit_code == 0

    again = _picks()
    assert again
    assert skipped not in again


def test_after_useful_a_similar_paper_scores_higher(project: Path, net: FakeNet) -> None:
    before = _picks()
    useful, other = list(before)[:2]

    assert dradar("useful", useful).exit_code == 0

    after = _picks()
    assert useful not in after
    assert after[other]["score"] > before[other]["score"]


def test_history_lists_every_paper_past_a_hundred(project: Path):
    for number in range(101):
        _save(f"2512.{number:05}")

    listed = json.loads(runner.invoke(cli.app, ["history", "--json"]).stdout)

    assert len(listed["papers"]) == 101
    assert "101 papers" in runner.invoke(cli.app, ["history"]).stdout


@pytest.mark.parametrize("given", ["", "\udcff", "x" * 500])
def test_text_that_is_no_id_is_refused_briefly(project: Path, given: str):
    result = runner.invoke(cli.app, ["useful", given])

    assert result.exit_code == 1
    assert "dradar has not shown you" in result.stderr
    assert len(result.stderr) < 200
