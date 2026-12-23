import contextlib

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from delta_radar.yamlfile import YamlError, load_yaml

CANARY = "DRADARCANARY"


def _error(text: str) -> str:
    with pytest.raises(YamlError) as caught:
        load_yaml(text)
    # Nothing from the library (which quotes the file) may stay attached.
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None
    assert CANARY not in str(caught.value)
    return str(caught.value)


def test_values_stay_text():
    text = "seeds: [2410.12340, no, 007, 2026-01-01, null]"
    assert load_yaml(text) == {"seeds": ["2410.12340", "no", "007", "2026-01-01", "null"]}


def test_an_empty_file_is_none():
    assert load_yaml("") is None


@pytest.mark.parametrize(
    "text",
    [
        "a: !!python/object/apply:os.system [echo]",
        "!!python/object:os.system {a: b}",
        "a: !!python/name:os.system ''",
    ],
)
def test_a_tag_gives_plain_data(text: str):
    value = load_yaml(text)
    assert type(value) is dict
    assert all(type(item) in (str, list, dict) for item in value.values())


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (f"a: &x {CANARY}\nb: *x", "line 2: aliases are not supported"),
        (f"a: &x [{CANARY}]\nb: &y [*x, *x]\nc: [*y, *y]", "line 2: aliases are not supported"),
        (f"a: &x [*x, {CANARY}]", "line 1: aliases are not supported"),
        (f"{CANARY}: 1\nb: 2\n{CANARY}: 3", "line 3: this key appears twice"),
        (f"a:\n  {CANARY}: 1\n  '{CANARY}': 2", "line 3: this key appears twice"),
        (f"a: 1\n{CANARY}: [", "line 2: is not valid YAML"),
        (f"a: {CANARY}\n---\nb: 1", "line 2: is not valid YAML"),
        (f"[{CANARY}]: 1", "line 1: is not valid YAML"),
        (f"a: {CANARY}\x00", "is not valid YAML"),
        (f"a: {CANARY}\ud800", "is not valid YAML"),
    ],
)
def test_the_reasons(text: str, message: str):
    assert _error(text) == message


def test_the_size_limit():
    at_limit = "a: " + "x" * (65_536 - 3)
    assert load_yaml(at_limit) == {"a": "x" * (65_536 - 3)}
    assert _error(at_limit + "x") == "is too large"
    assert _error("a: " + "é" * 40_000) == "is too large"  # bytes, not characters
    assert _error(CANARY * 1_000_000) == "is too large"


@pytest.mark.parametrize(
    "text",
    [
        "[" * 60_000,
        "{a: " * 15_000,
        "- " * 30_000,
        '"\\UFFFFFFFF"',  # OverflowError in PyYAML
        '"\\U00110000"',  # ValueError
        "%YAML " + "1" * 10_000 + ".1\n---\na",
    ],
)
def test_hostile_input_ends_in_our_error(text: str):
    assert _error(text).endswith("is not valid YAML")


_PIECES = st.sampled_from(
    ["[", "]", "{", "}", ":", " ", "\n", "- ", "? ", "&a ", "*a", "!", "!!python/object", "'", '"',
     "\\U", "F", "0", "%YAML ", "%TAG ", "---", "...", "|", ">", "#", "<<", "\t", "a", ",", "@"]
)  # fmt: skip


@settings(max_examples=500)
@given(st.one_of(st.text(), st.lists(_PIECES, max_size=60).map("".join)))
def test_any_text_loads_or_raises_our_error(text: str):
    with contextlib.suppress(YamlError):
        load_yaml(text)
