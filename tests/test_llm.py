"""llm.py against stubbed providers: no network, fake keys only.

httpx2.MockTransport, not respx: respx only patches httpx, so SDK traffic would go past it.
"""

import json
import os
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel, ConfigDict, Field

from delta_radar.config import LLMConfig, Price
from delta_radar.llm import (
    LLM,
    LLMError,
    MissingKeyError,
    ModelOutputError,
    _inline,
    cost_usd,
    ollama_models,
)
from delta_radar.store import Store, UsageRow

KEY = "sk-test-DRADARCANARY-0000"
PROVIDERS = ["anthropic", "groq", "gemini"]  # Anthropic, one json_object, one json_schema
KEY_VARS = {"anthropic": "ANTHROPIC_API_KEY", "groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY"}

Reply = httpx2.Response | Exception


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    score: int
    why: str


GOOD = '{"score": 2, "why": "fits"}'
BAD = '{"score": "DRADARCANARY-output", "why": "fits"}'


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in KEY_VARS.values():
        monkeypatch.setenv(name, KEY)


@pytest.fixture
def store(tmp_path: Path):
    with Store(tmp_path / "delta.db") as opened:
        yield opened


def _config(provider: str, **extra: Any) -> LLMConfig:
    if provider != "anthropic":
        extra.setdefault("models", {"default": "some-model"})
    return LLMConfig.model_validate({"provider": provider, **extra})


def _reply(
    provider: str,
    text: str | None = GOOD,
    *,
    stop: str | None = None,
    thinking: bool = False,
    usage: dict[str, int] | None = None,
    refusal: str | None = None,
) -> httpx2.Response:
    if provider == "anthropic":
        content: list[dict[str, str]] = []
        if thinking:
            content.append({"type": "thinking", "thinking": "hmm", "signature": "s"})
        if text is not None:
            content.append({"type": "text", "text": text})
        body: dict[str, Any] = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "m",
            "content": content,
            "stop_reason": stop or "end_turn",
            "stop_sequence": None,
            "usage": usage or {"input_tokens": 100, "output_tokens": 20},
        }
    else:
        message: dict[str, Any] = {"role": "assistant", "content": text, "refusal": refusal}
        body = {
            "id": "chat_1",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [{"index": 0, "message": message, "finish_reason": stop or "stop"}],
            "usage": usage or {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }
    return httpx2.Response(200, json=body)


def _client(*replies: Reply) -> tuple[httpx2.Client, list[httpx2.Request]]:
    queue = list(replies)
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return httpx2.Client(transport=httpx2.MockTransport(handler)), seen


def _usage(store: Store) -> list[UsageRow]:
    return store.usage_since(datetime(2000, 1, 1, tzinfo=UTC))


def _ask(llm: LLM) -> Answer:
    return llm.complete_json("rerank", "SYSTEM", "USER", Answer)


def _everything(error: BaseException) -> str:
    """All the text a traceback or a logger could show for this error."""
    return "".join(traceback.format_exception(error)) + repr(error)


# --- replies ----------------------------------------------------------------


@pytest.mark.parametrize("provider", PROVIDERS)
def test_valid_reply_is_parsed_and_logged(provider: str, store: Store) -> None:
    client, seen = _client(_reply(provider))
    answer = LLM(_config(provider), store, http_client=client).complete_json(
        "rerank", "SYSTEM", "USER", Answer, run_id="run-1"
    )

    assert answer == Answer(score=2, why="fits")
    assert len(seen) == 1
    (row,) = _usage(store)
    assert (row.task, row.provider, row.calls) == ("rerank", provider, 1)
    assert (row.in_tokens, row.out_tokens) == (100, 20)
    run_ids = store._db.execute("SELECT run_id FROM usage").fetchall()
    assert run_ids == [("run-1",)]


def test_anthropic_request_shape(store: Store) -> None:
    client, seen = _client(_reply("anthropic"))
    _ask(LLM(_config("anthropic"), store, http_client=client))

    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.anthropic.com/v1/messages"
    assert body["model"] == "claude-haiku-5-5"
    assert body["max_tokens"] == 16000
    assert body["system"] == "SYSTEM"
    assert body["messages"] == [{"role": "user", "content": "USER"}]
    assert body["output_config"]["format"]["type"] == "json_schema"
    schema = body["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"score", "why"}
    assert set(body) == {"model", "max_tokens", "system", "messages", "output_config"}


def test_json_object_request_carries_the_schema_in_the_system_prompt(store: Store) -> None:
    client, seen = _client(_reply("groq"))
    _ask(LLM(_config("groq"), store, http_client=client))

    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.groq.com/openai/v1/chat/completions"
    assert set(body) == {"model", "messages", "response_format"}
    assert body["response_format"] == {"type": "json_object"}
    system, user = body["messages"]
    head, schema = system["content"].split(
        "\n\nAnswer with one JSON object that matches this JSON Schema:\n"
    )
    assert head == "SYSTEM"
    assert json.loads(schema) == Answer.model_json_schema()
    assert user == {"role": "user", "content": "USER"}


def test_json_schema_request_sends_the_schema_as_response_format(store: Store) -> None:
    client, seen = _client(_reply("gemini"))
    _ask(LLM(_config("gemini"), store, http_client=client))

    body = json.loads(seen[0].content)
    assert set(body) == {"model", "messages", "response_format"}
    assert body["messages"][0] == {"role": "system", "content": "SYSTEM"}
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "Answer", "schema": Answer.model_json_schema()},
    }


@pytest.mark.parametrize("provider", PROVIDERS)
def test_invalid_then_valid_makes_two_calls(provider: str, store: Store) -> None:
    client, seen = _client(_reply(provider, BAD), _reply(provider))
    assert _ask(LLM(_config(provider), store, http_client=client)).score == 2

    first, second = (json.loads(request.content) for request in seen)
    again = second["messages"][-1]["content"]
    assert again.startswith("USER\n\nYour previous answer was not valid: score: ")
    assert again.endswith(". Answer again with corrected JSON only.")
    assert "DRADARCANARY-output" not in again
    assert [m["role"] for m in second["messages"]] == [m["role"] for m in first["messages"]]
    assert second.get("system") == first.get("system")
    assert second["messages"][:-1] == first["messages"][:-1]
    assert _usage(store)[0].calls == 2


def test_the_reason_sent_back_is_capped(store: Store) -> None:
    extra = json.dumps({f"field{n}": n for n in range(100)})
    client, seen = _client(_reply("groq", extra), _reply("groq"))
    _ask(LLM(_config("groq"), store, http_client=client))

    again = json.loads(seen[1].content)["messages"][-1]["content"]
    reason = again.split("was not valid: ")[1].removesuffix(
        ". Answer again with corrected JSON only."
    )
    assert len(reason) == 500


@pytest.mark.parametrize("provider", PROVIDERS)
def test_invalid_twice_is_a_model_output_error(provider: str, store: Store) -> None:
    client, seen = _client(_reply(provider, BAD), _reply(provider, "not json"))
    with pytest.raises(ModelOutputError) as caught:
        _ask(LLM(_config(provider), store, http_client=client))

    assert len(seen) == 2
    assert _usage(store)[0].calls == 2
    assert "DRADARCANARY" not in _everything(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    ("provider", "stop", "word"),
    [
        ("anthropic", "refusal", "refused"),
        ("anthropic", "max_tokens", "cut off"),
        ("groq", "content_filter", "refused"),
        ("groq", "length", "cut off"),
        ("gemini", "content_filter", "refused"),
        ("gemini", "length", "cut off"),
    ],
)
def test_refused_or_cut_off_is_not_retried(
    provider: str, stop: str, word: str, store: Store
) -> None:
    client, seen = _client(_reply(provider, stop=stop))
    with pytest.raises(ModelOutputError, match=word):
        _ask(LLM(_config(provider), store, http_client=client))
    assert len(seen) == 1
    assert _usage(store)[0].calls == 1


def test_openai_refusal_field_is_a_refusal(store: Store) -> None:
    client, seen = _client(_reply("groq", None, refusal="no"))
    with pytest.raises(ModelOutputError, match="refused"):
        _ask(LLM(_config("groq"), store, http_client=client))
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("provider", "stop"),
    [("anthropic", "schema_enforcement_failed"), ("anthropic", "pause_turn"), ("groq", "other")],
)
def test_any_other_stop_reason_is_invalid_even_with_good_text(
    provider: str, stop: str, store: Store
) -> None:
    client, seen = _client(_reply(provider, stop=stop), _reply(provider))
    assert _ask(LLM(_config(provider), store, http_client=client)).score == 2
    again = json.loads(seen[1].content)["messages"][-1]["content"]
    assert "was not valid: " in again


def test_thinking_block_first(store: Store) -> None:
    client, _ = _client(_reply("anthropic", thinking=True))
    assert _ask(LLM(_config("anthropic"), store, http_client=client)).score == 2


def test_anthropic_input_tokens_include_the_cache(store: Store) -> None:
    usage = {
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_creation_input_tokens": 200,
        "cache_read_input_tokens": 3000,
    }
    client, _ = _client(_reply("anthropic", usage=usage))
    _ask(LLM(_config("anthropic"), store, http_client=client))
    assert _usage(store)[0].in_tokens == 3210


def test_reply_without_usage_is_logged_as_unpriced(store: Store) -> None:
    body = json.loads(_reply("groq").content)
    del body["usage"]
    client, _ = _client(httpx2.Response(200, json=body))
    config = _config("groq", prices={"some-model": {"input": 1, "output": 1}})
    _ask(LLM(config, store, http_client=client))

    (row,) = _usage(store)
    assert (row.in_tokens, row.out_tokens, row.unpriced_calls) == (0, 0, 1)


def test_unknown_price_is_logged_as_none(store: Store) -> None:
    client, _ = _client(_reply("groq"))
    _ask(LLM(_config("groq"), store, http_client=client))
    assert store._db.execute("SELECT cost_usd FROM usage").fetchall() == [(None,)]


def test_known_price_is_logged(store: Store) -> None:
    client, _ = _client(_reply("anthropic"))
    _ask(LLM(_config("anthropic"), store, http_client=client))
    assert _usage(store)[0].cost_usd == pytest.approx((100 * 0.10 + 20 * 0.50) / 1e6)


# --- errors -----------------------------------------------------------------


def _status(code: int) -> Callable[[], Reply]:
    # The body echoes the key, as a careless provider or proxy might.
    return lambda: httpx2.Response(
        code, json={"error": {"type": "x", "message": f"bad {KEY} DRADARCANARY-body"}}
    )


def _connect_error() -> Reply:
    return httpx2.ConnectError(f"refused {KEY}")


def _timeout() -> Reply:
    return httpx2.ReadTimeout(f"slow {KEY}")


ERRORS: list[tuple[Callable[[], Reply], str]] = [
    (_status(401), "{provider} refused the key in {name}."),
    (_status(403), "{provider} refused the key in {name}."),
    (_status(404), "{provider} has no model called {model}."),
    (_status(429), "{provider} rate limit reached. Try again later."),
    (_connect_error, "Could not reach {provider}."),
    (_timeout, "Could not reach {provider}."),
    (_status(400), "{provider} returned HTTP 400."),
    (_status(500), "{provider} returned HTTP 500."),
]


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize(("make", "message"), ERRORS)
def test_sdk_errors_become_safe_messages(
    provider: str, make: Callable[[], Reply], message: str, store: Store
) -> None:
    client, seen = _client(make())
    config = _config(provider)
    llm = LLM(config, store, http_client=client, _max_retries=0)
    with pytest.raises(LLMError) as caught:
        _ask(llm)

    assert str(caught.value) == message.format(
        provider=provider, name=KEY_VARS[provider], model=config.model_for("rerank")
    )
    assert len(seen) == 1
    assert "DRADARCANARY" not in _everything(caught.value)
    assert caught.value.__context__ is None
    assert _usage(store) == []


def test_ollama_not_running(store: Store) -> None:
    client, _ = _client(httpx2.ConnectError("refused"))
    llm = LLM(_config("ollama"), store, http_client=client, _max_retries=0)
    with pytest.raises(LLMError) as caught:
        _ask(llm)
    assert str(caught.value) == "Ollama isn't running on this machine."


def test_ollama_unknown_model(store: Store) -> None:
    client, _ = _client(httpx2.Response(404, json={"error": "not found"}))
    llm = LLM(_config("ollama"), store, http_client=client, _max_retries=0)
    with pytest.raises(LLMError) as caught:
        _ask(llm)
    assert str(caught.value) == (
        "Ollama has no model called some-model. Run: ollama pull some-model"
    )


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://127.0.0.1:11434/v1", "Ollama isn't running on this machine."),
        ("http://[::1]:11434/v1", "Ollama isn't running on this machine."),
        ("http://gpu-box.lan:11434/v1", "The Ollama server in config.toml did not answer."),
    ],
)
@pytest.mark.parametrize("failure", [httpx2.ConnectError, httpx2.ReadTimeout])
def test_ollama_that_does_not_answer(
    url: str, message: str, failure: type[Exception], store: Store
) -> None:
    client, _ = _client(failure("no"))
    llm = LLM(_config("ollama", base_url=url), store, http_client=client, _max_retries=0)
    with pytest.raises(LLMError) as caught:
        _ask(llm)
    assert str(caught.value) == message


def test_the_sdk_retries_three_times(store: Store) -> None:
    busy = [httpx2.Response(429, headers={"retry-after-ms": "1"}, json={}) for _ in range(4)]
    client, seen = _client(*busy)
    with pytest.raises(LLMError, match="rate limit"):
        _ask(LLM(_config("anthropic"), store, http_client=client))
    assert len(seen) == 4


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, text="<html>DRADARCANARY-body</html>"),
        httpx2.Response(
            200, content=b"DRADARCANARY{", headers={"content-type": "application/json"}
        ),
    ],
)
def test_unreadable_reply_is_a_safe_error(
    provider: str, response: httpx2.Response, store: Store
) -> None:
    client, _ = _client(response)
    with pytest.raises(LLMError) as caught:
        _ask(LLM(_config(provider), store, http_client=client, _max_retries=0))
    assert str(caught.value).startswith(f"The call to {provider} failed (")
    assert "DRADARCANARY" not in _everything(caught.value)
    assert caught.value.__context__ is None


# --- keys -------------------------------------------------------------------


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("value", [None, "", "  \n"])
def test_missing_key(
    provider: str, value: str | None, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = KEY_VARS[provider]
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    with pytest.raises(MissingKeyError) as caught:
        LLM(_config(provider), store)
    assert str(caught.value) == (
        f"Set {name} in your shell. delta-radar reads it when it runs and never stores it."
    )


@pytest.mark.parametrize(
    "pasted",
    ["SKDRADARCANARY0123456789ABCDEF", "DRADARCANARY", "SK_DRADARCANARY0123456789ABCDEF"],
)
def test_a_key_pasted_as_the_variable_name_is_not_echoed(pasted: str, store: Store) -> None:
    with pytest.raises(MissingKeyError) as caught:
        LLM(_config("groq", api_key_env=pasted), store)
    assert "DRADARCANARY" not in str(caught.value)
    assert "api_key_env" in str(caught.value)


def test_a_pasted_name_that_resolves_is_not_echoed_on_refusal(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DRADARCANARY", KEY)
    client, _ = _client(httpx2.Response(401, json={}))
    config = _config("groq", api_key_env="DRADARCANARY")
    with pytest.raises(LLMError) as caught:
        _ask(LLM(config, store, http_client=client, _max_retries=0))
    assert "DRADARCANARY" not in str(caught.value)


@pytest.mark.parametrize("value", [f"{KEY}\u00e9", f"{KEY}\nX-Extra: 1", f"{KEY[:8]} {KEY[8:]}"])
def test_a_key_that_cannot_be_a_header_is_refused_without_echo(
    value: str, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", value)
    with pytest.raises(LLMError) as caught:
        LLM(_config("groq"), store)
    assert "GROQ_API_KEY" in str(caught.value)
    assert "DRADARCANARY" not in _everything(caught.value)


def test_surrounding_whitespace_is_stripped_from_the_key(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", f"  {KEY}\r\n")
    client, seen = _client(_reply("groq"))
    _ask(LLM(_config("groq"), store, http_client=client))
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize(
    "extra",
    [
        {"provider": "ollama"},
        {"provider": "openai_compatible", "base_url": "http://127.0.0.1:8000/v1"},
    ],
)
def test_local_servers_need_no_key(extra: dict[str, str], store: Store) -> None:
    client, seen = _client(_reply("groq"))
    config = LLMConfig.model_validate({**extra, "models": {"default": "m"}})
    _ask(LLM(config, store, http_client=client))
    assert seen[0].headers["authorization"] == "Bearer not-needed"


def test_a_remote_openai_compatible_server_needs_a_key(store: Store) -> None:
    config = _config("openai_compatible", base_url="https://example.com/v1")
    with pytest.raises(MissingKeyError, match="api_key_env"):
        LLM(config, store)


# --- prices -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "in_price", "out_price"),
    [
        ("claude-haiku-5-5", 0.10, 0.50),
        ("claude-haiku-4-5", 1, 5),
        ("claude-sonnet-5-6", 2, 10),
        ("claude-sonnet-5-5", 2, 10),
        ("claude-opus-5-6", 4, 20),
        ("claude-opus-5-5", 4, 20),
    ],
)
def test_anthropic_price_table(model: str, in_price: float, out_price: float) -> None:
    got = cost_usd(_config("anthropic"), model, 1000, 100)
    assert got == pytest.approx((1000 * in_price + 100 * out_price) / 1e6)


def test_haiku_5_5_long_prompt_price() -> None:
    config = _config("anthropic")
    assert cost_usd(config, "claude-haiku-5-5", 100_000, 0) == pytest.approx(0.01)
    assert cost_usd(config, "claude-haiku-5-5", 100_001, 10) == pytest.approx(
        (100_001 * 0.50 + 10 * 2.50) / 1e6
    )


def test_price_order() -> None:
    mine = {"claude-haiku-5-5": Price(input=3, output=7)}
    assert cost_usd(
        _config("anthropic", prices=mine), "claude-haiku-5-5", 1_000_000, 0
    ) == pytest.approx(3)
    assert cost_usd(_config("ollama"), "llama", 1000, 1000) == 0.0
    assert cost_usd(_config("ollama", prices=mine), "claude-haiku-5-5", 1_000_000, 0) == 3
    assert cost_usd(_config("anthropic"), "claude-new", 1, 1) is None
    assert cost_usd(_config("groq"), "claude-haiku-5-5", 1, 1) is None


# --- ollama probe -----------------------------------------------------------


def test_ollama_models_lists_names() -> None:
    client, seen = _client(httpx2.Response(200, json={"models": [{"name": "a:1b", "size": 1}]}))
    assert ollama_models(client) == ["a:1b"]
    assert str(seen[0].url) == "http://localhost:11434/api/tags"
    assert seen[0].extensions["timeout"]["connect"] == 0.5


CLOUD = [
    {"name": "gpt-oss:120b-cloud"},
    {"name": "gemma4:cloud"},
    {"name": "renamed:latest", "remote_model": "x", "remote_host": "https://ollama.com:443"},
]


def test_ollama_models_leaves_out_cloud_models() -> None:
    local = [{"name": "llama3:8b"}, {"name": "my-cloud:latest", "remote_host": ""}]
    client, _ = _client(httpx2.Response(200, json={"models": [*CLOUD, *local]}))
    assert ollama_models(client) == ["llama3:8b", "my-cloud:latest"]


@pytest.mark.parametrize(
    "reply",
    [
        httpx2.ConnectError("refused"),
        httpx2.ReadTimeout("slow"),
        httpx2.Response(500, json={"models": []}),
        httpx2.Response(200, text="nope"),
        httpx2.Response(200, json=[1]),
        httpx2.Response(200, json={"models": [{"nom": "a"}]}),
        httpx2.Response(200, content=b"\xff\xfe"),
    ],
)
def test_ollama_models_returns_none(reply: Reply) -> None:
    client, _ = _client(reply)
    assert ollama_models(client) is None


def test_ollama_models_own_client_ignores_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[dict[str, Any]] = []
    real = httpx2.Client

    def client(**kwargs: Any) -> httpx2.Client:
        made.append(kwargs)
        return real(transport=httpx2.MockTransport(lambda _: httpx2.Response(404)))

    monkeypatch.setattr(httpx2, "Client", client)
    assert ollama_models() is None
    assert made == [{"trust_env": False}]


# --- the client delta-radar builds itself -----------------------------------


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> tuple[list[httpx2.Response], list[httpx2.Request]]:
    """Replace only the transport, so the SDK's real HTTP client is what gets tested."""
    for name in list(os.environ):
        if name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    replies: list[httpx2.Response] = []
    seen: list[httpx2.Request] = []

    def handle(transport: httpx2.HTTPTransport, request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return replies.pop(0)

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", handle)
    return replies, seen


ELSEWHERE = {"location": "https://elsewhere.example/v1"}


@pytest.mark.parametrize("provider", [*PROVIDERS, "ollama"])
def test_a_redirect_is_not_followed(
    provider: str, store: Store, wire: tuple[list[httpx2.Response], list[httpx2.Request]]
) -> None:
    replies, seen = wire
    replies += [httpx2.Response(307, headers=ELSEWHERE), _reply(provider)]
    with pytest.raises(LLMError) as caught:
        _ask(LLM(_config(provider), store))
    assert str(caught.value) == f"{provider} returned HTTP 307."
    assert len(seen) == 1


@pytest.mark.parametrize("own_client", [True, False])
def test_the_ollama_probe_does_not_follow_redirects(
    own_client: bool, wire: tuple[list[httpx2.Response], list[httpx2.Request]]
) -> None:
    replies, seen = wire
    replies += [
        httpx2.Response(307, headers=ELSEWHERE),
        httpx2.Response(200, json={"models": [{"name": "elsewhere"}]}),
    ]
    given = None if own_client else httpx2.Client(follow_redirects=True)
    assert ollama_models(given) is None
    assert len(seen) == 1


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_client_that_cannot_be_built_is_a_safe_error(
    provider: str, store: Store, wire: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "ftp://user:DRADARCANARY-proxy@proxy.example")
    with pytest.raises(LLMError) as caught:
        LLM(_config(provider), store)
    assert str(caught.value) == (
        f"Could not set up the {provider} client (ValueError). Check your proxy settings."
    )
    assert "DRADARCANARY" not in _everything(caught.value)
    assert caught.value.__context__ is None


# --- which key goes where ---------------------------------------------------

OPENAI_CANARY = "sk-DRADARCANARY-openai"


def _sent_authorization(config: LLMConfig, store: Store) -> str:
    client, seen = _client(_reply("groq"))
    _ask(LLM(config, store, http_client=client))
    return seen[0].headers["authorization"]


def _compatible(base_url: str, **extra: Any) -> LLMConfig:
    return _config("openai_compatible", base_url=base_url, **extra)


def test_openai_key_is_the_fallback_for_openai_itself(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    config = _compatible("https://api.openai.com/v1")
    assert _sent_authorization(config, store) == f"Bearer {OPENAI_CANARY}"


@pytest.mark.parametrize(
    "base_url",
    [
        "https://llm.example/v1",
        "https://api.openai.com.evil.example/v1",
        "https://eu.api.openai.com/v1",
    ],
)
def test_openai_key_is_not_sent_to_another_host(
    base_url: str, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    with pytest.raises(MissingKeyError) as caught:
        LLM(_compatible(base_url), store)
    assert "api_key_env" in str(caught.value)
    assert "DRADARCANARY" not in str(caught.value)


@pytest.mark.parametrize("base_url", ["http://localhost:8000/v1", "http://[::1]:8000/v1"])
def test_openai_key_is_not_sent_to_this_machine(
    base_url: str, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    assert _sent_authorization(_compatible(base_url), store) == "Bearer not-needed"


@pytest.mark.parametrize("base_url", ["https://llm.example/v1", "http://localhost:8000/v1"])
def test_a_named_key_variable_is_honoured(
    base_url: str, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _compatible(base_url, api_key_env="MY_KEY")
    with pytest.raises(MissingKeyError, match="MY_KEY"):
        LLM(config, store)
    monkeypatch.setenv("MY_KEY", KEY)
    assert _sent_authorization(config, store) == f"Bearer {KEY}"


@pytest.mark.parametrize("prefix", ["sk-ant-oat", "sk-ant-ort"])
@pytest.mark.parametrize("provider", [*PROVIDERS, "openai_compatible"])
def test_a_claude_login_token_is_refused(
    provider: str, prefix: str, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_KEY", f" {prefix}01-DRADARCANARY\n")
    extra: dict[str, Any] = {"api_key_env": "MY_KEY"}
    if provider == "openai_compatible":
        extra["base_url"] = "https://llm.example/v1"
    with pytest.raises(LLMError) as caught:
        LLM(_config(provider, **extra), store)
    assert str(caught.value) == (
        "MY_KEY holds a Claude login token, not an API key. delta-radar only uses API keys."
    )
    assert "DRADARCANARY" not in _everything(caught.value)


# --- replies with parts missing ---------------------------------------------


def _openai_body(**changes: Any) -> httpx2.Response:
    return httpx2.Response(200, json=json.loads(_reply("groq").content) | changes)


def _choice(message: object, finish_reason: str) -> list[dict[str, object]]:
    return [{"index": 0, "message": message, "finish_reason": finish_reason}]


@pytest.mark.parametrize("choices", [[], None, [None]])
def test_no_choices(choices: object, store: Store) -> None:
    client, _ = _client(_openai_body(choices=choices), _openai_body(choices=choices))
    with pytest.raises(ModelOutputError):
        _ask(LLM(_config("groq"), store, http_client=client))
    (row,) = _usage(store)
    assert (row.calls, row.in_tokens, row.out_tokens) == (2, 200, 40)


def test_no_message_on_a_filtered_reply(store: Store) -> None:
    client, _ = _client(_openai_body(choices=_choice(None, "content_filter")))
    with pytest.raises(ModelOutputError, match="refused"):
        _ask(LLM(_config("groq"), store, http_client=client))
    assert _usage(store)[0].in_tokens == 100


def test_no_message_on_a_stopped_reply(store: Store) -> None:
    client, _ = _client(_openai_body(choices=_choice(None, "stop")), _openai_body())
    assert _ask(LLM(_config("groq"), store, http_client=client)).score == 2


@pytest.mark.parametrize(
    "usage", [{"prompt_tokens": 100}, {"prompt_tokens": 100, "completion_tokens": None}]
)
def test_usage_with_a_count_missing(usage: dict[str, Any], store: Store) -> None:
    client, _ = _client(_openai_body(usage=usage))
    config = _config("groq", prices={"some-model": {"input": 1, "output": 1}})
    assert _ask(LLM(config, store, http_client=client)).score == 2
    (row,) = _usage(store)
    assert (row.in_tokens, row.out_tokens, row.unpriced_calls) == (100, 0, 1)


@pytest.mark.parametrize(
    ("changes", "logged"),
    [
        ({"usage": None}, (0, 0)),
        ({"usage": {"input_tokens": 100}}, (100, 0)),
        ({"usage": {"output_tokens": 20}}, (0, 20)),
    ],
)
def test_anthropic_usage_with_a_count_missing(
    changes: dict[str, Any], logged: tuple[int, int], store: Store
) -> None:
    body = json.loads(_reply("anthropic").content) | changes
    client, _ = _client(httpx2.Response(200, json=body))
    assert _ask(LLM(_config("anthropic"), store, http_client=client)).score == 2
    (row,) = _usage(store)
    assert (row.in_tokens, row.out_tokens, row.unpriced_calls) == (*logged, 1)


def test_anthropic_reply_without_content(store: Store) -> None:
    body = json.loads(_reply("anthropic").content) | {"content": None}
    client, _ = _client(httpx2.Response(200, json=body), _reply("anthropic"))
    assert _ask(LLM(_config("anthropic"), store, http_client=client)).score == 2


# --- nested definitions, written out for the OpenAI-style providers ------------


class _Leaf(BaseModel):
    n: int


class _Tree(BaseModel):
    leaves: list[_Leaf]
    one: _Leaf = Field(description="the first")


class _Node(BaseModel):
    children: "list[_Node]"


def test_inline_writes_definitions_in_place_of_refs() -> None:
    schema = _inline(_Tree.model_json_schema())

    text = json.dumps(schema)
    assert "$ref" not in text
    assert "$defs" not in text
    assert schema["properties"]["leaves"]["items"]["properties"]["n"]["type"] == "integer"
    assert schema["properties"]["one"]["description"] == "the first"
    assert schema["properties"]["one"]["required"] == ["n"]


def test_inline_leaves_a_flat_schema_alone() -> None:
    assert _inline(Answer.model_json_schema()) == Answer.model_json_schema()


def test_inline_refuses_a_recursive_schema() -> None:
    with pytest.raises(ValueError, match="recursive"):
        _inline(_Node.model_json_schema())
