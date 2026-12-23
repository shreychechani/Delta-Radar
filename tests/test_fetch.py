"""`dradar fetch`: what it prints and how it ends."""

import json
import shutil
from pathlib import Path

import pytest
from fake_net import FakeNet, install
from typer.testing import CliRunner

from delta_radar import cli, ingest
from delta_radar.cli import app
from delta_radar.embed import EmbedError
from delta_radar.ingest import FetchReport
from delta_radar.profile.model import register

runner = CliRunner()


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeNet:
    return install(monkeypatch)


def _report(monkeypatch: pytest.MonkeyPatch, **changes: object) -> None:
    fields: dict[str, object] = {
        "days": 30,
        "new": 0,
        "updated": 0,
        "embedded": 0,
        "ready": 0,
        "warnings": (),
    }
    report = FetchReport.model_validate(fields | changes)
    monkeypatch.setattr(cli, "refresh", lambda *args, **kwargs: report)


def _config(text: str) -> None:
    path = Path.home() / ".config/delta/config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_fetch_then_fetch_again(net: FakeNet):
    first = runner.invoke(app, ["fetch"])
    second = runner.invoke(app, ["fetch"])

    assert first.exit_code == second.exit_code == 0
    assert first.stdout == (
        "dradar · fetch · last 7 days · 6 categories\n8 new papers, 0 updated. 8 papers ready.\n"
    )
    assert second.stdout == (
        "dradar · fetch · last 7 days · 6 categories\n"
        "Nothing new. 8 papers from the last 7 days are ready.\n"
    )
    assert first.stderr == second.stderr == ""  # no progress bar without a terminal


@pytest.mark.parametrize(
    ("changes", "line"),
    [
        (
            {"new": 4812, "updated": 37, "ready": 18204},
            "4,812 new papers, 37 updated. 18,204 papers ready.",
        ),
        ({"new": 1, "ready": 1}, "1 new paper, 0 updated. 1 paper ready."),
        ({"updated": 2, "ready": 5}, "0 new papers, 2 updated. 5 papers ready."),
        ({"ready": 18204}, "Nothing new. 18,204 papers from the last 30 days are ready."),
        ({"days": 1, "ready": 1}, "Nothing new. 1 paper from the last 1 day is ready."),
        ({"days": 7}, "No papers found for these categories in the last 7 days."),
    ],
)
def test_result_line(monkeypatch: pytest.MonkeyPatch, changes: dict[str, object], line: str):
    _report(monkeypatch, **changes)

    result = runner.invoke(app, ["fetch", "--days", str(changes.get("days", 30))])

    assert result.stdout.splitlines()[1] == line


def test_header_singulars(monkeypatch: pytest.MonkeyPatch):
    _config('categories = ["cs.LG"]\n')
    _report(monkeypatch, days=1)

    result = runner.invoke(app, ["fetch", "--days", "1"])

    assert result.stdout.splitlines()[0] == "dradar · fetch · last 1 day · 1 category"


def test_json_is_the_report_and_warnings_go_to_stderr(net: FakeNet):
    net.hf_down = True

    result = runner.invoke(app, ["fetch", "--days", "2", "--json"])

    assert result.exit_code == 0
    report = json.loads(result.stdout)
    assert report == {
        "days": 2,
        "new": 3,
        "updated": 0,
        "embedded": 3,
        "ready": 3,
        "warnings": [result.stderr.strip()],
    }
    assert "Hugging Face" in result.stderr


@pytest.mark.parametrize("days", ["0", "91"])
def test_days_out_of_range(net: FakeNet, days: str):
    assert runner.invoke(app, ["fetch", "--days", days]).exit_code == 2
    assert net.requests == []


def test_bad_config(net: FakeNet):
    _config("nonsense = 1\n")

    result = runner.invoke(app, ["fetch"])

    assert result.exit_code == 1
    assert "has a bad setting" in result.stderr
    assert result.stdout == ""


def test_source_error(net: FakeNet):
    _config('sources = ["missing"]\n')

    result = runner.invoke(app, ["fetch"])

    assert result.exit_code == 1
    assert result.stderr == 'There is no source called "missing". Check sources in config.toml.\n'


def test_store_error(net: FakeNet):
    (Path.home() / ".cache/delta/delta.db").mkdir(parents=True)

    result = runner.invoke(app, ["fetch"])

    assert result.exit_code == 1
    assert result.stderr.startswith("Can't open the database at ")


def test_embed_error_says_the_papers_are_saved(net: FakeNet, monkeypatch: pytest.MonkeyPatch):
    def broken() -> None:
        raise EmbedError("The matching model could not be loaded (X).")

    monkeypatch.setattr(ingest, "Embedder", broken)

    result = runner.invoke(app, ["fetch"])

    assert result.exit_code == 1
    assert result.stderr == ("The matching model could not be loaded (X).\nThe papers are saved.\n")


def test_ctrl_c(monkeypatch: pytest.MonkeyPatch):
    def interrupted(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "refresh", interrupted)

    result = runner.invoke(app, ["fetch"])

    assert result.exit_code == 130
    assert result.stderr == "Stopped. Run the same command to carry on.\n"


def test_progress_bars_on_a_terminal_go_to_stderr(net: FakeNet, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "_is_terminal", lambda: True)
    monkeypatch.setenv("TERM", "xterm")

    result = runner.invoke(app, ["fetch", "--days", "1"])

    assert result.exit_code == 0
    assert "Fetching papers" in result.stderr
    assert "Fetching papers" not in result.stdout


def _project(folder: Path, seeds: str) -> Path:
    (folder / ".delta").mkdir(parents=True)
    (folder / ".delta/profile.yaml").write_text(f"name: x\nseeds: {seeds}\n")
    register(folder)
    return folder


def test_fetch_looks_up_the_seeds_of_every_profile_once(net: FakeNet, tmp_path: Path):
    _project(tmp_path / "one", '["2106.09685", "1706.03762"]')
    _project(tmp_path / "two", '["1706.03762"]')

    result = runner.invoke(app, ["fetch", "--days", "1"])

    assert result.exit_code == 0, result.output
    asked = [r.url.params["id_list"] for r in net.requests if "id_list" in r.url.params]
    assert asked == ["2106.09685,1706.03762"]
    assert result.stderr == ""


def test_a_profile_that_cannot_be_used_is_only_a_warning(net: FakeNet, tmp_path: Path):
    gone = _project(tmp_path / "gone", "[]")
    shutil.rmtree(gone)
    _project(tmp_path / "broken", '["nonsense"]')
    _project(tmp_path / "bib", '["2106.09685"]')
    (tmp_path / "bib/.delta/profile.yaml").write_text(
        'name: x\nseeds: ["2106.09685"]\nbibtex: none.bib\n'
    )

    result = runner.invoke(app, ["fetch", "--days", "1", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines() == [
        "Skipped profile p1: its folder is gone.",
        "Skipped profile p2: .delta/profile.yaml: seeds: not an arXiv ID (item 1).",
        "Profile p3: Skipped the .bib file: no such file.",
    ]
    assert json.loads(result.stdout)["warnings"] == result.stderr.splitlines()
    assert any(r.url.params.get("id_list") == "2106.09685" for r in net.requests)


def test_a_damaged_registry_does_not_stop_a_fetch(net: FakeNet):
    registry = Path.home() / ".config/delta/profiles.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{")

    result = runner.invoke(app, ["fetch", "--days", "1"])

    assert result.exit_code == 0, result.output
    assert "is damaged" in result.stderr
