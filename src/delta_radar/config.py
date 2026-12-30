"""User settings from config.toml.

A ConfigError message is safe to print (it never holds a value from the file), but it holds
the file path: never return it from an MCP tool.
"""

import json
import os
import re
import tempfile
import tomllib
from enum import StrEnum
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Any, Literal, NamedTuple, get_args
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
        if re.search(r"(^|_)ADMIN(_API)?_KEY", name):
            raise ValueError("names an admin key; delta-radar only uses normal API keys")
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


_Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
_Boost = Annotated[float, Field(ge=0, le=0.2, allow_inf_nan=False)]


class MatchConfig(BaseModel):
    """[match]: the weights of the local score."""

    model_config = _MODEL

    techniques: _Share = 0.45
    work: _Share = 0.30
    seeds: _Share = 0.25
    trusted_author: _Boost = 0.10
    trusted_venue: _Boost = 0.05
    code: _Boost = 0.02
    votes: _Boost = 0.04
    recency: _Boost = 0.02

    @model_validator(mode="after")
    def _something_to_weigh(self) -> "MatchConfig":
        if not (self.techniques or self.work or self.seeds):
            raise ValueError("techniques, work and seeds must not all be 0")
        return self


class RadarConfig(BaseModel):
    """[radar]: how often, how many, and how good a paper must be."""

    model_config = _MODEL

    cadence: Literal["daily", "weekly"] = "weekly"
    max_picks: int = Field(default=3, ge=1, le=3)
    """A user can ask for fewer, never more."""
    min_score: Literal[1, 2] = 2
    """The model's score."""
    basic_min_score: _Share = 0.60
    """The local score."""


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
    match: MatchConfig = MatchConfig()
    radar: RadarConfig = RadarConfig()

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


class LLMChoice(NamedTuple):
    provider: Provider
    model: str | None = None
    base_url: str | None = None


def write_private(path: Path, text: str) -> None:
    """Write a file only the user can read. A link at path is replaced, not written through."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")  # mode 0600
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as file:
            file.write(text)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _toml(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _llm_table(llm: LLMChoice) -> tuple[str, dict[str, Any]]:
    """The [llm] section as text, and as what parsing that text should give."""
    table: dict[str, Any] = {"provider": llm.provider}
    lines = ["[llm]", f"provider = {_toml(llm.provider)}"]
    if llm.base_url is not None:
        table["base_url"] = llm.base_url
        lines.append(f"base_url = {_toml(llm.base_url)}")
    if llm.model is not None:
        table["models"] = {"default": llm.model}
        lines.append(f"models = {{default = {_toml(llm.model)}}}")
    return "".join(f"{line}\n" for line in lines), table


def _set_mode(text: str, mode: Mode) -> str:
    """Change the value of the top-level mode, or add the line at the top."""
    first_table = re.search(r"^\[", text, re.MULTILINE)
    end = first_table.start() if first_table else len(text)
    found = re.compile(r"""^mode\s*=\s*("[^"]*"|'[^']*')""", re.MULTILINE).search(text, 0, end)
    if found is None:
        return f"mode = {_toml(mode)}\n{text}"
    return text[: found.start(1)] + _toml(mode) + text[found.end(1) :]


def _is_exactly(text: str, expected: dict[str, Any]) -> bool:
    """The text loads, and holds what we meant to write and nothing else."""
    try:
        text.encode("utf-8")
        data = tomllib.loads(text)
        Config.model_validate(data)
    except (ValueError, RecursionError):  # TOML, encoding and validation errors
        return False
    return data == expected


def save_choice(mode: Mode, llm: LLMChoice | None = None, path: Path | None = None) -> None:
    """Put the mode, and the model settings if there are none yet, into config.toml.

    The file is edited as text so that the user's comments stay.
    """
    path = config_path() if path is None else path
    current = load_config(path)  # a broken file is reported, never edited
    try:
        target = path.resolve()  # write to where a link points, so it stays a link
        try:
            old = target.read_bytes().decode("utf-8")
        except FileNotFoundError:
            old = None
        text = "# delta-radar settings. You can edit this file.\n" if old is None else old
        expected = tomllib.loads(text)
        add_llm = llm is not None and "llm" not in expected
        set_mode = old is None or "mode" not in expected or current.mode is not mode
        if not (add_llm or set_mode):
            return
        if set_mode:
            if old is None:
                text += f"mode = {_toml(mode)}\n"
            else:
                text = _set_mode(text, mode)
            expected["mode"] = mode.value
        if llm is not None and add_llm:
            section, expected["llm"] = _llm_table(llm)
            if text:
                text += "\n" if text.endswith("\n") else "\n\n"
            text += section
        if old is not None and "\r\n" in old:
            text = re.sub(r"(?<!\r)\n", "\r\n", text)
        if _is_exactly(text, expected):
            target.parent.mkdir(parents=True, exist_ok=True)
            write_private(target, text)
            return
        problem = f'could not be changed safely. Set mode = "{mode}" in it by hand.'
    except OSError as error:
        problem = f"can't be written ({error.strerror})"
    raise ConfigError(f"{path} {problem}")
