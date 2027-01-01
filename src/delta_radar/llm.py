"""The only model client (key mode), and the local Ollama probe.

Keys come from the environment variable the config names, and from nowhere else. An
LLMError message holds no key and no reply text. SDK and validation errors hold both, so
they are never kept as the cause or context of an error raised here.
"""

import html
import json
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import ModuleType
from typing import Any, Literal, NamedTuple, TypeVar
from urllib.parse import urlsplit

import httpx2
from pydantic import BaseModel, ValidationError

from delta_radar.config import LLMConfig, Price, TaskName, is_loopback
from delta_radar.sources.base import clean_text
from delta_radar.store import Store

T = TypeVar("T", bound=BaseModel)

_TIMEOUT = 120.0
_RETRIES = 3
_MAX_TOKENS = 16000
_REASON_CHARS = 500
_NO_KEY = "not-needed"
_WRAPPING = " \"'*_`\u201c\u201d\u2018\u2019"  # and curly quotes
_NOT_ALLOWED = ("<", ">", "://", "www.", "](")
# Claude login tokens (access and refresh). Product rule 7: never pass one on.
_LOGIN_TOKEN_PREFIXES = ("sk-ant-oat", "sk-ant-ort")
# The SDKs read these even when the key and URL are passed in. Hidden while a client is built.
_HIDDEN_ENV = (
    "ANTHROPIC_CUSTOM_HEADERS",
    "OPENAI_CUSTOM_HEADERS",
    "OPENAI_ORG_ID",
    "OPENAI_PROJECT_ID",
    "OPENAI_ADMIN_KEY",
)
_ENV_LOCK = threading.Lock()

# USD per million tokens: https://platform.claude.com/docs/en/about-claude/pricing
_ANTHROPIC_PRICES = {
    "claude-haiku-5-5": Price(input=0.10, output=0.50),
    "claude-haiku-4-5": Price(input=1, output=5),
    "claude-sonnet-5-6": Price(input=2, output=10),
    "claude-sonnet-5-5": Price(input=2, output=10),
    "claude-opus-5-6": Price(input=4, output=20),
    "claude-opus-5-5": Price(input=4, output=20),
}
# Haiku 5.5 costs more for a whole request whose prompt is longer than this.
_HAIKU_LONG_PROMPT = 100_000
_HAIKU_LONG_PRICE = Price(input=0.50, output=2.50)


class LLMError(Exception):
    """A model call failed. The message is safe to print."""


class MissingKeyError(LLMError):
    """The environment variable for the key is unset or empty."""


class ModelOutputError(LLMError):
    """The model replied, but not with something we can use."""


class _Reply(NamedTuple):
    text: str
    stop: Literal["done", "refused", "cut off", "other"]
    in_tokens: int | None  # None when the reply doesn't say
    out_tokens: int | None


_Send = Callable[[str, str, str, type[BaseModel]], _Reply]


def clean_line(text: str) -> str | None:
    """One safe line of model text, or None if it is empty or has a tag, link or markup."""
    # Entities first: they can hide a tag or a link, and a view would show them as they are.
    line = clean_text(html.unescape(text)).strip(_WRAPPING)
    if not line or any(mark in line.casefold() for mark in _NOT_ALLOWED):
        return None
    return line


def cost_usd(config: LLMConfig, model: str, in_tokens: int, out_tokens: int) -> float | None:
    """The price of a call, or None when we don't know it. Unknown is never zero."""
    price = config.prices.get(model)
    if price is None:
        if config.provider == "ollama":
            return 0.0
        if config.provider == "anthropic":
            price = _ANTHROPIC_PRICES.get(model)
            if model == "claude-haiku-5-5" and in_tokens > _HAIKU_LONG_PROMPT:
                price = _HAIKU_LONG_PRICE
    if price is None:
        return None
    return (in_tokens * price.input + out_tokens * price.output) / 1_000_000


def shown_env(name: str) -> str:
    """The variable name for a message, unless it looks like a key pasted by mistake."""
    parts = name.split("_")
    if len(name) <= 64 and len(parts) > 1 and all(len(part) <= 20 for part in parts):
        return name
    return "the variable named by api_key_env"


def _api_key(config: LLMConfig) -> str:
    if config.provider == "ollama":
        return _NO_KEY
    name = config.key_env
    key = "" if name is None else os.environ.get(name, "").strip()
    if not key:
        host = urlsplit(config.url).hostname or ""
        local = config.provider == "openai_compatible" and is_loopback(host)
        if local and config.api_key_env is None:
            return _NO_KEY
        if name is None:
            raise MissingKeyError(
                "Set api_key_env under [llm] in config.toml to the name of the environment"
                " variable that holds this server's key."
            )
        raise MissingKeyError(
            f"Set {shown_env(name)} in your shell. delta-radar reads it when it runs"
            " and never stores it."
        )
    assert name is not None  # noqa: S101  (there is a key, so there was a name)
    if key.startswith(_LOGIN_TOKEN_PREFIXES):
        raise LLMError(
            f"{shown_env(name)} holds a Claude login token, not an API key."
            " delta-radar only uses API keys."
        )
    # An HTTP library would quote a key it can't put in a header in its own error.
    if not (key.isascii() and key.isprintable()) or " " in key:
        raise LLMError(f"{shown_env(name)} holds characters that can't be in an API key.")
    return key


def _count(value: object) -> int | None:
    """A token count from a reply. The SDKs don't validate what a server sends."""
    return value if isinstance(value, int) and value >= 0 else None


@contextmanager
def _hidden_env() -> Iterator[None]:
    with _ENV_LOCK:
        saved = {name: os.environ.pop(name) for name in _HIDDEN_ENV if name in os.environ}
        try:
            yield
        finally:
            os.environ.update(saved)


def _anthropic_sender(
    config: LLMConfig, key: str, http_client: httpx2.Client | None, retries: int
) -> tuple[ModuleType, _Send]:
    import anthropic

    with _hidden_env():
        if http_client is None:
            # A redirect would send the prompt to a host the user didn't choose.
            http_client = anthropic.DefaultHttpxClient(follow_redirects=False)
        client = anthropic.Anthropic(
            api_key=key,
            base_url=config.url,
            timeout=_TIMEOUT,
            max_retries=retries,
            http_client=http_client,
            # The SDK can copy prompts into OpenTelemetry spans. delta-radar sends no telemetry.
            open_telemetry=False,
        )

    def send(model: str, system: str, user: str, schema: type[BaseModel]) -> _Reply:
        message = client.messages.create(
            model=model,
            max_tokens=_MAX_TOKENS,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={
                "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
            },
        )
        usage = message.usage
        in_tokens = _count(getattr(usage, "input_tokens", None))
        if in_tokens is not None:
            in_tokens += _count(getattr(usage, "cache_creation_input_tokens", None)) or 0
            in_tokens += _count(getattr(usage, "cache_read_input_tokens", None)) or 0
        reason = message.stop_reason
        return _Reply(
            "".join(block.text for block in message.content or [] if block.type == "text"),
            "done"
            if reason == "end_turn"
            else "refused"
            if reason == "refusal"
            else "cut off"
            if reason == "max_tokens"
            else "other",
            in_tokens,
            _count(getattr(usage, "output_tokens", None)),
        )

    return anthropic, send


def _inline(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema with nested definitions written in place of each $ref.

    Gemini's list of supported keywords names neither $ref nor $defs.
    """
    definitions = schema.get("$defs", {})

    def walk(node: Any, inside: frozenset[str]) -> Any:
        if isinstance(node, list):
            return [walk(item, inside) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str):
            name = ref.removeprefix("#/$defs/")
            if name in inside:
                raise ValueError("a recursive schema can't be written out")
            beside = {key: value for key, value in node.items() if key != "$ref"}
            return walk({**definitions[name], **beside}, inside | {name})
        return {key: walk(value, inside) for key, value in node.items() if key != "$defs"}

    return walk(schema, frozenset())


def _openai_sender(
    config: LLMConfig, key: str, http_client: httpx2.Client | None, retries: int
) -> tuple[ModuleType, _Send]:
    import openai

    with _hidden_env():
        if http_client is None:
            # A redirect would send the prompt to a host the user didn't choose.
            http_client = openai.DefaultHttpxClient(follow_redirects=False)
        client = openai.OpenAI(
            api_key=key,
            base_url=config.url,
            timeout=_TIMEOUT,
            max_retries=retries,
            http_client=http_client,
        )

    def send(model: str, system: str, user: str, schema: type[BaseModel]) -> _Reply:
        json_schema = _inline(schema.model_json_schema())
        if config.json_mode == "json_object":
            system = (
                f"{system}\n\nAnswer with one JSON object that matches this JSON Schema:\n"
                f"{json.dumps(json_schema)}"
            )
            response_format = {"type": "json_object"}
        else:
            response_format = {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "schema": json_schema},
            }
        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            response_format=response_format,  # pyright: ignore[reportArgumentType]
        )
        choice = completion.choices[0] if completion.choices else None
        reason = getattr(choice, "finish_reason", None)
        message = getattr(choice, "message", None)
        usage = completion.usage
        return _Reply(
            getattr(message, "content", None) or "",
            "refused"
            if reason == "content_filter" or getattr(message, "refusal", None)
            else "cut off"
            if reason == "length"
            else "done"
            if reason == "stop"
            else "other",
            _count(getattr(usage, "prompt_tokens", None)),
            _count(getattr(usage, "completion_tokens", None)),
        )

    return openai, send


def _reason(error: ValidationError) -> str:
    """Field and message for each problem, to send back to the model.

    Inputs are left out, but a field name or a validator's message can still repeat part of
    the reply, so this text is never put in an error or shown to the user.
    """
    problems = []
    for item in error.errors(include_url=False, include_context=False, include_input=False):
        field = ".".join(map(str, item["loc"]))
        problems.append(f"{field}: {item['msg']}" if field else item["msg"])
    return "; ".join(problems)[:_REASON_CHARS]


class LLM:
    def __init__(
        self,
        config: LLMConfig,
        store: Store,
        *,
        http_client: httpx2.Client | None = None,
        _max_retries: int = _RETRIES,
    ) -> None:
        self._config = config
        self._store = store
        build = _anthropic_sender if config.provider == "anthropic" else _openai_sender
        key = _api_key(config)
        # Raised after the except block: a proxy error can quote the proxy's password.
        try:
            self._sdk, self._send = build(config, key, http_client, _max_retries)
        except Exception as error:
            failure = type(error).__name__
        else:
            return
        raise LLMError(
            f"Could not set up the {config.provider} client ({failure}). Check your proxy settings."
        )

    def complete_json(
        self,
        task: TaskName,
        system: str,
        user: str,
        schema: type[T],
        *,
        run_id: str | None = None,
    ) -> T:
        """Ask for JSON that matches the schema, with one more try if it doesn't."""
        model = self._config.model_for(task)
        who = f"{model} at {self._config.provider}"
        prompt = user
        for _ in range(2):
            reply = self._call(model, system, prompt, schema)
            self._log(task, model, reply, run_id)
            if reply.stop == "refused":
                raise ModelOutputError(f"{who} refused to answer.")
            if reply.stop == "cut off":
                raise ModelOutputError(f"The answer from {who} was cut off at the token limit.")
            if reply.stop == "done":
                try:
                    return schema.model_validate_json(reply.text)
                except ValidationError as error:
                    reason = _reason(error)
            else:
                reason = "reply: it did not finish normally"
            prompt = (
                f"{user}\n\nYour previous answer was not valid: {reason}."
                " Answer again with corrected JSON only."
            )
        raise ModelOutputError(f"{who} did not return valid JSON, even on a second try.")

    def _call(self, model: str, system: str, user: str, schema: type[BaseModel]) -> _Reply:
        # Raised after the except block, so the SDK's error is not left on ours.
        try:
            return self._send(model, system, user, schema)
        except Exception as error:
            message = self._explain(error, model)
        raise LLMError(message)

    def _explain(self, error: Exception, model: str) -> str:
        sdk = self._sdk
        provider = self._config.provider
        if isinstance(error, (sdk.AuthenticationError, sdk.PermissionDeniedError)):
            return f"{provider} refused the key in {shown_env(self._config.key_env or '')}."
        if isinstance(error, sdk.NotFoundError):
            if provider == "ollama":
                return f"Ollama has no model called {model}. Run: ollama pull {model}"
            return f"{provider} has no model called {model}."
        if isinstance(error, sdk.RateLimitError):
            return f"{provider} rate limit reached. Try again later."
        if isinstance(error, sdk.APIConnectionError):
            if provider == "ollama":
                if is_loopback(urlsplit(self._config.url).hostname or ""):
                    return "Ollama isn't running on this machine."
                return "The Ollama server in config.toml did not answer."
            return f"Could not reach {provider}."
        if isinstance(error, sdk.APIStatusError):
            return f"{provider} returned HTTP {getattr(error, 'status_code', 'error')}."
        return f"The call to {provider} failed ({type(error).__name__})."

    def _log(self, task: TaskName, model: str, reply: _Reply, run_id: str | None) -> None:
        cost = None
        if reply.in_tokens is not None and reply.out_tokens is not None:
            cost = cost_usd(self._config, model, reply.in_tokens, reply.out_tokens)
        self._store.log_usage(
            task=task,
            provider=self._config.provider,
            model=model,
            in_tokens=reply.in_tokens or 0,
            out_tokens=reply.out_tokens or 0,
            cost_usd=cost,
            run_id=run_id,
        )


def is_cloud_name(model: str) -> bool:
    """Whether an Ollama model's tag says it runs on ollama.com."""
    tag = model.rpartition(":")[2] if ":" in model else ""
    return tag == "cloud" or tag.endswith("-cloud")


class _Model(BaseModel):
    name: str
    remote_host: str | None = None

    @property
    def is_cloud(self) -> bool:
        """Listed by the local server but run elsewhere (https://docs.ollama.com/api/tags)."""
        return bool(self.remote_host) or is_cloud_name(self.name)


class _Tags(BaseModel):
    models: list[_Model]


def ollama_models(http_client: httpx2.Client | None = None) -> list[str] | None:
    """The models that run in this machine's Ollama, or None if no Ollama answers."""
    # trust_env=False: a proxy from the environment has no business with a local probe.
    client = httpx2.Client(trust_env=False) if http_client is None else http_client
    try:
        response = client.get(
            "http://localhost:11434/api/tags", timeout=0.5, follow_redirects=False
        )
        response.raise_for_status()
        models = _Tags.model_validate_json(response.content).models
        return [model.name for model in models if not model.is_cloud]
    except (httpx2.HTTPError, ValueError):
        return None
    finally:
        if http_client is None:
            client.close()
