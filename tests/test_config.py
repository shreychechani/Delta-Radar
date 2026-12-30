"""config.py: presets, validation, and no secret in any error."""

import json
import traceback
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from delta_radar.config import (
    Config,
    ConfigError,
    LLMConfig,
    Mode,
    config_path,
    is_category,
    load_config,
)

TASKS = ("rerank", "verify", "card", "expand", "briefing")


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def error_for(tmp_path: Path, text: str) -> str:
    with pytest.raises(ConfigError) as info:
        load_config(write(tmp_path, text))
    return str(info.value)


def llm_toml(body: str) -> str:
    return f'mode = "key"\n[llm]\n{body}\n'


def test_config_path_is_under_home(tmp_path):
    assert config_path() == tmp_path / ".config" / "delta" / "config.toml"


def test_missing_file_means_basic_mode(tmp_path):
    config = load_config(tmp_path / "nope.toml")
    assert config == Config()
    assert config.mode is Mode.BASIC
    assert config.llm is None


def test_default_path_is_read():
    path = config_path()
    path.parent.mkdir(parents=True)
    path.write_text('mode = "agent"\n', encoding="utf-8")
    assert load_config().mode is Mode.AGENT


@pytest.mark.parametrize(
    ("provider", "url", "key_env", "json_mode"),
    [
        ("anthropic", "https://api.anthropic.com", "ANTHROPIC_API_KEY", "json_schema"),
        ("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "json_object"),
        (
            "gemini",
            "https://generativelanguage.googleapis.com/v1beta/openai/",
            "GEMINI_API_KEY",
            "json_schema",
        ),
        ("ollama", "http://localhost:11434/v1", None, "json_object"),
    ],
)
def test_presets(provider, url, key_env, json_mode):
    llm = LLMConfig(provider=provider, models={"default": "m"})
    assert (llm.url, llm.key_env, llm.json_mode) == (url, key_env, json_mode)


def test_openai_compatible_preset():
    llm = LLMConfig(
        provider="openai_compatible", base_url="https://x.example/v1", models={"default": "m"}
    )
    assert (llm.url, llm.key_env, llm.json_mode) == ("https://x.example/v1", None, "json_object")


def test_openai_key_is_the_default_only_for_openai():
    llm = LLMConfig(
        provider="openai_compatible",
        base_url="https://api.openai.com/v1",
        models={"default": "m"},
    )
    assert llm.key_env == "OPENAI_API_KEY"


def test_openai_compatible_needs_base_url(tmp_path):
    message = error_for(
        tmp_path, llm_toml('provider = "openai_compatible"\nmodels = {default = "m"}')
    )
    assert "base_url" in message


def test_anthropic_default_models():
    llm = LLMConfig(provider="anthropic")
    assert [llm.model_for(task) for task in TASKS] == [
        "claude-haiku-5-5",
        "claude-haiku-5-5",
        "claude-sonnet-5-6",
        "claude-haiku-5-5",
        "claude-sonnet-5-6",
    ]


def test_model_for_order():
    llm = LLMConfig(provider="anthropic", models={"default": "d", "card": "c"})
    assert llm.model_for("card") == "c"
    assert llm.model_for("rerank") == "d"


def test_full_file_loads(tmp_path):
    config = load_config(
        write(
            tmp_path,
            llm_toml(
                'provider = "groq"\napi_key_env = "MY_KEY"\nmodels = {default = "m"}\n'
                '[llm.prices."m"]\ninput = 1\noutput = 2'
            ),
        )
    )
    assert config.mode is Mode.KEY
    assert config.llm is not None
    assert config.llm.key_env == "MY_KEY"
    assert config.llm.prices["m"].output == 2.0


def test_models_are_frozen():
    with pytest.raises(ValidationError):
        Config().mode = Mode.KEY  # type: ignore[misc]


def test_key_mode_needs_llm(tmp_path):
    message = error_for(tmp_path, 'mode = "key"\n')
    assert "[llm]" in message
    assert "config.toml" in message


@pytest.mark.parametrize("provider", ["groq", "gemini", "ollama"])
def test_provider_without_defaults_needs_models(tmp_path, provider):
    message = error_for(tmp_path, llm_toml(f'provider = "{provider}"'))
    assert "models" in message


def test_all_five_tasks_are_enough():
    llm = LLMConfig(provider="groq", models={task: task for task in TASKS})
    assert llm.model_for("verify") == "verify"


def test_four_tasks_are_not_enough(tmp_path):
    models = ", ".join(f'{task} = "m"' for task in TASKS[:-1])
    message = error_for(tmp_path, llm_toml(f'provider = "groq"\nmodels = {{{models}}}'))
    assert "models" in message


@pytest.mark.parametrize(
    "name",
    ["sk-ant-abc", "lower_case", "1KEY", "", "KEY\n", "ANTHROPIC_AUTH_TOKEN", "X_OAUTH_TOKEN"],
)
def test_bad_api_key_env(tmp_path, name):
    message = error_for(
        tmp_path, llm_toml(f'provider = "anthropic"\napi_key_env = {json.dumps(name)}')
    )
    assert "llm.api_key_env" in message


@pytest.mark.parametrize("task", ["default", "card"])
@pytest.mark.parametrize("value", ["", "   ", " \t\n"])
def test_blank_model_is_refused(tmp_path, task, value):
    body = f'provider = "anthropic"\nmodels = {{{task} = {json.dumps(value)}}}'
    assert f"llm.models.{task}" in error_for(tmp_path, llm_toml(body))


@pytest.mark.parametrize(
    "name",
    [
        "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
        "CLAUDE_CODE_SESSION_ACCESS_TOKEN",
        "CODEX_ACCESS_TOKEN",
        "ANTHROPIC_IDENTITY_TOKEN",
        "OAUTH_TOKEN",
        "AUTH_TOKEN",
        "REFRESH_TOKEN",
        "X_SESSION_TOKEN_FILE",
        "MYOAUTHKEY",
    ],
)
def test_login_token_names_are_refused(tmp_path, name):
    body = f'provider = "anthropic"\napi_key_env = "{name}"'
    assert "login token" in error_for(tmp_path, llm_toml(body))


@pytest.mark.parametrize(
    "name",
    [
        "ANTHROPIC_ADMIN_KEY",
        "OPENAI_ADMIN_KEY",
        "ADMIN_KEY",
        "ANTHROPIC_ADMIN_API_KEY",
        "OPENAI_ADMIN_KEY_2",
        "ADMIN_API_KEY",
    ],
)
def test_admin_key_names_are_refused(tmp_path, name):
    body = f'provider = "anthropic"\napi_key_env = "{name}"'
    message = error_for(tmp_path, llm_toml(body))
    assert "names an admin key; delta-radar only uses normal API keys" in message


@pytest.mark.parametrize("name", ["HF_TOKEN", "MY_API_TOKEN", "XAUTH_TOKEN"])
def test_other_token_names_are_allowed(name):
    assert LLMConfig(provider="anthropic", api_key_env=name).key_env == name


@pytest.mark.parametrize("field", ["input", "output"])
@pytest.mark.parametrize("value", ["inf", "nan"])
def test_price_must_be_finite(tmp_path, field, value):
    prices = {"input": "1", "output": "1", field: value}
    body = (
        'provider = "anthropic"\n[llm.prices.m]\n'
        f"input = {prices['input']}\noutput = {prices['output']}"
    )
    assert f"llm.prices.m.{field}" in error_for(tmp_path, llm_toml(body))


@pytest.mark.parametrize(
    "text",
    ["x = " + "1" * 10_000, "x = " + "[" * 100_000 + "]" * 100_000],
    ids=["huge-integer", "deep-array"],
)
def test_parser_limits_are_config_errors(tmp_path, text):
    with pytest.raises(ConfigError, match="is not valid TOML") as info:
        load_config(write(tmp_path, text))
    assert info.value.__context__ is None


@pytest.mark.parametrize(
    "url",
    [
        " https://example.com",
        "https://example.com ",
        "https://exa mple.com",
        "https://example.com/v1\n",
        "https://exam\tple.com",
        "https://example.com/\x00",
        "https://example.com/\x7f",
        "https://example.com/\u00a0",
        "https://example.com/v1?key=DRADARCANARY",
        "https://example.com/v1#DRADARCANARY",
    ],
)
def test_base_url_refuses_whitespace_query_and_fragment(tmp_path, url):
    # \uXXXX escapes from json.dumps are valid TOML; TOML also needs DEL escaped.
    quoted = json.dumps(url).replace("\x7f", "\\u007f")
    message = error_for(tmp_path, llm_toml(f'provider = "anthropic"\nbase_url = {quoted}'))
    assert "llm: base_url" in message
    assert "example" not in message
    assert "DRADARCANARY" not in message


@pytest.mark.parametrize(
    ("provider", "url"),
    [
        ("anthropic", "https://proxy.example"),
        ("groq", "http://localhost:8000/v1"),
        ("groq", "http://127.0.0.1:8000"),
        ("groq", "http://[::1]:8000"),
        ("ollama", "http://gpu-box.lan:11434/v1"),
    ],
)
def test_allowed_base_urls(provider, url):
    llm = LLMConfig(provider=provider, base_url=url, models={"default": "m"})
    assert llm.url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "http://localhost.example.com",
        "ftp://example.com",
        "example.com",
        "https://",
        "https://user:pw@example.com",
        "https://user@example.com",
        "https://:pw@example.com",
        "https://[not-an-ip",
        "https://example.com:notaport",
    ],
)
def test_refused_base_urls(tmp_path, url):
    message = error_for(tmp_path, llm_toml(f'provider = "anthropic"\nbase_url = {json.dumps(url)}'))
    assert "base_url" in message


def test_ollama_still_refuses_credentials_in_url(tmp_path):
    body = 'provider = "ollama"\nbase_url = "http://u:p@host"\nmodels = {default = "m"}'
    assert "base_url" in error_for(tmp_path, llm_toml(body))


@pytest.mark.parametrize(
    ("text", "field"),
    [
        ('colour = "red"\n', "colour"),
        (llm_toml('provider = "anthropic"\nmodle = "x"'), "llm.modle"),
        ('mode = "turbo"\n', "mode"),
        (llm_toml('provider = "acme"'), "llm.provider"),
        (llm_toml('provider = "anthropic"\nmodels = {chat = "x"}'), "llm.models"),
        (
            llm_toml('provider = "anthropic"\n[llm.prices.m]\ninput = -1\noutput = 1'),
            "llm.prices.m.input",
        ),
        ("mode = \n", "line 1"),
        ("mode = ", "TOML"),
    ],
)
def test_errors_name_file_and_field(tmp_path, text, field):
    message = error_for(tmp_path, text)
    assert "config.toml" in message
    assert field in message


def test_non_utf8_file(tmp_path):
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(ConfigError, match=r"config\.toml"):
        load_config(path)


def test_unreadable_path(tmp_path):
    with pytest.raises(ConfigError, match=str(tmp_path.name)):
        load_config(tmp_path)


def test_pasted_key_is_not_echoed(tmp_path):
    key = "sk-ant-api03-DRADARCANARY"
    message = error_for(tmp_path, llm_toml(f'provider = "anthropic"\napi_key_env = "{key}"'))
    assert "DRADARCANARY" not in message


# Fake keys in the shapes providers issue: a prefix, mixed case, digits.
fake_keys = st.builds(
    "{}-{}DRADARCANARY{}".format,
    st.sampled_from(["sk-ant-api03", "sk-proj", "gsk", "AIza"]),
    st.text("abcdefXYZ0123456789_-", max_size=20),
    st.text("abcdefXYZ0123456789_-", max_size=20),
)

# Every place a user could paste a key; "{}" takes the quoted key.
PASTE_SITES = [
    "{}",
    "{} = 1",
    "mode = {}",
    "llm = {}",
    "mode = {0}\nmode = {0}",
    "[{0}]\n[{0}]",
    "{0} = 1\n{0} = 2",
    "mode = ={}",
    "[llm]\nprovider = {}",
    '[llm]\nprovider = "anthropic"\n{} = "x"',
    '[llm]\nprovider = "anthropic"\napi_key_env = {}',
    '[llm]\nprovider = "anthropic"\nbase_url = {}',
    '[llm]\nprovider = "anthropic"\nmodels = {}',
    '[llm]\nprovider = "anthropic"\nmodels = {{{} = "m"}}',
    '[llm]\nprovider = "anthropic"\nmodels = {{card = [{}]}}',
    '[llm]\nprovider = "anthropic"\nprices = {{{} = 1}}',
    '[llm]\nprovider = "anthropic"\nprices = {{m = {{input = {}, output = 1}}}}',
]

# A key pasted inside a URL.
URL_SHAPES = ["https://{}@h", "https://u:{}@h", "http://{}", "https://[{}", "https://h:{}"]


def assert_hidden(path: Path, key: str) -> None:
    """The file is rejected, and the key is nowhere in the exception chain."""
    with pytest.raises(ConfigError) as info:
        load_config(path)
    caught = info.value
    chain: BaseException | None = caught
    while chain is not None:
        assert key not in str(chain)
        assert key not in repr(chain)
        chain = chain.__cause__ or chain.__context__
    assert key not in "".join(traceback.format_exception(caught))


@given(key=fake_keys, site=st.sampled_from(PASTE_SITES))
def test_key_never_appears_in_errors(tmp_path_factory, key, site):
    path = write(tmp_path_factory.mktemp("cfg"), site.format(json.dumps(key)))
    assert_hidden(path, key)


@given(key=fake_keys, shape=st.sampled_from(URL_SHAPES))
def test_key_in_url_never_appears_in_errors(tmp_path_factory, key, shape):
    text = llm_toml(f'provider = "anthropic"\nbase_url = {json.dumps(shape.format(key))}')
    assert_hidden(write(tmp_path_factory.mktemp("cfg"), text), key)


def test_source_defaults():
    config = Config()
    assert config.categories == ("cs.LG", "cs.CL", "cs.AI", "cs.CV", "cs.IR", "stat.ML")
    assert config.sources == ("arxiv",)
    assert config.hf_daily is True


def test_source_settings_load(tmp_path):
    text = (
        'categories = ["cs.LG", "hep-th", "cond-mat.mes-hall", "physics.acc-ph", "cs.LG"]\n'
        'sources = ["arxiv", "my_src-2", "arxiv"]\nhf_daily = false\n'
    )
    config = load_config(write(tmp_path, text))
    assert config.categories == ("cs.LG", "hep-th", "cond-mat.mes-hall", "physics.acc-ph")
    assert config.sources == ("arxiv", "my_src-2")
    assert config.hf_daily is False


@pytest.mark.parametrize(
    "name",
    [
        "gr-qc",
        "hep-ex",
        "hep-lat",
        "hep-ph",
        "math-ph",
        "nucl-ex",
        "nucl-th",
        "quant-ph",
        "q-bio.BM",
        "astro-ph.GA",
        "math.GT",
    ],
)
def test_more_categories(name):
    assert is_category(name)


@pytest.mark.parametrize("name", ["cs", "CS.LG", "cs.LG OR all:x", "cs.LG\n", "I.2.7", "", "cs."])
def test_bad_category(tmp_path, name):
    assert not is_category(name)
    message = error_for(tmp_path, f"categories = [{json.dumps(name)}]\n")
    assert "categories" in message
    assert "use arXiv category names such as cs.LG, not a whole archive" in message


def test_bad_category_is_not_echoed(tmp_path):
    assert_hidden(write(tmp_path, 'categories = ["DRADARCANARY"]\n'), "DRADARCANARY")


@pytest.mark.parametrize("name", ["", "Arxiv", "1x", "a b", "a" * 33, "DRADARCANARY"])
def test_bad_source_name(tmp_path, name):
    message = error_for(tmp_path, f"sources = [{json.dumps(name)}]\n")
    assert "sources" in message
    assert "DRADARCANARY" not in message


def test_category_and_source_counts(tmp_path):
    for text in ["categories = []", "sources = []"]:
        assert text.split()[0] in error_for(tmp_path, text)
    many = [f"cs.A{chr(97 + i // 26)}" + chr(97 + i % 26) for i in range(31)]
    assert "categories" in error_for(tmp_path, f"categories = {json.dumps(many)}")
    repeated = many[:30] + many[:30]
    assert (
        len(load_config(write(tmp_path, f"categories = {json.dumps(repeated)}")).categories) == 30
    )


def test_match_and_radar_defaults():
    config = Config()
    assert config.match.model_dump() == {
        "techniques": 0.45,
        "work": 0.30,
        "seeds": 0.25,
        "trusted_author": 0.10,
        "trusted_venue": 0.05,
        "code": 0.02,
        "votes": 0.04,
        "recency": 0.02,
    }
    assert config.radar.model_dump() == {
        "cadence": "weekly",
        "max_picks": 3,
        "min_score": 2,
        "basic_min_score": 0.60,
    }


def test_match_and_radar_load(tmp_path):
    text = '[match]\nseeds = 0\ncode = 0.2\n[radar]\ncadence = "daily"\nmax_picks = 1\n'
    config = load_config(write(tmp_path, text))
    assert (config.match.seeds, config.match.code) == (0, 0.2)
    assert (config.radar.cadence, config.radar.max_picks) == ("daily", 1)


@pytest.mark.parametrize(
    ("table", "line", "field"),
    [
        *[
            ("match", f"{name} = {value}", f"match.{name}")
            for name in ("techniques", "work", "seeds")
            for value in ("-0.1", "1.1", "nan", "inf")
        ],
        *[
            ("match", f"{name} = {value}", f"match.{name}")
            for name in ("trusted_author", "trusted_venue", "code", "votes", "recency")
            for value in ("-0.1", "0.21", "nan", "inf")
        ],
        ("match", "techniques = 0\nwork = 0\nseeds = 0", "match: techniques, work and seeds"),
        ("match", "speed = 1", "match.speed"),
        ("radar", 'cadence = "monthly"', "radar.cadence"),
        ("radar", "max_picks = 0", "radar.max_picks"),
        ("radar", "max_picks = 4", "radar.max_picks"),
        ("radar", "min_score = 0", "radar.min_score"),
        ("radar", "min_score = 3", "radar.min_score"),
        ("radar", "basic_min_score = -0.1", "radar.basic_min_score"),
        ("radar", "basic_min_score = 1.1", "radar.basic_min_score"),
        ("radar", "basic_min_score = nan", "radar.basic_min_score"),
        ("radar", "speed = 1", "radar.speed"),
    ],
)
def test_bad_match_and_radar_values_name_their_field(tmp_path, table, line, field):
    assert field in error_for(tmp_path, f"[{table}]\n{line}\n")
