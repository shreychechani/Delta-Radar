"""User settings from config.toml.

A ConfigError message is safe to print (it never holds a value from the file), but it holds
the file path: never return it from an MCP tool.
"""

import re
import tomllib
from enum import StrEnum
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Literal, NamedTuple, get_args
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

Provider = Literal["anthropic", "openai_compatible", "groq", "ollama", "gemini"]
TaskName = Literal["rerank", "verify", "card", "expand", "briefing"]
JsonMode = Literal["json_object", "json_schema"]
ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


_ARCHIVES_WITHOUT_DOT = frozenset(
    ["gr-qc", "hep-ex", "hep-lat", "hep-ph", "hep-th", "math-ph", "nucl-ex", "nucl-th", "quant-ph"]
)


def is_category(text: str) -> bool:
    """An arXiv category (https://arxiv.org/category_taxonomy), not a whole archive."""
    dotted = re.fullmatch(r"[a-z]+(-[a-z]+)?\.[A-Za-z]{2,}(-[a-z]+)?", text)
    return dotted is not None or text in _ARCHIVES_WITHOUT_DOT


def _check_category(text: str) -> str:
    if not is_category(text):
        raise ValueError("use arXiv category names such as cs.LG, not a whole archive")
    return text


def _unique(items: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


Category = Annotated[str, AfterValidator(_check_category)]
SourceName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class Mode(StrEnum):
    KEY = "key"
    AGENT = "agent"
    BASIC = "basic"


class ConfigError(Exception):
    """The config file can't be used. The message is safe to print."""


class _Preset(NamedTuple):
    url: str | None
    key_env: str | None
    json_mode: JsonMode
    models: dict[TaskName, str]


_HAIKU = "claude-haiku-5-5"
_SONNET = "claude-sonnet-5-6"

_PRESETS: dict[Provider, _Preset] = {
    "anthropic": _Preset(
        "https://api.anthropic.com",
        "ANTHROPIC_API_KEY",
        "json_schema",  # unused: the Anthropic call always sends a schema
        {
            "rerank": _HAIKU,
            "verify": _HAIKU,
            "expand": _HAIKU,
            "card": _SONNET,
            "briefing": _SONNET,
        },
    ),
    "groq": _Preset("https://api.groq.com/openai/v1", "GROQ_API_KEY", "json_object", {}),
    "gemini": _Preset(
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "GEMINI_API_KEY",
        "json_schema",
        {},
    ),
    "ollama": _Preset("http://localhost:11434/v1", None, "json_object", {}),
    "openai_compatible": _Preset(None, "OPENAI_API_KEY", "json_object", {}),
}

_MODEL = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _check_base_url(url: str, provider: Provider) -> None:
    """Raise ValueError with a fixed message: the URL may hold a secret."""
    # Checked first: urlsplit silently drops some of these characters.
    if any(char.isspace() or not char.isprintable() for char in url):
        raise ValueError("base_url must not contain spaces or control characters")
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises on a port that isn't a number
    except ValueError:
        raise ValueError("base_url is not a valid URL") from None
    if parts.username is not None or parts.password is not None:
        raise ValueError("base_url must not contain a user name or password")
    if parts.query or parts.fragment:
        raise ValueError("base_url must not contain a query or fragment")
    host = parts.hostname
    if host and parts.scheme == "https":
        return
    if host and parts.scheme == "http" and (provider == "ollama" or is_loopback(host)):
        return
    raise ValueError("base_url must use https (http is allowed for this machine and for ollama)")


class Price(BaseModel):
    """USD per million tokens."""

    model_config = _MODEL

    input: float = Field(ge=0, allow_inf_nan=False)
    output: float = Field(ge=0, allow_inf_nan=False)


class LLMConfig(BaseModel):
    model_config = _MODEL

    provider: Provider
    base_url: str | None = None
    api_key_env: str | None = None
    models: dict[TaskName | Literal["default"], ModelName] = {}
    prices: dict[str, Price] = {}

    @field_validator("api_key_env")
    @classmethod
    def _env_var_name(cls, name: str | None) -> str | None:
        if name is None:
            return None
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
            raise ValueError(
                "must be the name of an environment variable, such as MY_API_KEY, not the key itself"
            )
        if "OAUTH" in name or re.search(r"(^|_)(AUTH|ACCESS|REFRESH|SESSION|IDENTITY)_TOKEN", name):
            raise ValueError("names a login token; delta-radar only uses API keys")
        return name

    @model_validator(mode="after")
    def _complete(self) -> "LLMConfig":
        if self.base_url is not None:
            _check_base_url(self.base_url, self.provider)
        elif _PRESETS[self.provider].url is None:
            raise ValueError(f"base_url must be set for {self.provider}")
        missing = [task for task in get_args(TaskName) if task not in self.models]
        if missing and "default" not in self.models and not _PRESETS[self.provider].models:
            raise ValueError(f"set models.default, or models for: {', '.join(missing)}")
        return self

    @property
    def url(self) -> str:
        url = self.base_url or _PRESETS[self.provider].url
        assert url is not None  # noqa: S101  (_complete guarantees it)
        return url

    @property
    def key_env(self) -> str | None:
        """The variable that holds the key, or None when no variable may be read."""
        # OpenAI's key goes to OpenAI and nowhere else.
        if (
            self.api_key_env is None
            and self.provider == "openai_compatible"
            and urlsplit(self.url).hostname != "api.openai.com"
        ):
            return None
        return self.api_key_env or _PRESETS[self.provider].key_env

    @property
    def json_mode(self) -> JsonMode:
        return _PRESETS[self.provider].json_mode

    def model_for(self, task: TaskName) -> str:
        return (
            self.models.get(task)
            or self.models.get("default")
            or _PRESETS[self.provider].models[task]
        )


class Config(BaseModel):
    model_config = _MODEL

    mode: Mode = Mode.BASIC
    llm: LLMConfig | None = None
    categories: Annotated[
        tuple[Category, ...], AfterValidator(_unique), Field(min_length=1, max_length=30)
    ] = ("cs.LG", "cs.CL", "cs.AI", "cs.CV", "cs.IR", "stat.ML")
    sources: Annotated[tuple[SourceName, ...], AfterValidator(_unique), Field(min_length=1)] = (
        "arxiv",
    )
    hf_daily: bool = True

    @model_validator(mode="after")
    def _key_mode_needs_llm(self) -> "Config":
        if self.mode is Mode.KEY and self.llm is None:
            raise ValueError('mode = "key" needs an [llm] section')
        return self


def config_path() -> Path:
    return Path.home() / ".config/delta/config.toml"


def _describe(error: ValidationError) -> str:
    """Field and reason for each problem, never the value."""
    problems: dict[str, None] = {}
    for item in error.errors(include_url=False, include_context=False, include_input=False):
        # Table keys are user text and could be a pasted key: show only plain words.
        field = ".".join(
            part if re.fullmatch(r"[a-z_]{1,32}", part) else "?"
            for part in map(str, item["loc"])
            if part != "[key]"
        )
        reason = item["msg"].removeprefix("Value error, ")
        problems[f"{field}: {reason}" if field else reason] = None
    return "; ".join(problems)


def load_config(path: Path | None = None) -> Config:
    """Read config.toml. No file means basic mode."""
    path = config_path() if path is None else path
    # Raise outside each except block: the original exception can hold file content,
    # so it must not stay on the ConfigError as its cause or context.
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        return Config()
    except OSError as error:
        problem = f"can't be read ({error.strerror})"
    except UnicodeDecodeError:
        problem = "is not UTF-8 text"
    except tomllib.TOMLDecodeError as error:
        # The parser's text can quote keys from the file: keep only the position.
        where = re.search(r"\(at (line \d+, column \d+|end of document)\)$", str(error))
        problem = f"is not valid TOML{f' ({where[1]})' if where else ''}"
    except (ValueError, RecursionError):  # a huge integer or very deep nesting
        problem = "is not valid TOML"
    else:
        try:
            return Config.model_validate(data)
        except ValidationError as error:
            problem = f"has a bad setting. {_describe(error)}"
    raise ConfigError(f"{path} {problem}")
