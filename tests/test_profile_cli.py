"""`dradar profile`: what it shows about a project, and what it says a model may see."""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_net import install
from typer.testing import CliRunner, Result

from delta_radar.cli import app
from delta_radar.profile.model import load_scan, profile_path, register, scan_path
from delta_radar.sources.base import Paper
from delta_radar.store import Store

runner = CliRunner()

SEEN = (
    "A model may see the technique names and weights, notes, seed titles and trusted names "
    "shown here. Nothing else."
)
CHANGE = "To change this, edit .delta/profile.yaml. Your weights win, and 0 hides a technique."


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    install(monkeypatch)
    folder = tmp_path / "code" / "my-rag-app"
    folder.mkdir(parents=True)
    (folder / "rank.py").write_text(
        "from sentence_transformers import CrossEncoder\n", encoding="utf-8"
    )
    monkeypatch.chdir(folder)
    monkeypatch.setenv("COLUMNS", "80")
    return folder


def write(folder: Path, **fields: object) -> None:
    (folder / ".delta").mkdir(exist_ok=True)
    lines = [
        f"{key}: {json.dumps(value)}" for key, value in ({"name": "my-rag-app"} | fields).items()
    ]
    profile_path(folder).write_text("\n".join(lines) + "\n", encoding="utf-8")


def add_paper(paper_id: str, title: str, *, age: int = 1) -> None:
    published = datetime.now(UTC) - timedelta(days=age)
    paper = Paper(
        id=paper_id,
        version=1,
        title=title,
        abstract="An abstract.",
        source="arxiv",
        authors=("Ada Lovelace",),
        categories=("cs.CL",),
        published=published,
    )
    with Store() as store:
        store.save_papers([paper], at=published)


def show(*arguments: str) -> Result:
    return runner.invoke(app, ["profile", *arguments])


def ok(result: Result) -> str:
    assert result.exit_code == 0, result.output
    return result.stdout


def flat(text: str) -> str:
    return " ".join(text.split())


def test_the_whole_view(project: Path) -> None:
    add_paper("2106.09685", "LoRA: Low-Rank Adaptation")
    add_paper("2611.00001", "Reranking with a cross-encoder")
    add_paper("2611.00002", "An old paper on reranking", age=40)
    write(
        project,
        notes="speeding up reranking",
        seeds=["2106.09685"],
        trusted_authors=["Ada Lovelace"],
        trusted_venues=["NeurIPS"],
        techniques={"state space tokenizer": 0.7},
    )
    register(project)

    out = ok(show("--rescan"))

    lines = [line.rstrip() for line in out.splitlines()]
    assert lines[0] == "dradar · profile · my-rag-app · p1"
    today = datetime.now().astimezone()
    assert lines[1] == f"1 file read on {today.day} {today:%b %Y}"
    header = next(line for line in lines if "Technique" in line)
    assert header.split() == ["Technique", "Weight", "Why", "Papers"]
    row = next(line for line in lines if line.startswith("  Reranking"))
    assert row.split()[-1] == "1"  # the 40-day-old paper is not counted
    assert "notes" in row
    assert "your weight" in next(line for line in lines if "state space" in line)
    assert "Notes    speeding up reranking" in lines
    assert "Seeds    LoRA: Low-Rank Adaptation (2106.09685)" in lines
    assert "Trusted  Ada Lovelace · NeurIPS" in lines
    assert CHANGE in flat(out)
    assert flat(out).endswith(SEEN)
    assert max(map(len, lines)) <= 80


def test_without_papers_scan_or_registration(project: Path) -> None:
    write(project)

    out = ok(show())

    assert out.splitlines()[0] == "dradar · profile · my-rag-app"
    assert "Not scanned yet. Run: dradar profile --rescan" in out
    assert "No techniques yet." in out
    assert "Papers" not in out
    assert "Notes    none" in out
    assert "Seeds    none" in out
    assert "Trusted  none" in out


def test_the_papers_column_is_left_out_without_papers(project: Path) -> None:
    write(project)
    out = ok(show("--rescan"))
    assert "Reranking" in out
    assert "Papers" not in out


def test_file_text_is_never_markup(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    (project / "refs.bib").write_text(
        "@misc{a, title={[red]Loud[/red] [link=e]x[/link] :smile: [/]}}\n",
        encoding="utf-8",
    )
    write(
        project,
        notes="[red] stays [bold]",
        bibtex="refs.bib",
        trusted_authors=["[/] Ada"],
        trusted_venues=["[blink]V"],
    )

    out = ok(show())

    assert "[red] stays [bold]" in out
    assert "[red]Loud[/red]" in out
    assert ":smile:" in out
    assert "[/] Ada · [blink]V" in out
    assert "\x1b" not in out


def test_notes_are_shown_as_a_model_gets_them(project: Path) -> None:
    write(project, notes="faster reranking in `secret_scorer` for /home/ada/x.py")
    out = ok(show())
    assert "faster reranking" in out
    assert "secret_scorer" not in out
    assert "/home/ada" not in out


def test_long_names_wrap_at_80_columns(project: Path) -> None:
    term = "very long " * 5 + "technique"
    write(project, techniques={term: 0.9}, trusted_venues=["V" * 80])
    out = ok(show())
    assert max(map(len, out.splitlines())) <= 80
    assert "…" not in out
    assert out.count("V") >= 80


def test_rescan_leaves_the_profile_alone(project: Path) -> None:
    write(project, notes="x")
    before = profile_path(project).read_bytes()
    assert not scan_path(project).exists()

    ok(show("--rescan"))

    assert profile_path(project).read_bytes() == before
    assert scan_path(project).exists()


def test_from_a_folder_below(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(project)
    (project / "sub").mkdir()
    monkeypatch.chdir(project / "sub")
    assert ok(show()).startswith("dradar · profile · my-rag-app\n")


def test_json(project: Path) -> None:
    add_paper("2611.00001", "Reranking with a cross-encoder")
    write(project, notes="reranking")
    register(project)

    data = json.loads(ok(show("--rescan", "--json")))

    assert data["ref"] == "p1"
    assert data["name"] == "my-rag-app"
    assert data["scanned_files"] == 1
    assert data["papers"]["reranking"] == 1
    assert data["techniques"][0]["slug"]


def test_json_without_papers(project: Path) -> None:
    write(project)
    data = json.loads(ok(show("--json")))
    assert data["ref"] is None
    assert data["papers"] is None


def test_no_profile(project: Path) -> None:
    result = show()
    assert result.exit_code == 1
    assert result.stderr == "No profile here. Run dradar init in your project folder.\n"
    assert result.stdout == ""


def test_a_broken_profile(project: Path) -> None:
    write(project, seeds=["DRADARCANARY"])
    result = show()
    assert result.exit_code == 1
    assert "seeds: not an arXiv ID" in result.stderr
    assert "DRADARCANARY" not in result.output


def test_warnings_go_to_stderr(project: Path) -> None:
    write(project, notes_files=["gone.md"])
    result = show("--json")
    assert result.exit_code == 0
    assert "Skipped notes file 1" in result.stderr
    json.loads(result.stdout)


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="TZ can only be set on Unix")
@pytest.mark.parametrize(
    ("zone", "when"),
    [("EST5", "0001-01-01T00:00:00Z"), ("IST-5:30", "9999-12-31T23:59:59Z")],
)
def test_a_scan_date_that_no_time_zone_can_show(
    project: Path, monkeypatch: pytest.MonkeyPatch, zone: str, when: str
) -> None:
    write(project)
    scan = {"files": 1, "complete": True, "hits": []}
    scan_path(project).write_text(json.dumps({"at": when, "scan": scan}), encoding="utf-8")
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        assert load_scan(project) is None
        assert "Not scanned yet." in ok(show())
    finally:
        monkeypatch.undo()
        time.tzset()
