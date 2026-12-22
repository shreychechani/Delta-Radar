import re
from importlib.metadata import version

from typer.testing import CliRunner

from delta_radar import __version__
from delta_radar.cli import app

runner = CliRunner()


def test_version_prints_name_and_version():
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.output == f"delta-radar {version('delta-radar')}\n"
    assert __version__ == version("delta-radar")


def test_no_arguments_shows_help():
    result = runner.invoke(app, [])

    # CI and FORCE_COLOR turn colour on, and ANSI codes split words such as `--version`.
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "Usage:" in output
    assert "--version" in output
