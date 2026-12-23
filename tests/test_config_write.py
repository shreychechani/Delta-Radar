"""config.py: write_private and save_choice, which edits config.toml and keeps comments."""

import os
import stat
import tomllib
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar.config import (
    ConfigError,
    LLMChoice,
    Mode,
    config_path,
    load_config,
    save_choice,
    write_private,
)

GROQ = LLMChoice("groq", "openai/gpt-oss-20b")


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_bytes(text.encode("utf-8"))
    return path


def read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def file_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# --- write_private ------------------------------------------------------------


def test_write_private_makes_a_0600_file(tmp_path: Path) -> None:
    path = tmp_path / "a"
    write_private(path, "one\r\ntwo é\n")
    assert path.read_bytes() == "one\r\ntwo é\n".encode()
    assert file_mode(path) == 0o600
    assert list(tmp_path.glob("*")) == [path]


def test_write_private_tightens_an_existing_file(tmp_path: Path) -> None:
    path = write(tmp_path, "old")
    path.chmod(0o644)
    write_private(path, "new")
    assert (read(path), file_mode(path)) == ("new", 0o600)


def test_write_private_replaces_a_link(tmp_path: Path) -> None:
    target = tmp_path / "secret"
    target.write_text("keep", encoding="utf-8")
    link = tmp_path / "scan.json"
    link.symlink_to(target)
    write_private(link, "new")
    assert not link.is_symlink()
    assert (read(link), read(target)) == ("new", "keep")


def test_write_private_leaves_nothing_behind_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(tmp_path, "old")

    def fail(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="No space"):
        write_private(path, "new")
    assert read(path) == "old"
    assert list(tmp_path.glob("*")) == [path]


# --- save_choice, no file -----------------------------------------------------


def test_a_new_file(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "config.toml"
    save_choice(Mode.KEY, LLMChoice("openai_compatible", "m-é", "https://api.openai.com/v1"), path)
    assert read(path).startswith("#")
    assert tomllib.loads(read(path)) == {
        "mode": "key",
        "llm": {
            "provider": "openai_compatible",
            "base_url": "https://api.openai.com/v1",
            "models": {"default": "m-é"},
        },
    }
    assert "m-é" in read(path)
    assert file_mode(path) == 0o600


def test_a_new_file_without_llm_at_the_default_path() -> None:
    save_choice(Mode.BASIC)
    assert tomllib.loads(read(config_path())) == {"mode": "basic"}


def test_a_new_file_for_anthropic_has_no_models_line(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save_choice(Mode.KEY, LLMChoice("anthropic"), path)
    assert tomllib.loads(read(path))["llm"] == {"provider": "anthropic"}


@pytest.mark.parametrize(
    "llm",
    [None, LLMChoice("groq"), LLMChoice("openai_compatible", "m"), LLMChoice("groq", "a\x7f")],
)
def test_a_new_file_that_would_not_load_is_not_written(
    tmp_path: Path, llm: LLMChoice | None
) -> None:
    path = tmp_path / "config.toml"
    with pytest.raises(ConfigError, match="could not be changed safely"):
        save_choice(Mode.KEY, llm, path)
    assert list(tmp_path.glob("*")) == []


# --- save_choice, existing file -----------------------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('mode = "basic"  # mine\n', 'mode = "agent"  # mine\n'),
        ("# top\nmode='basic' # \"basic\"\n", '# top\nmode="agent" # "basic"\n'),
        ("# top\nhf_daily = false\n", 'mode = "agent"\n# top\nhf_daily = false\n'),
        ('mode = "key"\r\n[llm]\r\nprovider = "anthropic"\r\n', None),
        ("", 'mode = "agent"\n'),
    ],
)
def test_only_the_mode_changes(tmp_path: Path, before: str, after: str | None) -> None:
    path = write(tmp_path, before)
    save_choice(Mode.AGENT, path=path)
    assert read(path) == (after or before.replace('"key"', '"agent"'))


def test_llm_is_added_at_the_end(tmp_path: Path) -> None:
    path = write(tmp_path, 'mode = "basic"\nhf_daily = false # no')
    save_choice(Mode.KEY, GROQ, path)
    assert read(path) == (
        'mode = "key"\nhf_daily = false # no\n\n[llm]\nprovider = "groq"\n'
        'models = {default = "openai/gpt-oss-20b"}\n'
    )


def test_an_existing_llm_table_is_left_alone(tmp_path: Path) -> None:
    before = '[llm]\nprovider = "anthropic" # mine\n'
    path = write(tmp_path, before)
    save_choice(Mode.KEY, GROQ, path)
    assert read(path) == 'mode = "key"\n' + before


@pytest.mark.parametrize(
    ("text", "mode", "llm"),
    [
        ('mode = "agent"\n', Mode.AGENT, None),
        ('mode = "key"\n[llm]\nprovider = "anthropic"\n', Mode.KEY, GROQ),
    ],
)
def test_nothing_to_change_is_not_written(
    tmp_path: Path,
    text: str,
    mode: Mode,
    llm: LLMChoice | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = write(tmp_path, text)

    def fail(*args: object) -> None:
        raise AssertionError("written")

    monkeypatch.setattr("delta_radar.config.write_private", fail)
    save_choice(mode, llm, path)


def test_a_broken_file_gives_the_load_error(tmp_path: Path) -> None:
    path = write(tmp_path, "mode = \n")
    with pytest.raises(ConfigError, match="is not valid TOML"):
        save_choice(Mode.BASIC, path=path)
    assert read(path) == "mode = \n"


@pytest.mark.parametrize("mode_line", ['mode = "basic"\n', ""])
def test_mode_inside_a_multi_line_string_is_refused(tmp_path: Path, mode_line: str) -> None:
    text = 'llm.provider = "anthropic"\nllm.models.default = """\nmode = "basic"\n"""\n' + mode_line
    path = write(tmp_path, text)
    # The first match is in the string, not the real setting: the check catches it.
    with pytest.raises(ConfigError) as info:
        save_choice(Mode.AGENT, path=path)
    assert str(info.value) == (
        f'{path} could not be changed safely. Set mode = "agent" in it by hand.'
    )
    assert info.value.__context__ is None
    assert read(path) == text


def test_a_mode_that_the_file_cannot_hold_is_refused(tmp_path: Path) -> None:
    path = write(tmp_path, "# mine\n")
    with pytest.raises(ConfigError, match="could not be changed safely"):
        save_choice(Mode.KEY, path=path)
    assert read(path) == "# mine\n"


def test_a_linked_config_stays_a_link(tmp_path: Path) -> None:
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    target = write(dotfiles, '# mine\nmode = "basic"\n')
    link = tmp_path / "config.toml"
    link.symlink_to(target)
    save_choice(Mode.AGENT, path=link)
    assert link.is_symlink()
    assert read(target) == '# mine\nmode = "agent"\n'


def test_a_file_that_cannot_be_written_is_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(tmp_path, 'mode = "basic"\n')

    def fail(*args: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(ConfigError, match=r"can't be written \(Permission denied\)"):
        save_choice(Mode.AGENT, path=path)


# --- property -----------------------------------------------------------------

comments = st.sampled_from(
    ["", "# note", '# mode = "key"', "# [llm]", "#é [x] = 1", "   # indented"]
)
mode_lines = st.sampled_from(
    [
        "",
        'mode = "basic"',
        "mode='agent' # why",
        'mode="key"  # "basic"',
        'mode   =   "basic"#x',
    ]
)
settings = st.lists(
    st.sampled_from(
        [
            "hf_daily = false  # off",
            'categories = [\n  "cs.LG",  # ml\n  "cs.CL",\n]',
            "sources = ['arxiv']",
        ]
    ),
    unique_by=lambda line: line.split()[0],
)
llm_blocks = st.sampled_from(
    [
        "",
        '[llm]  # model\nprovider = "anthropic"',
        '[llm]\nprovider = "groq"\nmodels = {default = "m"}\n# tail\n[llm.prices.m]\ninput = 1\noutput = 2',
    ]
)


@st.composite
def valid_files(draw: st.DrawFn) -> str:
    mode_line, llm = draw(mode_lines), draw(llm_blocks)
    if '"key"' in mode_line.split("#")[0] and not llm:
        llm = '[llm]\nprovider = "anthropic"'
    top = draw(st.permutations([mode_line, draw(comments), *draw(settings)]))
    parts = [draw(comments), *top, draw(comments), llm, draw(comments)]
    return draw(st.sampled_from(["\n", "\r\n"])).join("\n".join(parts).split("\n"))


@given(text=valid_files(), mode=st.sampled_from(list(Mode)), give_llm=st.booleans())
def test_every_comment_and_setting_is_kept(
    tmp_path_factory: pytest.TempPathFactory, text: str, mode: Mode, give_llm: bool
) -> None:
    path = write(tmp_path_factory.mktemp("cfg"), text)
    old: dict[str, Any] = tomllib.loads(text)
    llm = GROQ if give_llm or (mode is Mode.KEY and "llm" not in old) else None
    save_choice(mode, llm, path)
    new_text = read(path)

    expected = {**old, "mode": mode.value}  # written even where it is the default
    if llm and "llm" not in old:
        expected["llm"] = {"provider": "groq", "models": {"default": "openai/gpt-oss-20b"}}
    assert tomllib.loads(new_text) == expected
    assert load_config(path).mode is mode
    rest = iter(new_text.splitlines())
    for line in text.splitlines():
        if "#" in line:
            comment = line[line.index("#") :]
            assert any(comment in other for other in rest), comment


def test_a_file_without_a_mode_line_gets_one_even_for_the_default(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("# mine\nhf_daily = false\n", encoding="utf-8")

    save_choice(Mode.BASIC, path=path)

    assert path.read_text(encoding="utf-8") == 'mode = "basic"\n# mine\nhf_daily = false\n'
