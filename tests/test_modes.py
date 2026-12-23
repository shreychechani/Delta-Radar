"""agent/modes.py: what is found on this machine, and the mode suggested for it."""

from itertools import product
from pathlib import Path

import httpx2
import pytest

from delta_radar import llm
from delta_radar.agent import modes
from delta_radar.agent.modes import AI_APPS, KEY_VARS, Found, detect, suggested_mode
from delta_radar.config import Mode

REAL_PROBE = llm.ollama_models


@pytest.fixture(autouse=True)
def _machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A machine with no AI app and no Ollama."""
    empty = tmp_path / "bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr("delta_radar.llm.ollama_models", lambda: None)


def test_nothing_found() -> None:
    assert detect() == Found(keys=(), ollama=None, apps=())


@pytest.mark.parametrize("name", KEY_VARS.values())
def test_each_key_variable_alone(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(name, "x")
    assert detect().keys == (name,)


@pytest.mark.parametrize("value", ["", "   ", " \t\n"])
@pytest.mark.parametrize("name", KEY_VARS.values())
def test_an_empty_or_blank_variable_is_not_set(
    name: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, value)
    assert detect().keys == ()


def test_found_holds_no_value(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in KEY_VARS.values():
        monkeypatch.setenv(name, "DRADARCANARY")
    found = detect()
    assert found.keys == tuple(KEY_VARS.values())
    assert "DRADARCANARY" not in f"{found!r} {found.model_dump_json()}"


@pytest.mark.parametrize("command", AI_APPS)
def test_an_app_on_path_is_found_and_not_run(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "ran"
    fake = tmp_path / "bin" / command
    fake.write_text(f"#!/bin/sh\n: > '{marker}'\n", encoding="utf-8")
    fake.chmod(0o755)
    assert detect().apps == (AI_APPS[command],)
    assert not marker.exists()


def test_ollama_models_that_cannot_chat_are_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    names = ["llama3:8b", "nomic-embed-text:latest", "bge-m3:latest", "all-MiniLM:l6", "qwen:7b"]
    monkeypatch.setattr("delta_radar.llm.ollama_models", lambda: names)
    assert detect().ollama == ("llama3:8b", "qwen:7b")


def test_ollama_with_only_embedding_models_is_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("delta_radar.llm.ollama_models", lambda: ["nomic-embed-text"])
    assert detect().ollama == ()


@pytest.mark.parametrize(
    ("keys", "ollama", "apps"),
    list(product([(), tuple(KEY_VARS.values())], [None, ("llama3",)], [(), ("Claude Code",)])),
)
def test_suggested_mode(
    keys: tuple[str, ...], ollama: tuple[str, ...] | None, apps: tuple[str, ...]
) -> None:
    expected = Mode.AGENT if apps else Mode.KEY if ollama else Mode.BASIC
    assert suggested_mode(Found(keys=keys, ollama=ollama, apps=apps)) is expected


def test_ollama_with_no_model_is_not_suggested() -> None:
    assert suggested_mode(Found(keys=(), ollama=(), apps=())) is Mode.BASIC


@pytest.mark.parametrize(
    ("local", "expected"), [([], Mode.BASIC), (["llama3:8b"], Mode.KEY)], ids=["cloud", "mixed"]
)
def test_cloud_models_do_not_count_as_local(
    local: list[str], expected: Mode, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = [
        {"name": "gpt-oss:120b-cloud", "remote_host": "https://ollama.com:443"},
        {"name": "gemma4:cloud"},
        *({"name": name} for name in local),
    ]
    client = httpx2.Client(
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json={"models": listed}))
    )
    monkeypatch.setattr("delta_radar.llm.ollama_models", lambda: REAL_PROBE(client))
    found = detect()
    assert found.ollama == tuple(local)
    assert suggested_mode(found) is expected


def test_suggested_models_are_for_known_providers() -> None:
    assert set(modes.SUGGESTED_MODELS) == set(KEY_VARS) - {"anthropic"}
