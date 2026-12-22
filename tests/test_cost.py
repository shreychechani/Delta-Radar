import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from delta_radar.cli import app
from delta_radar.store import Store

runner = CliRunner()


@pytest.fixture(autouse=True)
def _wide_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "200")


def _log(task: str, model: str, cost: float | None, calls: int = 1) -> None:
    with Store() as store:
        for _ in range(calls):
            store.log_usage(
                task=task,
                provider="anthropic",
                model=model,
                in_tokens=1000,
                out_tokens=50,
                cost_usd=cost,
            )


def _run(*args: str) -> tuple[int, str]:
    result = runner.invoke(app, ["cost", *args])
    # CI and FORCE_COLOR turn colour on.
    return result.exit_code, re.sub(r"\x1b\[[0-9;]*m", "", result.output)


def _cells(output: str, task: str) -> list[str]:
    line = next(line for line in output.splitlines() if task in line)
    return [cell.strip() for cell in re.split(r"[│┃|]", line) if cell.strip()]


def test_no_calls(tmp_path: Path):
    assert _run() == (0, "No model calls in the last 30 days.\n")
    assert _run("--days", "7") == (0, "No model calls in the last 7 days.\n")


def test_priced_calls():
    _log("rerank", "claude-haiku-5-5", 0.00615, calls=2)
    _log("card", "claude-sonnet-5-6", 0.5)

    code, output = _run()

    assert code == 0
    for header in ("Task", "Model", "Calls", "Tokens in", "Tokens out", "Cost"):
        assert header in output
    assert _cells(output, "rerank") == [
        "rerank",
        "claude-haiku-5-5",
        "2",
        "2000",
        "100",
        "$0.0123",
    ]
    assert output.endswith("Total $0.5123\n")
    assert "not priced" not in output


def test_unpriced_calls_are_never_shown_as_zero():
    _log("rerank", "claude-haiku-5-5", 0.0123)
    _log("card", "my-model", None, calls=2)

    code, output = _run()

    assert code == 0
    assert _cells(output, "card")[-1] == "not priced"
    assert output.endswith(
        "Total $0.0123\n"
        "2 calls used a model delta-radar has no price for. "
        'Add one under [llm.prices."my-model"] in config.toml.\n'
    )


def test_only_unpriced_calls_have_no_total():
    _log("card", "my-model", None)

    _, output = _run()

    assert "$" not in output
    assert "Total not priced\n" in output
    assert "1 call used a model delta-radar has no price for." in output


def test_each_unpriced_model_is_named():
    _log("card", "first", None)
    _log("rerank", "first", None)
    _log("verify", "second", None)

    _, output = _run()

    assert (
        '2 calls used a model delta-radar has no price for. Add one under [llm.prices."first"]'
        in output
    )
    assert (
        '1 call used a model delta-radar has no price for. Add one under [llm.prices."second"]'
        in output
    )


def test_model_names_are_not_read_as_markup():
    _log("card", "[bold]x[/nope]", None)

    code, output = _run()

    assert code == 0
    assert "[bold]x[/nope]" in output


def test_narrow_terminal_keeps_the_whole_model_name(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("COLUMNS", "60")
    _log("rerank", "a-very-long-model-name-" * 3, 0.1)

    _, output = _run()

    assert "…" not in output


def test_json():
    _log("rerank", "claude-haiku-5-5", 0.25)
    _log("card", "my-model", None)

    code, output = _run("--json", "--days", "7")

    assert code == 0
    data = json.loads(output)
    assert data["days"] == 7
    assert data["total_usd"] == 0.25
    assert data["unpriced_calls"] == 1
    assert [row["task"] for row in data["rows"]] == ["card", "rerank"]


def test_json_with_no_calls():
    code, output = _run("--json")

    assert code == 0
    assert json.loads(output) == {"days": 30, "total_usd": 0, "unpriced_calls": 0, "rows": []}


def test_days_leaves_out_older_calls():
    _log("rerank", "old-model", 0.1)
    with Store() as store:
        store._db.execute("UPDATE usage SET at = '2000-01-01T00:00:00.000000+00:00'")

    assert _run() == (0, "No model calls in the last 30 days.\n")
    assert "old-model" in _run("--days", "100000000000")[1]


def test_days_must_be_at_least_1():
    code, _ = _run("--days", "0")

    assert code == 2


def test_store_error_prints_its_message_and_exits_1(tmp_path: Path):
    (tmp_path / ".cache").write_text("")

    result = runner.invoke(app, ["cost"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Can't open the database" in result.stderr
    assert "Traceback" not in result.output


def test_tracebacks_never_show_local_variables():
    assert app.pretty_exceptions_show_locals is False


def test_one_day_is_singular():
    assert _run("--days", "1") == (0, "No model calls in the last 1 day.\n")


def test_footnote_quotes_and_cleans_the_model_name():
    _log("card", 'a"b\\c\x1b[2J\nd-é', None)

    _, output = _run()

    assert output.endswith('Add one under [llm.prices."a\\"b\\\\c?[2J?d-é"] in config.toml.\n')
