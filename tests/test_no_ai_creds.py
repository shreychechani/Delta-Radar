"""delta-radar never reads or passes on an AI app's login (product rule 7).

Two parts: a text scan of what we ship, and a check of what really goes over the wire when
every known credential variable is set to a canary. The runtime audit hook is task 2.5.
"""

import json
import os
import re
from pathlib import Path

import httpx2
import pytest
from pydantic import BaseModel

from delta_radar.config import LLMConfig
from delta_radar.llm import LLM, LLMError
from delta_radar.store import Store

pytestmark = pytest.mark.agent

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("src", "skill", "templates", ".github")
LOGIN_NAMES = re.compile(
    "|".join(
        re.escape(name)
        for name in (
            "CLAUDE_CODE_OAUTH_TOKEN",
            "ANTHROPIC_AUTH_TOKEN",
            ".credentials.json",
            "auth.json",
            "oauth_creds.json",
            ".config/anthropic",
        )
    )
)
PROCESS_CALLS = re.compile(r"\bsubprocess\b|\bos\.system\b|\bos\.popen\b")


def _scan(folder: Path, pattern: re.Pattern[str]) -> list[str]:
    if not folder.is_dir():
        return []
    return [
        f"{path}: {match}"
        for path in sorted(folder.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
        for match in sorted(set(pattern.findall(path.read_text(errors="replace"))))
    ]


@pytest.mark.parametrize("folder", SHIPPED)
def test_nothing_shipped_names_an_ai_app_login(folder: str) -> None:
    assert _scan(ROOT / folder, LOGIN_NAMES) == []


def test_the_package_starts_no_processes() -> None:
    assert (ROOT / "src").is_dir()
    assert _scan(ROOT / "src", PROCESS_CALLS) == []


def test_the_scanner_flags_a_bad_file(tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text("import subprocess\nopen('~/.codex/auth.json')\n")
    assert len(_scan(tmp_path, LOGIN_NAMES)) == 1
    assert len(_scan(tmp_path, PROCESS_CALLS)) == 1


# --- wire -------------------------------------------------------------------

KEY = "sk-configured-DRADARCANARYKEY"
CANARY = "DRADARCANARY-LOGIN"
CANARY_VARS = {
    "ANTHROPIC_AUTH_TOKEN": CANARY,
    "ANTHROPIC_PROFILE": CANARY,
    "ANTHROPIC_BASE_URL": f"https://{CANARY}.example",
    "ANTHROPIC_CUSTOM_HEADERS": f"Authorization: Bearer {CANARY}\nX-Extra: {CANARY}",
    "CLAUDE_CODE_OAUTH_TOKEN": CANARY,
    "OPENAI_ORG_ID": CANARY,
    "OPENAI_PROJECT_ID": CANARY,
    "OPENAI_ADMIN_KEY": CANARY,
    "OPENAI_BASE_URL": f"https://{CANARY}.example",
    "OPENAI_CUSTOM_HEADERS": f"Authorization: Bearer {CANARY}\nX-Extra: {CANARY}",
}
PROVIDERS = [
    ("anthropic", None, "api.anthropic.com", KEY),
    ("groq", None, "api.groq.com", KEY),
    ("gemini", None, "generativelanguage.googleapis.com", KEY),
    ("openai_compatible", "https://llm.example/v1", "llm.example", KEY),
    ("ollama", None, "localhost", "not-needed"),
]


class Answer(BaseModel):
    ok: bool


def _reply(request: httpx2.Request) -> httpx2.Response:
    text = json.dumps({"ok": True})
    if request.url.path.endswith("/messages"):
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )
    choice = {
        "index": 0,
        "finish_reason": "stop",
        "message": {"role": "assistant", "content": text},
    }
    return httpx2.Response(
        200,
        json={
            "id": "c",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [choice],
        },
    )


def _send(config: LLMConfig, store: Store) -> list[httpx2.Request]:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _reply(request)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    LLM(config, store, http_client=client).complete_json("rerank", "s", "u", Answer)
    return seen


@pytest.mark.parametrize(("provider", "base_url", "host", "key"), PROVIDERS)
def test_no_login_reaches_the_wire(
    provider: str,
    base_url: str | None,
    host: str,
    key: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in CANARY_VARS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("MY_KEY", KEY)
    before = dict(os.environ)
    config = LLMConfig.model_validate(
        {
            "provider": provider,
            "base_url": base_url,
            "api_key_env": "MY_KEY",
            "models": {"default": "m"},
        }
    )

    with Store(tmp_path / "delta.db") as store:
        (request,) = _send(config, store)

    sent = f"{request.url}\n{request.headers.multi_items()}\n{request.content.decode()}"
    assert "dradarcanary-login" not in sent.lower()
    assert request.url.host == host
    assert request.headers.get_list("authorization") == [f"Bearer {key}"]
    assert dict(os.environ) == before


def test_the_environment_is_restored_when_building_the_client_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in CANARY_VARS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    before = dict(os.environ)

    def broken(**kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("openai.OpenAI", broken)
    config = LLMConfig(provider="groq", models={"default": "m"})
    with Store(tmp_path / "delta.db") as store, pytest.raises(LLMError) as caught:
        LLM(config, store)
    assert "boom" not in str(caught.value)
    assert caught.value.__context__ is None
    assert dict(os.environ) == before


@pytest.mark.parametrize("variable", ["TRACES_CONTENT_MODE", "PROPAGATION"])
def test_the_anthropic_sdk_tracing_stays_off(
    variable: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SDK can put prompts into OpenTelemetry spans. No telemetry: product rule 2."""
    import anthropic

    built: list[dict[str, object]] = []
    real = anthropic.Anthropic

    def spy(**kwargs: object) -> object:
        built.append(kwargs)
        return real(**kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(anthropic, "Anthropic", spy)
    monkeypatch.setenv(f"ANTHROPIC_OPEN_TELEMETRY_{variable}", "content")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    with Store(tmp_path / "delta.db") as store:
        _send(LLMConfig(provider="anthropic"), store)
    assert built[0]["open_telemetry"] is False
