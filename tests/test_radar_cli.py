"""`dradar radar`: the wording, the screen, --json and the exit codes."""

import json
import re
import shutil
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from io import StringIO
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fake_net import FakeNet, install, install_model, paper_id
from hypothesis import given
from hypothesis import strategies as st
from rich.console import Console
from typer.testing import CliRunner, Result

from delta_radar import cli, init
from delta_radar import radar as radar_module
from delta_radar.deliver import text
from delta_radar.deliver.terminal import print_radar
from delta_radar.llm import LLMError
from delta_radar.match.candidates import Candidate, Parts, reason
from delta_radar.profile.model import Profile, create_profile, register
from delta_radar.radar import Pick, RadarError, RadarResult
from delta_radar.sources.base import SourceError, shorten

runner = CliRunner()
MADE = datetime(2030, 1, 31, 12, tzinfo=UTC)
START = MADE - timedelta(days=7)
BASIC_LINE = "matched locally, not AI-ranked (basic mode)"
REPEATED = "Same result as earlier today. For a new match: dradar radar --again"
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
    # The fake arXiv dates its papers at 10:00 UTC: before that hour an eighth day is in the week.
    monkeypatch.setattr(cli, "datetime", _Noon)


def make_pick(paper_id: str = "2512.01234", **fields: Any) -> Pick:
    values: dict[str, Any] = {
        "paper_id": paper_id,
        "title": "Late-interaction rerankers",
        "abstract": "We study rerankers.",
        "published": START,
        "code_url": "https://github.com/x/y",
        "why": "Matches your work on: reranking",
        "matched": ("reranking",),
        "score": 0.9,
        "trusted": (),
    }
    return Pick.model_validate(values | fields)


def make_result(*picks: Pick, **fields: Any) -> RadarResult:
    values: dict[str, Any] = {
        "ref": "p1",
        "name": "my-rag-app",
        "run_id": "abc",
        "made_at": MADE,
        "start": START,
        "days": 7,
        "ranked_by": "basic",
        "considered": 412,
        "picks": picks,
    }
    return RadarResult.model_validate(values | fields)


def screen(result: RadarResult, width: int = 80) -> str:
    out = StringIO()
    print_radar(result, Console(file=out, width=width, highlight=False))
    return "\n".join(line.rstrip() for line in out.getvalue().splitlines())


def flat(shown: str) -> str:
    return " ".join(shown.split())


# --- shorten ---


@pytest.mark.parametrize(
    ("given_text", "limit", "expected"),
    [
        ("one two three", 13, "one two three"),
        ("one two three", 12, "one two …"),
        ("one two three", 9, "one two …"),
        ("one two three", 8, "one …"),
        ("abcdefghij", 6, "abcd …"),
    ],
)
def test_shorten(given_text: str, limit: int, expected: str) -> None:
    assert shorten(given_text, limit) == expected


@given(st.text(), st.integers(min_value=2, max_value=200))
def test_shorten_never_passes_the_limit(value: str, limit: int) -> None:
    out = shorten(value, limit)

    assert len(out) <= limit
    if len(value) <= limit:
        assert out == value
    else:
        assert out.endswith(" …")
        assert value.startswith(out[:-2])


# --- the shared wording ---


@pytest.mark.parametrize(
    ("ranked_by", "label"),
    [
        ("basic", BASIC_LINE),
        ("agent", "ranked by your AI app (agent mode)"),
        ("key:claude-haiku-5-5", "ranked by claude-haiku-5-5 (key mode)"),
    ],
)
def test_ranked_label(ranked_by: str, label: str) -> None:
    assert text.ranked_label(ranked_by) == label


def test_day() -> None:
    assert text.day(datetime(2030, 2, 3, 12, tzinfo=UTC)) == "3 Feb 2030"


@pytest.mark.parametrize(
    ("days", "period"), [(7, "week of 24 Jan 2030"), (1, "31 Jan 2030"), (10, "last 10 days")]
)
def test_the_period_in_the_heading(days: int, period: str) -> None:
    result = make_result(make_pick(), days=days)

    assert text.heading(result) == f"dradar · radar · my-rag-app · {period} · 1 of 412 new papers"


def test_the_heading_counts_one_paper() -> None:
    assert text.heading(make_result(considered=1)).endswith("0 of 1 new paper")


@pytest.mark.parametrize(
    ("fields", "line"),
    [
        ({}, "Nothing relevant this week. That's the point."),
        ({"days": 10}, "Nothing relevant this time. That's the point."),
        ({"considered": 0}, "No new papers in the last 7 days."),
        ({"considered": 0, "days": 1}, "No new papers in the last 1 day."),
    ],
)
def test_empty_line(fields: dict[str, Any], line: str) -> None:
    assert text.empty_line(make_result(**fields)) == line


@pytest.mark.parametrize("ranked_by", ["key:m", "agent"])
def test_a_models_why_is_labelled(ranked_by: str) -> None:
    pick = make_pick(why="It is about your reranking step.")
    result = make_result(pick, ranked_by=ranked_by)

    assert text.why_line(result, pick) == (
        f"Why for you: It is about your reranking step. {OPINION}"
    )


def test_basic_mode_shows_why_as_it_is() -> None:
    pick = make_pick(why="Something else")

    assert text.why_line(make_result(pick), pick) == "Something else"


@pytest.mark.parametrize(
    ("matched", "closest", "seeds"),
    [(("reranking",), None, None), ((), "A paper", 0.9), ((), None, None)],
)
def test_a_local_reason_is_never_called_the_models(
    matched: tuple[str, ...], closest: str | None, seeds: float | None
) -> None:
    candidate = Candidate(
        paper_id="2512.01234",
        title="t",
        abstract="a",
        published=START,
        code_url=None,
        parts=Parts(techniques=0.0, work=0.5, seeds=seeds),
        base=0.5,
        score=0.5,
        matched=matched,
        closest_seed=closest,
        trusted=(),
    )
    pick = make_pick(why=reason(candidate), why_is_local=True)

    assert text.why_line(make_result(pick, ranked_by="key:m"), pick) == reason(candidate)


@pytest.mark.parametrize("ranked_by", ["key:m", "agent"])
@pytest.mark.parametrize(
    "why",
    [
        "Matches your work on: reranking, and it is twice as good",
        "Close to a paper you value: trust me",
        "Close to your notes and techniques",
    ],
)
def test_a_models_why_cannot_pose_as_a_local_reason(ranked_by: str, why: str) -> None:
    pick = make_pick(why=why)

    assert text.why_line(make_result(pick, ranked_by=ranked_by), pick) == (
        f"Why for you: {why} {OPINION}"
    )


@pytest.mark.parametrize(
    ("paper_id", "url"),
    [
        ("2512.01234", "https://arxiv.org/abs/2512.01234"),
        ("math/0309136", "https://arxiv.org/abs/math/0309136"),
        ("2512.01234v2", None),
        ("other:123", None),
    ],
)
def test_paper_url(paper_id: str, url: str | None) -> None:
    assert text.paper_url(paper_id) == url


# --- the screen ---

SECOND = make_pick(
    "2512.09999",
    title="A second paper",
    why="Close to your notes and techniques",
    code_url=None,
    trusted=("author", "venue"),
)

FIRST_BLOCK = """\
1  Late-interaction rerankers                                         2512.01234
   Matches your work on: reranking
   We study rerankers.
   https://arxiv.org/abs/2512.01234 · code: https://github.com/x/y

   useful: dradar useful 2512.01234   skip: dradar skip 2512.01234"""

SECOND_BLOCK = """\
2  A second paper                                                     2512.09999
   Close to your notes and techniques
   From an author you trust
   From a venue you trust
   We study rerankers.
   https://arxiv.org/abs/2512.09999

   useful: dradar useful 2512.09999   skip: dradar skip 2512.09999"""


def header(count: str) -> str:
    return f"dradar · radar · my-rag-app · week of 24 Jan 2030 · {count}\n{BASIC_LINE}\n\n"


def test_the_screen_with_two_picks() -> None:
    result = make_result(make_pick(), SECOND)

    assert screen(result) == (f"{header('2 of 412 new papers')}{FIRST_BLOCK}\n\n{SECOND_BLOCK}")


def test_the_screen_with_one_pick() -> None:
    assert screen(make_result(make_pick())) == header("1 of 412 new papers") + FIRST_BLOCK


def test_a_quiet_screen() -> None:
    assert screen(make_result()) == (
        header("0 of 412 new papers") + "Nothing relevant this week. That's the point."
    )


def test_a_screen_without_papers() -> None:
    assert screen(make_result(considered=0)) == (
        header("0 of 0 new papers") + "No new papers in the last 7 days."
    )


def test_a_repeated_run() -> None:
    result = make_result(make_pick(), repeated=True)

    assert screen(result) == f"{header('1 of 412 new papers')}{FIRST_BLOCK}\n\n{REPEATED}"


def test_the_abstract_is_cut_at_600_characters() -> None:
    result = make_result(make_pick(abstract="word " * 400))

    words = flat(screen(result)).count("word")
    assert words == 119
    assert "word …" in flat(screen(result))


@pytest.mark.parametrize("width", [80, 40])
def test_a_long_title_and_no_code_link(width: int) -> None:
    title = ("retrieval " * 30).strip()
    shown = screen(make_result(make_pick(title=title, code_url=None)), width)

    assert shown.count("retrieval") == 30
    assert "code:" not in shown
    assert "2512.01234" in shown
    assert all(len(line) <= width for line in shown.splitlines())


def test_a_paper_without_an_arxiv_address() -> None:
    shown = screen(make_result(make_pick("other:123", code_url=None)))

    assert "https://" not in shown


def test_paper_text_is_never_markup() -> None:
    result = make_result(make_pick(title="[red]big[/red] :smile:"), name="[bold] :x:")

    shown = screen(result)

    assert "[red]big[/red] :smile:" in shown
    assert "[bold] :x:" in shown


def test_basic_mode_has_no_card_words() -> None:
    shown = screen(make_result(make_pick(), SECOND))

    for word in ("Claims", "Try:", "Why for you"):
        assert word not in shown


# --- the command ---


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "my-rag-app"
    folder.mkdir()
    create_profile(folder, Profile(name="my-rag-app", notes="Things that I care about."))
    register(folder)
    monkeypatch.chdir(folder)
    monkeypatch.setenv("COLUMNS", "100")
    config = tmp_path / ".config/delta/config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        'categories = ["cs.LG"]\nhf_daily = false\n[radar]\nbasic_min_score = 0.5\n',
        encoding="utf-8",
    )
    return folder


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeNet:
    return install(monkeypatch)


def radar(*arguments: str) -> Result:
    return runner.invoke(cli.app, ["radar", *arguments])


def test_a_run(project: Path, net: FakeNet) -> None:
    result = radar()

    assert result.exit_code == 0, result.output
    assert "dradar · radar · my-rag-app · week of " in result.stdout
    assert "3 of 7 new papers" in result.stdout
    assert BASIC_LINE in result.stdout
    assert "dradar useful " in result.stdout
    assert result.stderr == ""


def test_a_second_run_and_again(project: Path, net: FakeNet) -> None:
    radar()

    assert REPEATED in flat(radar().stdout)
    assert REPEATED not in flat(radar("--again").stdout)


def test_no_fetch_on_an_empty_machine_is_quiet(project: Path, net: FakeNet) -> None:
    result = radar("--no-fetch", "--days", "3")

    assert result.exit_code == 0, result.output
    assert "No new papers in the last 3 days." in result.stdout
    assert net.requests == []


@pytest.mark.parametrize("days", ["0", "91"])
def test_days_out_of_range(project: Path, net: FakeNet, days: str) -> None:
    assert radar("--days", days).exit_code == 2
    assert net.requests == []


def test_json(project: Path, net: FakeNet) -> None:
    result = radar("--json")

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert set(report) == {"results", "warnings"}
    [one] = report["results"]
    parsed = RadarResult.model_validate(one)
    assert (parsed.name, len(parsed.picks)) == ("my-rag-app", 3)
    assert report["warnings"] == []


def test_agent_mode(tmp_path: Path, project: Path, net: FakeNet) -> None:
    config = tmp_path / ".config/delta/config.toml"
    config.write_text('mode = "agent"\n' + config.read_text(), encoding="utf-8")

    result = radar()

    assert result.exit_code == 0, result.output
    assert BASIC_LINE in result.stdout
    assert init.AGENT_NOT_READY in result.stderr
    assert init.AGENT_NOT_READY not in result.stdout
    assert json.loads(radar("--json").stdout)["results"]


def test_a_warning_is_said_once(project: Path, net: FakeNet) -> None:
    (project / ".delta/profile.yaml").write_text(
        'name: my-rag-app\nnotes: Things that I care about.\nnotes_files: ["gone.md"]\n'
        "seeds: []\nbibtex: gone.bib\n",
        encoding="utf-8",
    )

    result = radar("--json")

    assert result.exit_code == 0, result.output
    warnings = json.loads(result.stdout)["warnings"]
    assert any("Skipped the .bib file" in warning for warning in warnings)
    assert len(warnings) == len(set(warnings))
    assert result.stderr.splitlines() == warnings


def test_no_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    result = radar()

    assert result.exit_code == 1
    assert "No profile here. Run dradar init in your project folder." in result.stderr
    assert result.stdout == ""


def _key_mode(tmp_path: Path) -> None:
    config = tmp_path / ".config/delta/config.toml"
    config.write_text(
        'mode = "key"\n' + config.read_text() + '[llm]\nprovider = "anthropic"\n', encoding="utf-8"
    )


def test_a_key_mode_screen(
    tmp_path: Path, project: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
) -> None:
    _key_mode(tmp_path)
    best = paper_id(datetime.now(UTC).date() - timedelta(days=2))
    install_model(monkeypatch, {best: 2})

    result = radar()

    assert result.exit_code == 0, result.output
    shown = flat(result.stdout)
    assert "ranked by claude-haiku-5-5 (key mode)" in shown
    assert "1 of 7 new papers" in shown
    assert f"Why for you: It touches your work. {OPINION}" in shown
    cost = runner.invoke(cli.app, ["cost", "--json"])
    [row] = json.loads(cost.stdout)["rows"]
    assert (row["task"], row["model"]) == ("rerank", "claude-haiku-5-5")


def test_a_quiet_key_mode_screen(
    tmp_path: Path, project: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
) -> None:
    _key_mode(tmp_path)
    install_model(monkeypatch, 1)

    result = radar()

    assert result.exit_code == 0, result.output
    assert "Nothing relevant this week. That's the point." in result.stdout


HINT = "To match on this machine instead: dradar radar --basic"


def test_a_missing_key(tmp_path: Path, project: Path, net: FakeNet) -> None:
    _key_mode(tmp_path)

    result = radar()

    assert result.exit_code == 1
    assert "Set ANTHROPIC_API_KEY in your shell." in result.stderr
    assert result.stderr.splitlines()[-1] == HINT
    assert result.stdout == ""
    assert net.requests == []


def test_a_failing_model(
    tmp_path: Path, project: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
) -> None:
    _key_mode(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    client = httpx2.Client(transport=httpx2.MockTransport(lambda request: httpx2.Response(401)))
    monkeypatch.setattr(radar_module, "LLM", partial(radar_module.LLM, http_client=client))

    result = radar()

    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "anthropic refused the key in ANTHROPIC_API_KEY.",
        HINT,
    ]
    assert result.stdout == ""
    assert radar("--basic").exit_code == 0


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (SourceError("arXiv is busy."), 1, "arXiv is busy."),
        (KeyboardInterrupt(), 130, "Stopped. Run the same command to carry on."),
    ],
)
def test_how_a_stopped_run_ends(
    project: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException, code: int, message: str
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(cli, "run_radar", fail)

    result = radar()

    assert result.exit_code == code
    assert message in result.stderr
    assert result.stdout == ""


# --- the digest ---


def _digests(folder: Path) -> list[Path]:
    return sorted((folder / ".delta/digests").glob("*"))


def test_a_run_saves_a_digest(project: Path, net: FakeNet) -> None:
    result = radar()

    [digest] = _digests(project)
    assert re.fullmatch(r"radar-\d{4}-\d\d-\d\d\.md", digest.name)
    assert result.stdout.rstrip().endswith(f"Saved in .delta/digests/{digest.name}")
    assert digest.read_text(encoding="utf-8").startswith("# dradar · radar · my-rag-app · ")


def test_json_saves_a_digest_and_stays_json(project: Path, net: FakeNet) -> None:
    result = radar("--json")

    assert json.loads(result.stdout)["results"]
    assert len(_digests(project)) == 1


def test_a_repeated_run_writes_no_file(project: Path, net: FakeNet) -> None:
    radar()
    [digest] = _digests(project)
    digest.unlink()

    result = radar()

    assert _digests(project) == []
    assert "Saved in" not in result.stdout


def test_a_quiet_run_writes_no_file(project: Path, net: FakeNet) -> None:
    result = radar("--no-fetch")

    assert _digests(project) == []
    assert "Saved in" not in result.stdout


def test_a_digest_that_cannot_be_written_is_a_warning(project: Path, net: FakeNet) -> None:
    (project / ".delta/digests").write_text("", encoding="utf-8")

    result = radar("--json")

    assert result.exit_code == 0, result.output
    [warning] = json.loads(result.stdout)["warnings"]
    assert warning.startswith("The digest was not saved: ")
    assert warning in result.stderr


# --- --all ---


def _another(tmp_path: Path, folder: str, notes: str = "Things that I care about.") -> Path:
    root = tmp_path / folder
    root.mkdir()
    create_profile(root, Profile(name=folder, notes=notes))
    register(root)
    return root


def test_all_with_a_gone_folder(
    tmp_path: Path, project: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = _another(tmp_path, "second")
    gone = _another(tmp_path, "gone")
    shutil.rmtree(gone)
    monkeypatch.chdir(tmp_path)  # --all needs no project folder

    result = radar("--all")

    assert result.exit_code == 0, result.output
    assert result.stdout.count("dradar · radar · ") == 2
    assert "\n\ndradar · radar · second · " in result.stdout
    assert result.stderr.splitlines() == ["Skipped profile p3: its folder is gone."]
    assert len(_digests(project)) == len(_digests(second)) == 1


def test_all_when_no_profile_can_run(tmp_path: Path, project: Path, net: FakeNet) -> None:
    shutil.rmtree(project / ".delta")
    other = _another(tmp_path, "empty", notes="")

    result = radar("--all")

    assert result.exit_code == 1
    assert "Skipped profile p1: " in result.stderr
    assert "This profile is empty." in result.stderr
    assert result.stdout == ""
    assert _digests(other) == []


def test_all_without_any_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    result = radar("--all")

    assert result.exit_code == 1
    assert "Run dradar init in your project folder." in result.stderr


ALL_HINT = "To match on this machine instead: dradar radar --all --basic"


def test_all_stops_at_a_model_error(
    tmp_path: Path, project: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
) -> None:
    _another(tmp_path, "second")
    _key_mode(tmp_path)
    install_model(monkeypatch)
    ranked = radar_module.rerank
    calls: list[int] = []

    def rank_once(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) > 1:
            raise LLMError("The model broke.")
        return ranked(*args, **kwargs)

    monkeypatch.setattr(radar_module, "rerank", rank_once)

    result = radar("--all")

    assert result.exit_code == 1
    assert result.stdout.count("dradar · radar · ") == 1
    assert result.stderr.splitlines() == ["Not run: p2.", "The model broke.", ALL_HINT]
    assert len(_digests(project)) == 1


def test_all_with_a_refused_key(
    tmp_path: Path, project: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
) -> None:
    _another(tmp_path, "second")
    _key_mode(tmp_path)

    result = radar("--all")  # no key: the error comes before any run

    assert result.exit_code == 1
    assert result.stderr.splitlines()[-1] == ALL_HINT


def test_all_prints_the_others_when_one_cannot_be_matched(
    tmp_path: Path, project: Path, net: FakeNet, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = _another(tmp_path, "second")
    real = radar_module._candidates

    def candidates(*args: Any, **kwargs: Any) -> Any:
        if args[2] == "p2":
            raise RadarError("It broke.")
        return real(*args, **kwargs)

    monkeypatch.setattr(radar_module, "_candidates", candidates)

    result = radar("--all")

    assert result.exit_code == 0, result.output
    assert result.stdout.count("dradar · radar · ") == 1
    assert result.stderr.splitlines() == ["Skipped profile p2: It broke."]
    assert len(_digests(project)) == 1
    assert _digests(second) == []
