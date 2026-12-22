"""The Claude Code guard hooks in .claude/hooks/, run as Claude Code runs them: JSON on stdin."""

import json
import os
import subprocess
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1] / ".claude" / "hooks"
# Only ever text inside the JSON: guard.sh matches strings, so nothing is read or written here.
# Paths must be absolute: guard.sh's `*/...` patterns do not match relative ones (gap, TASKS.md).
ROOT = "/work/project"

FAKE_UV = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_UV_LOG"
case "$*" in
  *"ruff check"*) exit "${FAKE_RUFF_EXIT:-0}" ;;
  *pytest*) exit "${FAKE_PYTEST_EXIT:-0}" ;;
esac
exit 0
"""


class Sandbox:
    """A throwaway project folder, with a fake `uv` first on PATH that logs its arguments."""

    def __init__(self, base: Path) -> None:
        self.project = base / "project"
        self.project.mkdir()
        bin_dir = base / "bin"
        bin_dir.mkdir()
        uv = bin_dir / "uv"
        uv.write_text(FAKE_UV)
        uv.chmod(0o755)
        self.log = base / "uv.log"
        # GIT_* from an outer git process (a commit hook) would point git at the real repo.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            CLAUDE_PROJECT_DIR=str(self.project),
            FAKE_UV_LOG=str(self.log),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )

    def run(self, hook: str, stdin: object, **env: str) -> subprocess.CompletedProcess[str]:
        text = stdin if isinstance(stdin, str) else json.dumps(stdin)
        return subprocess.run(
            [str(HOOKS / hook)],
            input=text,
            capture_output=True,
            text=True,
            cwd=self.project,
            env={**self.env, **env},
            timeout=30,
        )

    def uv_calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


# guard.sh


@pytest.mark.parametrize("tool", ["Write", "Edit"])
@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("eval/labels/a.json", 2),
        (".env", 2),
        (".env.local", 2),
        (".claude/settings.json", 2),
        (".claude/hooks/x.sh", 2),
        (".env.example", 0),
        ("src/a.py", 0),
    ],
)
def test_guard_file_writes(sandbox: Sandbox, tool: str, path: str, code: int) -> None:
    payload = {"tool_name": tool, "tool_input": {"file_path": f"{ROOT}/{path}"}}
    result = sandbox.run("guard.sh", payload)
    assert result.returncode == code, result.stderr
    assert result.stderr.startswith("Blocked by") is (code == 2)


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("uv run dradar eval label", 2),
        ("echo x > eval/labels/a", 2),
        ("cat eval/labels/a", 0),
        # Each of these two is stopped by one guard.sh rule only.
        ("cat eval/labels/a > eval/labels/b", 2),
        ("touch eval/labels/a", 2),
    ],
)
def test_guard_bash(sandbox: Sandbox, command: str, code: int) -> None:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    result = sandbox.run("guard.sh", payload)
    assert result.returncode == code, result.stderr
    assert result.stderr.startswith("Blocked by") is (code == 2)


def test_guard_fails_closed_on_invalid_json(sandbox: Sandbox) -> None:
    result = sandbox.run("guard.sh", "{not json")
    assert result.returncode == 2
    assert "Failing closed" in result.stderr


# format.sh


@pytest.mark.parametrize(("name", "formatted"), [("a.py", True), ("a.md", False)])
def test_format_runs_ruff_on_python_only(sandbox: Sandbox, name: str, formatted: bool) -> None:
    (sandbox.project / "pyproject.toml").touch()
    path = str(sandbox.project / name)
    result = sandbox.run("format.sh", {"tool_name": "Write", "tool_input": {"file_path": path}})
    assert result.returncode == 0, result.stderr
    assert sandbox.uv_calls() == ([f"run --quiet ruff format --quiet {path}"] if formatted else [])


# stop-check.sh


@pytest.fixture
def repo(sandbox: Sandbox) -> Sandbox:
    """A git repo of its own with one new Python file, so this repo's state does not matter."""
    subprocess.run(["git", "init", "--quiet"], cwd=sandbox.project, env=sandbox.env, check=True)
    (sandbox.project / "pyproject.toml").touch()
    (sandbox.project / "tests").mkdir()
    (sandbox.project / "new.py").touch()
    return sandbox


def test_stop_does_not_loop_when_already_active(repo: Sandbox) -> None:
    result = repo.run("stop-check.sh", {"stop_hook_active": True}, FAKE_RUFF_EXIT="1")
    assert result.returncode == 0, result.stderr
    assert repo.uv_calls() == []


def test_stop_skips_checks_without_changed_python(repo: Sandbox) -> None:
    (repo.project / "new.py").unlink()
    result = repo.run("stop-check.sh", {"stop_hook_active": False}, FAKE_RUFF_EXIT="1")
    assert result.returncode == 0, result.stderr
    assert repo.uv_calls() == []


@pytest.mark.parametrize(
    ("env", "code", "message"),
    [
        ({"FAKE_RUFF_EXIT": "1"}, 2, "ruff check failed"),
        ({"FAKE_PYTEST_EXIT": "1"}, 2, "fast tests failed"),
        ({"FAKE_PYTEST_EXIT": "5"}, 0, ""),  # 5: no tests collected
    ],
)
def test_stop_checks_changed_python(
    repo: Sandbox, env: dict[str, str], code: int, message: str
) -> None:
    result = repo.run("stop-check.sh", {"stop_hook_active": False}, **env)
    assert result.returncode == code, result.stderr
    assert message in result.stderr
    assert repo.uv_calls()[0] == "run --quiet ruff check ."
    last = (
        "run --quiet pytest -q -x -m not network and not slow"
        if "FAKE_PYTEST_EXIT" in env
        else "run --quiet ruff check ."
    )
    assert repo.uv_calls()[-1] == last
