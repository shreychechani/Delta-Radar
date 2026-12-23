"""`dradar init`: the questions, what is written, and what is said about where things go."""

import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fake_net import FakeNet, install
from typer.testing import CliRunner, Result

from delta_radar import init
from delta_radar.cli import app
from delta_radar.config import Mode, config_path, load_config
from delta_radar.profile.model import load_profile, registered
from delta_radar.store import Store, default_db_path

runner = CliRunner()

LOCAL = ["llama3:8b", "qwen:7b", "mistral:latest"]
KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY")
STAYS = "Everything stays on this machine."
AGENT = (
    "Agent mode needs the delta-radar MCP server, which this version does not have yet. "
    "Until then, papers are matched on this machine."
)
SENDS = (
    "Sends technique names, your notes, seed paper titles, trusted names and paper text to "
    "{}. Never your code."
)


class Machine:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, net: FakeNet) -> None:
        self.monkeypatch = monkeypatch
        self.net = net
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.project = tmp_path / "code" / "my-rag-app"
        self.project.mkdir(parents=True)
        (self.project / "rank.py").write_text(
            "import faiss\nfrom sentence_transformers import CrossEncoder\n", encoding="utf-8"
        )
        monkeypatch.setenv("PATH", str(self.bin))
        monkeypatch.chdir(self.project)
        self.ollama(None)

    def ollama(self, models: list[str] | None) -> None:
        self.monkeypatch.setattr("delta_radar.llm.ollama_models", lambda: models)

    def claude(self) -> None:
        fake = self.bin / "claude"
        fake.write_text("#!/bin/sh\n", encoding="utf-8")
        fake.chmod(0o755)

    def keys(self, *names: str) -> None:
        for name in names:
            self.monkeypatch.setenv(name, "DRADARCANARY-key")

    def config(self, text: str) -> None:
        config_path().parent.mkdir(parents=True, exist_ok=True)
        config_path().write_text(text, encoding="utf-8")

    def profile(self, text: str) -> None:
        (self.project / ".delta").mkdir(exist_ok=True)
        (self.project / ".delta" / "profile.yaml").write_text(text, encoding="utf-8")

    def untouched(self) -> bool:
        return not (
            (self.project / ".delta").exists()
            or config_path().exists()
            or default_db_path().exists()
        )


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    """A terminal, no AI app, no Ollama, no key, and a fake arXiv."""
    monkeypatch.setattr(init, "_interactive", lambda: True)
    return Machine(tmp_path, monkeypatch, install(monkeypatch))


def run(*arguments: str, answers: list[str] | None = None) -> Result:
    text = "".join(f"{answer}\n" for answer in answers or [])
    return runner.invoke(app, ["init", *arguments], input=text)


def ok(result: Result) -> str:
    assert result.exit_code == 0, result.output
    return result.output


def refused(result: Result, message: str) -> None:
    assert result.exit_code == 1, result.output
    assert message in result.stderr
    assert "Traceback" not in result.output
    assert isinstance(result.exception, SystemExit)


def provider() -> str:
    settings = load_config().llm
    assert settings is not None
    return settings.provider


# --- the whole walk ---


def test_every_question_and_the_result(machine: Machine) -> None:
    machine.claude()
    machine.ollama(LOCAL)
    machine.keys("GROQ_API_KEY")
    (machine.project / "refs.bib").write_text(
        "@article{a, title={LoRA}, eprint={2106.09685}}\n", encoding="utf-8"
    )

    out = ok(run(answers=["speeding up reranking", "2106.09685", "y", ""]))

    assert out.startswith("dradar · init · my-rag-app\n\n")
    assert "What are you working on? One sentence helps most. (Enter to skip)\n> " in out
    assert (
        "Papers you already value: arXiv IDs or links, with spaces between. (Enter to skip)\n> "
    ) in out
    assert "Use the papers in refs.bib too? [Y/n]: " in out
    assert (
        "\nHow do you want to run it?\n"
        "  1  key    your own model. Found: GROQ_API_KEY, Ollama (3 models)\n"
        "  2  agent  inside your AI app, no key. Found: Claude Code\n"
        "  3  basic  no model, matched on this machine\n"
        "Choose 1, 2 or 3 [2]: "
    ) in out
    assert "Read 1 file. Found " in out
    assert "Reranking" in out
    assert (
        "Saved .delta/profile.yaml. It is yours to edit. See everything with: dradar profile\n"
        in out
    )
    assert f"\n{AGENT}\n\nNext: dradar fetch\n" in out
    assert "DRADARCANARY" not in out

    profile = load_profile(machine.project)
    assert profile.name == "my-rag-app"
    assert profile.notes == "speeding up reranking"
    assert profile.seeds == ("2106.09685",)
    assert profile.bibtex == "refs.bib"
    assert load_config().mode is Mode.AGENT
    assert load_config().llm is None
    assert [entry.ref for entry in registered()] == ["p1"]
    assert (machine.project / ".delta" / "scan.json").is_file()
    with Store() as store:
        assert "2106.09685" in store.papers_by_id(["2106.09685"])


def test_at_most_eight_names_then_an_ellipsis(machine: Machine) -> None:
    (machine.project / "requirements.txt").write_text(
        "faiss-cpu\npeft\nvllm\nbitsandbytes\ntrl\nsentence-transformers\nrank-bm25\n"
        "langchain\nragas\ndiffusers\ntorch-geometric\nstable-baselines3\nopen_clip_torch\n",
        encoding="utf-8",
    )
    out = ok(run("--yes"))
    line = next(line for line in out.splitlines() if line.startswith("Read "))
    listed = line.split(" techniques: ")[1].split(", ")
    assert len(listed) == 9
    assert listed[-1] == "…"


def test_nothing_found(machine: Machine) -> None:
    (machine.project / "rank.py").unlink()
    out = ok(run("--yes"))
    assert (
        "Read 0 files. Found no techniques it knows. Add a sentence to notes, or a few seed "
        "papers, in .delta/profile.yaml."
    ) in out


# --- pressing Enter, and --yes ---


@pytest.mark.parametrize(
    ("app_found", "models", "mode"),
    [
        (False, None, Mode.BASIC),
        (True, None, Mode.AGENT),
        (False, LOCAL, Mode.KEY),
        (True, LOCAL, Mode.AGENT),
    ],
)
@pytest.mark.parametrize("flags", [(), ("--yes",)])
def test_enter_and_yes_never_pick_a_paid_key(
    machine: Machine,
    app_found: bool,
    models: list[str] | None,
    mode: Mode,
    flags: tuple[str, ...],
) -> None:
    if app_found:
        machine.claude()
    machine.ollama(models)
    machine.keys(*KEYS)

    ok(run(*flags, answers=[] if flags else [""] * 8))

    assert load_config().mode is mode
    if mode is Mode.KEY:
        assert provider() == "ollama"
    else:
        assert load_config().llm is None


def test_yes_asks_nothing(machine: Machine) -> None:
    out = ok(run("--yes"))
    assert "?" not in out
    assert "Nothing is sent to a model." in out


def test_a_paid_provider_in_config_is_not_the_default_without_a_mode_line(
    machine: Machine,
) -> None:
    machine.config('[llm]\nprovider = "groq"\nmodels = {default = "m"}\n')
    machine.ollama(LOCAL)
    ok(run("--yes"))
    assert load_config().mode is Mode.BASIC


def test_the_mode_in_config_is_the_default(machine: Machine) -> None:
    machine.config('mode = "basic"\n')
    machine.claude()
    out = ok(run(answers=["", "", ""]))
    assert "Choose 1, 2 or 3 [3]: " in out
    assert load_config().mode is Mode.BASIC


def test_without_a_terminal(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(init, "_interactive", lambda: False)
    refused(run(), "Run dradar init in a terminal, or add --yes to use the defaults.")
    assert machine.untouched()
    ok(run("--yes"))


def test_interactive_needs_both_ends_to_be_terminals(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stream:
        def __init__(self, terminal: bool) -> None:
            self.terminal = terminal

        def isatty(self) -> bool:
            return self.terminal

    for stdin, stdout in [(True, True), (True, False), (False, True), (False, False)]:
        monkeypatch.setattr("sys.stdin", Stream(stdin))
        monkeypatch.setattr("sys.stdout", Stream(stdout))
        assert init._interactive() is (stdin and stdout)


# --- key mode ---


def test_the_provider_question(machine: Machine) -> None:
    machine.keys("GROQ_API_KEY")
    out = ok(run(answers=["", "", "1", "4", ""]))

    assert (
        "Which provider?\n"
        "  1  Anthropic  ANTHROPIC_API_KEY not set\n"
        "  2  OpenAI     OPENAI_API_KEY not set\n"
        "  3  Gemini     GEMINI_API_KEY not set\n"
        "  4  Groq       GROQ_API_KEY set\n"
        "  5  Ollama     not running\n"
        "For another OpenAI-compatible server, edit config.toml.\n"
        "Choose 1 to 5 [4]: "
    ) in out
    assert "Model [openai/gpt-oss-20b]: " in out
    assert SENDS.format("Groq") in out
    assert "Set GROQ_API_KEY" not in out
    settings = load_config().llm
    assert settings is not None
    assert (settings.provider, settings.models) == ("groq", {"default": "openai/gpt-oss-20b"})


def test_no_default_provider_asks_again(machine: Machine) -> None:
    out = ok(run("--mode", "key", answers=["", "", "", "9", "anthropic"]))
    assert "Choose 1 to 5: " in out
    assert out.count("Type a number from 1 to 5.") == 2
    assert "Model [" not in out
    assert "Model: " not in out
    assert SENDS.format("Anthropic") in out
    assert (
        "Set ANTHROPIC_API_KEY in your shell before the first run. delta-radar reads it when it "
        "runs and never stores it."
    ) in out
    assert provider() == "anthropic"


def test_openai_is_written_as_openai_compatible(machine: Machine) -> None:
    out = ok(run("--yes", "--mode", "key", "--provider", "openai"))
    settings = load_config().llm
    assert settings is not None
    assert settings.provider == "openai_compatible"
    assert settings.base_url == "https://api.openai.com/v1"
    assert settings.models == {"default": "gpt-6-luna"}
    assert SENDS.format("OpenAI") in out
    assert "Set OPENAI_API_KEY in your shell" in out


def test_gemini_says_what_the_free_tier_does(machine: Machine) -> None:
    out = ok(run("--yes", "--mode", "key", "--provider", "gemini"))
    assert SENDS.format("Gemini") in out
    assert (
        "On the free tier Google may use this to improve its products, and people may read it. "
        "Keep confidential details out of your notes."
    ) in out


def test_ollama_on_this_machine(machine: Machine) -> None:
    machine.ollama(LOCAL)
    out = ok(run(answers=["", "", "", "", ""]))
    assert "  5  Ollama     running, 3 models\n" in out
    assert "Choose 1 to 5 [5]: " in out
    assert "Model [llama3:8b]: " in out
    assert STAYS in out
    assert "Sends " not in out
    assert "in your shell" not in out


def test_a_typed_local_model_without_its_tag_stays(machine: Machine) -> None:
    machine.ollama(LOCAL)
    out = ok(run("--yes", "--mode", "key", "--provider", "ollama", "--model", "mistral"))
    assert STAYS in out


@pytest.mark.parametrize("model", ["gpt-oss:120b-cloud", "kimi:cloud"])
def test_a_typed_cloud_model_does_not_stay(machine: Machine, model: str) -> None:
    machine.ollama(LOCAL)
    out = ok(run(answers=["", "", "", "", model]))
    assert STAYS not in out
    assert SENDS.format("ollama.com") in out


@pytest.mark.parametrize("models", [None, LOCAL])
def test_an_unlisted_model_is_not_promised_to_stay(
    machine: Machine, models: list[str] | None
) -> None:
    machine.ollama(models)
    out = ok(run("--yes", "--mode", "key", "--provider", "ollama", "--model", "renamed"))
    assert STAYS not in out
    assert SENDS.format("Ollama on this machine") in out
    assert "A cloud model there passes them on to ollama.com." in out


@pytest.mark.parametrize(
    ("llm", "expected"),
    [
        ('provider = "ollama"\nmodels = {default = "x:cloud"}', "ollama.com"),
        (
            'provider = "ollama"\nmodels = {default = "llama3:8b", card = "big:cloud"}',
            "ollama.com",
        ),
        (
            'provider = "ollama"\nbase_url = "http://gpu.lan:11434/v1"\n'
            'models = {default = "llama3:8b"}',
            "the Ollama server at gpu.lan",
        ),
        (
            'provider = "anthropic"\nbase_url = "https://proxy.example.com"',
            "the server at proxy.example.com",
        ),
    ],
)
def test_config_settings_say_where_they_really_send(
    machine: Machine, llm: str, expected: str
) -> None:
    machine.config(f'mode = "key"\n[llm]\n{llm}\n')
    machine.ollama(LOCAL)
    out = ok(run("--yes"))
    assert STAYS not in out
    assert SENDS.format(expected) in out


def test_existing_model_settings_are_used(machine: Machine) -> None:
    text = '# mine\nmode = "key"\n[llm]\nprovider = "groq"\nmodels = {default = "m"}\n'
    machine.config(text)
    out = ok(run(answers=["", "", ""]))
    assert "Using the model settings in config.toml (groq)." in out
    assert "Which provider?" not in out
    assert SENDS.format("Groq") in out
    assert config_path().read_text(encoding="utf-8") == text


@pytest.mark.parametrize("option", [("--provider", "groq"), ("--model", "x")])
def test_options_against_existing_model_settings(machine: Machine, option: tuple[str, str]) -> None:
    machine.config('mode = "key"\n[llm]\nprovider = "groq"\nmodels = {default = "m"}\n')
    refused(run("--yes", *option), "config.toml already has model settings. Change them there.")
    assert not (machine.project / ".delta").exists()


@pytest.mark.parametrize(
    "arguments",
    [
        ("--yes", "--mode", "basic", "--provider", "groq"),
        ("--yes", "--mode", "agent", "--model", "x"),
        ("--yes", "--provider", "groq"),
    ],
)
def test_provider_and_model_need_key_mode(machine: Machine, arguments: tuple[str, ...]) -> None:
    refused(run(*arguments), "--provider and --model only work with --mode key.")
    assert machine.untouched()


@pytest.mark.parametrize("models", [None, []])
def test_yes_in_key_mode_needs_a_provider(machine: Machine, models: list[str] | None) -> None:
    machine.ollama(models)
    machine.keys(*KEYS)
    refused(run("--yes", "--mode", "key"), "Add --provider to choose who runs the model.")
    assert machine.untouched()


def test_yes_with_ollama_and_no_model_to_offer(machine: Machine) -> None:
    refused(
        run("--yes", "--mode", "key", "--provider", "ollama"),
        "Add --model to choose the Ollama model.",
    )
    assert machine.untouched()


def test_a_model_is_asked_for_when_there_is_no_default(machine: Machine) -> None:
    out = ok(run("--mode", "key", answers=["", "", "5", "", "a b", "llama3:8b"]))
    assert "Model: " in out
    assert "That is not a model name. Try again." in out
    settings = load_config().llm
    assert settings is not None
    assert settings.models == {"default": "llama3:8b"}


@pytest.mark.parametrize("model", ["", "  ", "a b", "a\x1b[31m", "x" * 201])
def test_a_bad_model_option(machine: Machine, model: str) -> None:
    refused(
        run("--yes", "--mode", "key", "--provider", "groq", "--model", model),
        "--model is not a model name.",
    )
    assert machine.untouched()


# --- seeds, .bib, name and notes ---


def test_a_bad_seed_is_asked_again(machine: Machine) -> None:
    out = ok(run(answers=["", "2106.09685 nope", "2106.09685 2410.12340", ""]))
    assert "That is not an arXiv ID: nope. Try again." in out
    assert load_profile(machine.project).seeds == ("2106.09685", "2410.12340")


@pytest.mark.parametrize("flags", [("--yes",), ()])
def test_a_bad_seed_option_stops(machine: Machine, flags: tuple[str, ...]) -> None:
    refused(run(*flags, "--seed", "nope"), "That is not an arXiv ID: nope. Try again.")
    assert machine.untouched()


def test_too_many_seeds(machine: Machine) -> None:
    seeds = [part for n in range(201) for part in ("--seed", f"2106.{n:05d}")]
    refused(run("--yes", *seeds), "Use at most 200 seed papers.")
    assert machine.untouched()


def test_options_skip_their_questions(machine: Machine) -> None:
    out = ok(
        run(
            "--name",
            "Other",
            "--notes",
            "reranking",
            "--seed",
            "2106.09685",
            "--mode",
            "basic",
        )
    )
    assert "?" not in out
    assert out.startswith("dradar · init · Other\n")
    profile = load_profile(machine.project)
    assert (profile.name, profile.notes, profile.seeds) == ("Other", "reranking", ("2106.09685",))


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("--name", "  ", "--name must be 1 to 60 characters."),
        ("--name", "x" * 61, "--name must be 1 to 60 characters."),
        ("--notes", "x" * 2001, "Notes can be at most 2,000 characters."),
    ],
)
def test_a_bad_name_or_notes(machine: Machine, option: str, value: str, message: str) -> None:
    refused(run("--yes", option, value), message)
    assert machine.untouched()


def test_typed_notes_that_are_too_long_are_asked_again(machine: Machine) -> None:
    out = ok(run(answers=["x" * 2001, "reranking", "", ""]))
    assert "Notes can be at most 2,000 characters. Try again." in out
    assert load_profile(machine.project).notes == "reranking"


def test_a_folder_name_that_cleans_to_nothing(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "\u200b"
    folder.mkdir()
    monkeypatch.chdir(folder)
    assert ok(run("--yes")).startswith("dradar · init · project\n")


def test_the_largest_bib_is_offered(machine: Machine) -> None:
    (machine.project / "small.bib").write_text("@a{a, title={A}}\n", encoding="utf-8")
    (machine.project / "docs").mkdir()
    (machine.project / "docs" / "all.bib").write_text(
        "@a{a, title={A}}\n@a{b, title={B}}\n", encoding="utf-8"
    )
    out = ok(run(answers=["", "", "n", ""]))
    assert "Use the papers in docs/all.bib too? [Y/n]: " in out
    assert load_profile(machine.project).bibtex is None


def test_yes_uses_the_bib(machine: Machine) -> None:
    (machine.project / "refs.bib").write_text("@a{a, title={A}}\n", encoding="utf-8")
    out = ok(run("--yes"))
    assert load_profile(machine.project).bibtex == "refs.bib"
    assert "Read 1 file." in out  # the .bib is not scanned as code


def test_no_bib_no_question(machine: Machine) -> None:
    assert ".bib" not in ok(run(answers=["", "", ""]))


def test_seeds_that_cannot_be_looked_up(machine: Machine) -> None:
    machine.net.ids_down = True
    result = run("--yes", "--seed", "2106.09685")
    assert result.exit_code == 0, result.output
    assert (
        "The seed papers could not be looked up. They are tried again with the next fetch."
    ) in result.stderr
    assert "Next: dradar fetch" in result.stdout


# --- where it refuses to work ---


def test_the_home_folder_is_refused(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    refused(run("--yes"), "Run this inside a project folder, not your home folder.")
    assert not (tmp_path / ".delta").exists()
    assert not config_path().exists()


def test_an_ai_apps_folder_is_refused(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / ".claude"
    folder.mkdir()
    monkeypatch.chdir(folder)
    refused(run("--yes"), "This is an AI app's folder.")
    assert not list(folder.iterdir())


@pytest.mark.parametrize("answered", range(6))
def test_stopping_at_any_question_leaves_nothing(machine: Machine, answered: int) -> None:
    (machine.project / "refs.bib").write_text("@a{a, title={A}}\n", encoding="utf-8")
    answers = ["notes", "2106.09685", "y", "1", "4", "model"]

    result = run(answers=answers[:answered])

    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output
    assert machine.untouched()
    assert not machine.net.requests


def test_a_broken_config(machine: Machine) -> None:
    machine.config("mode = [")
    refused(run("--yes"), "is not valid TOML")
    assert not (machine.project / ".delta").exists()


def test_a_damaged_registry(machine: Machine) -> None:
    config_path().parent.mkdir(parents=True)
    config_path().with_name("profiles.json").write_text("{", encoding="utf-8")
    refused(run("--yes"), "is damaged.")
    assert not config_path().exists()
    assert not (machine.project / ".delta").exists()


def test_a_broken_database(machine: Machine) -> None:
    default_db_path().parent.mkdir(parents=True)
    default_db_path().write_bytes(b"not a database, long enough to be read as one" * 100)
    refused(run("--yes"), "Can't open the database")
    assert not config_path().exists()


def test_a_linked_delta_folder(machine: Machine, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (machine.project / ".delta").symlink_to(elsewhere)
    refused(run("--yes"), "is a link")
    assert not config_path().exists()
    assert not list(elsewhere.iterdir())


def test_no_library_error_reaches_the_user(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise KeyError("DRADARCANARY")

    monkeypatch.setattr(init, "load_view", broken)
    result = run("--yes")
    refused(result, "dradar init could not finish (KeyError).")
    assert "DRADARCANARY" not in result.output


def test_interrupted_while_working(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    def stop(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(init, "rescan", stop)
    result = run("--yes")
    assert result.exit_code == 130
    assert "Stopped. Run dradar init to carry on." in result.stderr


# --- a project that has a profile ---


def test_twice_changes_neither_file(machine: Machine) -> None:
    machine.ollama(LOCAL)
    ok(run(answers=["reranking", "2106.09685", "", "", ""]))
    profile = machine.project / ".delta" / "profile.yaml"
    before = profile.read_bytes(), config_path().read_bytes()
    asked = len(machine.net.requests)

    out = ok(run(answers=[""]))

    assert "Keeping your profile. Edit .delta/profile.yaml to change it." in out
    assert "What are you working on?" not in out
    assert "Saved .delta/profile.yaml" not in out
    assert "See everything with: dradar profile" in out
    assert (profile.read_bytes(), config_path().read_bytes()) == before
    assert len(machine.net.requests) == asked
    assert [entry.ref for entry in registered()] == ["p1"]


@pytest.mark.parametrize("option", [("--name", "x"), ("--notes", "x"), ("--seed", "2106.09685")])
def test_options_for_a_profile_that_exists(machine: Machine, option: tuple[str, str]) -> None:
    ok(run("--yes"))
    refused(
        run("--yes", *option),
        "This project already has a profile. Edit .delta/profile.yaml instead.",
    )


CLONED = """name: "theirs"
notes: "about reranking\\nsecond line"
notes_files: ["NOTES.md"]
seeds: ["2106.09685", "2410.12340"]
bibtex: "refs.bib"
trusted_authors: ["Ada Lovelace"]
trusted_venues: ["NeurIPS"]
techniques: {reranking: 0.9, "my own term": 0.7, tokenization: 0}
"""


def test_a_profile_that_came_with_the_folder_is_shown(machine: Machine) -> None:
    machine.profile(CLONED)
    result = run(answers=[""])
    refused(result, "Delete .delta/profile.yaml to start your own.")
    out = result.output
    assert out.startswith("dradar · init · theirs\n")
    assert (
        "  Notes        about reranking\n"
        "               second line\n"
        "  Notes files  NOTES.md\n"
        "  BibTeX       refs.bib\n"
        "  Seed papers  2\n"
        "  Trusted      Ada Lovelace, NeurIPS\n"
        "  Techniques   Reranking 0.9, my own term 0.7, Tokenization 0\n"
    ) in out
    assert "This profile came with the folder. Use it? [y/N]: " in out
    assert not config_path().exists()
    assert not default_db_path().exists()
    assert not registered()
    assert not machine.net.requests


def test_yes_does_not_accept_a_profile_that_came_with_the_folder(machine: Machine) -> None:
    machine.profile('name: "theirs"\n')
    result = run("--yes")
    refused(result, "Delete .delta/profile.yaml to start your own.")
    assert "  Notes        none\n" in result.output
    assert not registered()


def test_accepting_a_profile_that_came_with_the_folder(machine: Machine) -> None:
    machine.profile('name: "theirs"\nnotes: "reranking"\n')
    before = (machine.project / ".delta" / "profile.yaml").read_bytes()
    out = ok(run(answers=["y", ""]))
    assert "Keeping your profile." in out
    assert (machine.project / ".delta" / "profile.yaml").read_bytes() == before
    assert [entry.ref for entry in registered()] == ["p1"]


def test_a_broken_profile(machine: Machine) -> None:
    machine.profile("name: [")
    refused(run("--yes"), ".delta/profile.yaml:")
    assert not config_path().exists()


def test_a_ref_already_in_the_database_is_not_used_again(machine: Machine) -> None:
    with Store():
        pass
    with sqlite3.connect(default_db_path()) as db:
        db.execute(
            "INSERT INTO runs (run_id, kind, run_mode, profile, step, created_at)"
            " VALUES ('r', 'radar', 'basic', 'p3', 'done', '2026-01-01T00:00:00+00:00')"
        )
    db.close()
    ok(run("--yes"))
    assert [(e.ref, os.fspath(e.folder)) for e in registered()] == [
        ("p4", os.path.realpath(machine.project))
    ]


def test_a_key_pasted_as_the_variable_name_is_not_printed(machine: Machine) -> None:
    pasted = "DRADARCANARY0123456789ABCDEFGHIJ"
    machine.config(
        f'mode = "key"\n[llm]\nprovider = "groq"\napi_key_env = "{pasted}"\n'
        'models = {default = "m"}\n'
    )
    out = ok(run("--yes"))
    assert pasted not in out
    assert "Set the variable named by api_key_env in your shell" in out


def test_ollama_needs_no_variable(machine: Machine) -> None:
    machine.config(
        'mode = "key"\n[llm]\nprovider = "ollama"\napi_key_env = "MY_API_KEY"\n'
        'models = {default = "llama3:8b"}\n'
    )
    assert "in your shell" not in ok(run("--yes"))


def test_the_folder_is_registered_before_its_profile_is_written(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = init.create_profile

    def stop(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(init, "create_profile", stop)
    assert run("--yes").exit_code == 130
    monkeypatch.setattr(init, "create_profile", real)

    out = ok(run("--yes"))

    assert "Keeping your profile." in out
    assert "came with the folder" not in out


def test_the_mode_is_written_even_when_it_is_the_default(machine: Machine) -> None:
    machine.config('[llm]\nprovider = "groq"\nmodels = {default = "m"}\n')
    ok(run("--yes"))
    assert config_path().read_text(encoding="utf-8").startswith('mode = "basic"\n')


def test_a_bad_model_option_with_a_profile(machine: Machine) -> None:
    ok(run("--yes"))
    refused(
        run("--yes", "--mode", "key", "--provider", "groq", "--model", "a b"),
        "--model is not a model name.",
    )
    assert load_config().llm is None
