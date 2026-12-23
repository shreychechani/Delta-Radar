"""`dradar init`: the questions, then the work.

Every question comes first and nothing is written before the last answer, so stopping
part way leaves no trace. A paid model is never the answer to pressing Enter at every
question, or to --yes.
"""

import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple, get_args
from urllib.parse import urlsplit

import typer
from pydantic import ValidationError

from delta_radar import llm
from delta_radar.agent.modes import KEY_VARS, SUGGESTED_MODELS, Found, detect, suggested_mode
from delta_radar.config import (
    Config,
    LLMChoice,
    LLMConfig,
    Mode,
    Provider,
    TaskName,
    config_path,
    is_loopback,
    load_config,
    save_choice,
)
from delta_radar.ingest import look_up_seeds
from delta_radar.profile.build import ProfileView, load_view, rescan
from delta_radar.profile.model import (
    Profile,
    create_profile,
    load_profile,
    profile_path,
    register,
    registered,
)
from delta_radar.profile.repo_scan import _same, project_files
from delta_radar.profile.seeds import read_seeds
from delta_radar.sources.arxiv import seed_id
from delta_radar.sources.base import clean_text
from delta_radar.store import Store
from delta_radar.taxonomy.loader import load_taxonomy

NEXT = "Next: dradar fetch"
AGENT_NOT_READY = (
    "Agent mode needs the delta-radar MCP server, which this version does not have yet. "
    "Until then, papers are matched on this machine."
)
_NOT_A_TERMINAL = "Run dradar init in a terminal, or add --yes to use the defaults."
_HAS_PROFILE = "This project already has a profile. Edit .delta/profile.yaml instead."
_DELETE_IT = "Delete .delta/profile.yaml to start your own."
_HAS_MODEL = "config.toml already has model settings. Change them there."
_NEEDS_KEY_MODE = "--provider and --model only work with --mode key."
_NEEDS_PROVIDER = "Add --provider to choose who runs the model."
_LONG_NOTES = "Notes can be at most 2,000 characters."
_TOO_MANY_SEEDS = "Use at most 200 seed papers."
_FREE_TIER = (
    "On the free tier Google may use this to improve its products, and people may read it. "
    "Keep confidential details out of your notes."
)
_SENT = "technique names, your notes, seed paper titles, trusted names and paper text"
_OPENAI_URL = "https://api.openai.com/v1"
_NAMED = 8  # techniques named in the result
_MAX_BIB = 2_000_000  # what seeds.py reads


class ProviderChoice(StrEnum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    GEMINI = "gemini"
    GROQ = "groq"
    OLLAMA = "ollama"


_PROVIDER_NAMES = {
    ProviderChoice.ANTHROPIC: "Anthropic",
    ProviderChoice.OPENAI: "OpenAI",
    ProviderChoice.GEMINI: "Gemini",
    ProviderChoice.GROQ: "Groq",
    ProviderChoice.OLLAMA: "Ollama",
}
# Who gets the data when config.toml points at the provider's own server.
_HOSTS = {
    "api.anthropic.com": "Anthropic",
    "api.openai.com": "OpenAI",
    "generativelanguage.googleapis.com": "Gemini",
    "api.groq.com": "Groq",
}


class InitError(Exception):
    """init can't go on. The message is for the terminal."""


class Options(NamedTuple):
    mode: Mode | None = None
    provider: ProviderChoice | None = None
    model: str | None = None
    name: str | None = None
    notes: str | None = None
    seeds: Sequence[str] = ()
    yes: bool = False


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _ask(prompt: str, *, suffix: str = ": ") -> str:
    answer = typer.prompt(prompt, default="", show_default=False, prompt_suffix=suffix)
    return str(answer).strip()


def _count(number: int, one: str) -> str:
    return f"{number:,} {one if number == 1 else one + 's'}"


# --- name, notes, seeds, .bib ---


def _valid_profile(**fields: object) -> bool:
    try:
        Profile.model_validate({"name": "x", **fields})
    except ValidationError:
        return False
    return True


def _check_options(options: Options) -> None:
    """A bad option stops init before the first question."""
    if options.name is not None and not 1 <= len(clean_text(options.name)) <= 60:
        raise InitError("--name must be 1 to 60 characters.")
    if options.notes is not None and not _valid_profile(notes=options.notes):
        raise InitError(_LONG_NOTES)
    _read_ids(options.seeds)


def _name(root: Path, given: str | None) -> str:
    if given is not None:
        return clean_text(given)
    return clean_text(root.name)[:60].strip() or "project"


def _notes(options: Options) -> str:
    if options.notes is not None:
        return options.notes
    if options.yes:
        return ""
    while True:
        typer.echo("What are you working on? One sentence helps most. (Enter to skip)")
        notes = _ask(">", suffix=" ")
        if _valid_profile(notes=notes):
            return notes
        typer.echo(f"{_LONG_NOTES} Try again.")


def _read_ids(texts: Sequence[str]) -> tuple[str, ...]:
    ids: dict[str, None] = {}
    for text in texts:
        found = seed_id(text) if len(text) <= 200 else None
        if found is None:
            raise InitError(f"That is not an arXiv ID: {clean_text(text)[:200]}. Try again.")
        ids[found] = None
    if len(ids) > 200:
        raise InitError(_TOO_MANY_SEEDS)
    return tuple(ids)


def _seeds(options: Options) -> tuple[str, ...]:
    if options.seeds or options.yes:
        return _read_ids(options.seeds)
    while True:
        typer.echo(
            "Papers you already value: arXiv IDs or links, with spaces between. (Enter to skip)"
        )
        try:
            return _read_ids(_ask(">", suffix=" ").split())
        except InitError as error:
            typer.echo(str(error))


def _largest_bib(root: Path, files: Sequence[Path]) -> str | None:
    """The project's largest .bib file that a profile can name."""
    base = Path(os.path.realpath(root))
    offered: list[tuple[int, str]] = []
    for path in files:
        if path.suffix.lower() != ".bib":
            continue
        name = path.relative_to(base).as_posix()
        try:
            size = path.stat().st_size
        except OSError:
            continue
        # A name that cleaning would change could not be found again.
        if size <= _MAX_BIB and clean_text(name) == name:
            offered.append((size, name))
    return min(offered, key=lambda item: (-item[0], item[1]))[1] if offered else None


def _bib(root: Path, files: Sequence[Path], yes: bool) -> str | None:
    name = _largest_bib(root, files)
    if name is None or yes or typer.confirm(f"Use the papers in {name} too?", default=True):
        return name
    return None


def _show_cloned(profile: Profile) -> None:
    """A profile that came with the folder: what it would put to use."""
    listed = load_taxonomy().techniques
    techniques = (
        f"{listed[term].name if term in listed else term} {weight:g}"
        for term, weight in profile.techniques.items()
    )
    typer.echo("This project has a profile that delta-radar has not seen on this machine.")
    rows = {
        "Notes": profile.notes,
        "Notes files": ", ".join(profile.notes_files),
        "BibTeX": profile.bibtex or "",
        "Seed papers": str(len(profile.seeds)) if profile.seeds else "",
        "Trusted": ", ".join((*profile.trusted_authors, *profile.trusted_venues)),
        "Techniques": ", ".join(techniques),
    }
    for label, value in rows.items():
        shown = (value or "none").replace("\n", "\n" + " " * 15)
        typer.echo(f"  {label:<13}{shown}")


# --- how to run it ---


def _mode(options: Options, config: Config, found: Found) -> Mode:
    if options.mode is not None:
        return options.mode
    if "mode" in config.model_fields_set:
        default = config.mode
    else:
        default = suggested_mode(found)
        # Ollama suggests key mode, but [llm] may name a model that costs money.
        if default is Mode.KEY and config.llm is not None and not _runs_here(config.llm):
            default = Mode.BASIC
    if options.yes:
        return default

    keys = list(found.keys)
    if found.ollama:
        keys.append(f"Ollama ({_count(len(found.ollama), 'model')})")
    modes = list(Mode)
    rows = [
        ("your own model", keys),
        ("inside your AI app, no key", list(found.apps)),
        ("no model, matched on this machine", []),
    ]
    typer.echo("\nHow do you want to run it?")
    for number, (mode, (text, have)) in enumerate(zip(modes, rows, strict=True), 1):
        note = f". Found: {', '.join(have)}" if have else ""
        typer.echo(f"  {number}  {mode.value:<7}{text}{note}")
    chosen = _choose(f"Choose 1, 2 or 3 [{modes.index(default) + 1}]", [m.value for m in modes])
    return default if chosen is None else modes[chosen]


def _choose(prompt: str, names: Sequence[str]) -> int | None:
    """The position picked by number or name, or None for Enter."""
    while True:
        answer = _ask(prompt).lower()
        if not answer:
            return None
        for position, name in enumerate(names):
            if answer in (str(position + 1), name.lower()):
                return position
        typer.echo(f"Type a number from 1 to {len(names)}.")


def _ask_provider(found: Found) -> ProviderChoice:
    providers = list(ProviderChoice)
    typer.echo("Which provider?")
    for number, provider in enumerate(providers, 1):
        if provider is ProviderChoice.OLLAMA:
            status = (
                "not running"
                if found.ollama is None
                else f"running, {_count(len(found.ollama), 'model')}"
            )
        else:
            variable = KEY_VARS[provider]
            status = f"{variable} {'set' if variable in found.keys else 'not set'}"
        typer.echo(f"  {number}  {_PROVIDER_NAMES[provider]:<11}{status}")
    typer.echo("For another OpenAI-compatible server, edit config.toml.")

    if found.ollama:  # first, so that Enter never picks a paid key
        default: ProviderChoice | None = ProviderChoice.OLLAMA
    else:
        default = next((p for p in providers if KEY_VARS.get(p) in found.keys), None)
    prompt = f"Choose 1 to {len(providers)}"
    if default is not None:
        prompt += f" [{providers.index(default) + 1}]"
    while True:
        chosen = _choose(prompt, [p.value for p in providers])
        if chosen is not None:
            return providers[chosen]
        if default is not None:
            return default
        typer.echo(f"Type a number from 1 to {len(providers)}.")


def _is_model_name(text: str) -> bool:
    return 0 < len(text) <= 200 and text.isprintable() and not any(c.isspace() for c in text)


def _model(options: Options, provider: ProviderChoice, found: Found) -> str | None:
    """None means the provider's own defaults (Anthropic only)."""
    if options.model is not None:
        return options.model
    if provider is ProviderChoice.ANTHROPIC:
        return None
    if provider is ProviderChoice.OLLAMA:
        suggested = found.ollama[0] if found.ollama else None
    else:
        suggested = SUGGESTED_MODELS[provider]
    if options.yes:
        if suggested is None:
            raise InitError("Add --model to choose the Ollama model.")
        return suggested
    prompt = "Model" if suggested is None else f"Model [{suggested}]"
    while True:
        answer = _ask(prompt) or suggested or ""
        if _is_model_name(answer):
            return answer
        typer.echo("That is not a model name. Try again.")


def _choice(options: Options, found: Found) -> LLMChoice:
    """The [llm] section to write, checked before anything is written."""
    provider = options.provider
    if provider is None:
        if not options.yes:
            provider = _ask_provider(found)
        elif found.ollama:
            provider = ProviderChoice.OLLAMA
        else:
            raise InitError(_NEEDS_PROVIDER)
    model = _model(options, provider, found)
    kind: Provider
    base_url = None
    if provider is ProviderChoice.OPENAI:
        kind, base_url = "openai_compatible", _OPENAI_URL
    else:
        kind = provider.value
    choice = LLMChoice(kind, model, base_url)
    _settings(choice)
    return choice


def _settings(choice: LLMChoice) -> LLMConfig:
    models = {} if choice.model is None else {"default": choice.model}
    try:
        return LLMConfig.model_validate(
            {"provider": choice.provider, "base_url": choice.base_url, "models": models}
        )
    except ValidationError:
        pass
    raise InitError("Those model settings can't be used.")


# --- where the data goes ---


def _tagged(model: str) -> str:
    """Ollama reads a name without a tag as :latest."""
    return model if ":" in model.rpartition("/")[2] else f"{model}:latest"


def _models(settings: LLMConfig) -> set[str]:
    return {settings.model_for(task) for task in get_args(TaskName)}


def _runs_here(settings: LLMConfig) -> bool:
    """Whether these settings name Ollama on this machine, with no cloud model."""
    return (
        settings.provider == "ollama"
        and is_loopback(urlsplit(settings.url).hostname or "")
        and not any(llm.is_cloud_name(model) for model in _models(settings))
    )


def _stays_here(settings: LLMConfig) -> bool:
    """Only for models this machine's Ollama lists as its own.

    A cloud model can be renamed, so a name alone proves nothing.
    """
    if not _runs_here(settings) or urlsplit(settings.url).port != 11434:
        return False
    listed = {_tagged(model) for model in llm.ollama_models() or ()}  # no cloud models
    return all(_tagged(model) in listed for model in _models(settings))


def _sends(settings: LLMConfig) -> str:
    host = urlsplit(settings.url).hostname or ""
    note = ""
    if settings.provider == "ollama":
        if any(llm.is_cloud_name(model) for model in _models(settings)):
            to = "ollama.com"
        elif _stays_here(settings):
            return "Everything stays on this machine."
        elif is_loopback(host):
            to = "Ollama on this machine"
            note = " A cloud model there passes them on to ollama.com."
        else:
            to = f"the Ollama server at {host}"
    else:
        to = _HOSTS.get(host, f"the server at {host}")
    return f"Sends {_SENT} to {to}. Never your code.{note}"


def _say_where(mode: Mode, settings: LLMConfig | None) -> None:
    if mode is Mode.AGENT:
        typer.echo(AGENT_NOT_READY)
        return
    if mode is Mode.BASIC or settings is None:
        typer.echo("Nothing is sent to a model.")
        return
    typer.echo(_sends(settings))
    if urlsplit(settings.url).hostname == "generativelanguage.googleapis.com":
        typer.echo(_FREE_TIER)
    variable = settings.key_env
    # Ollama takes no key, whatever api_key_env says.
    if settings.provider != "ollama" and variable and not os.environ.get(variable, "").strip():
        typer.echo(
            f"Set {llm.shown_env(variable)} in your shell before the first run. "
            "delta-radar reads it when it runs and never stores it."
        )


def _say_found(view: ProfileView) -> None:
    read = f"Read {_count(view.scanned_files or 0, 'file')}."
    names = [t.name for t in view.techniques]
    if not names:
        typer.echo(
            f"{read} Found no techniques it knows. Add a sentence to notes, or a few seed "
            "papers, in .delta/profile.yaml."
        )
        return
    shown = names[:_NAMED] + (["…"] if len(names) > _NAMED else [])
    typer.echo(f"{read} Found {_count(len(names), 'technique')}: {', '.join(shown)}")


# --- the order of work ---


def run(options: Options) -> None:
    if not options.yes and not _interactive():
        raise InitError(_NOT_A_TERMINAL)
    # Everything that can refuse comes before the first question.
    root = Path.cwd()
    files, _ = project_files(root)  # refuses the home folder and AI apps' folders
    config = load_config()
    if config.llm is not None and (options.provider is not None or options.model is not None):
        raise InitError(_HAS_MODEL)
    if options.mode not in (None, Mode.KEY) and (options.provider or options.model is not None):
        raise InitError(_NEEDS_KEY_MODE)
    if options.model is not None and not _is_model_name(options.model):
        raise InitError("--model is not a model name.")
    folder = Path(os.path.realpath(root))
    known = any(entry.folder == folder or _same(entry.folder, folder) for entry in registered())
    path = profile_path(root)
    if path.parent.is_symlink():
        raise InitError(f"{path.parent} is a link; delta-radar does not follow it")
    existing = None
    if os.path.lexists(path):
        if options.name is not None or options.notes is not None or options.seeds:
            raise InitError(_HAS_PROFILE)
        existing = load_profile(root)
    else:
        _check_options(options)

    name = existing.name if existing else _name(root, options.name)
    typer.echo(f"dradar · init · {name}\n")

    new: Profile | None = None
    if existing is None:
        notes = _notes(options)
        seeds = _seeds(options)
        new = Profile(name=name, notes=notes, seeds=seeds, bibtex=_bib(root, files, options.yes))
    else:
        if not known:
            _show_cloned(existing)
            if options.yes or not typer.confirm(
                "This profile came with the folder. Use it?", default=False
            ):
                raise InitError(_DELETE_IT)
        typer.echo("Keeping your profile. Edit .delta/profile.yaml to change it.")

    found = detect()
    mode = _mode(options, config, found)
    if mode is not Mode.KEY and (options.provider is not None or options.model is not None):
        raise InitError(_NEEDS_KEY_MODE)
    choice = None
    if mode is Mode.KEY:
        if config.llm is None:
            choice = _choice(options, found)
        else:
            typer.echo(f"Using the model settings in config.toml ({config.llm.provider}).")

    _work(root, mode, choice, config, new)


def _work(
    root: Path, mode: Mode, choice: LLMChoice | None, config: Config, new: Profile | None
) -> None:
    """Write the config and the profile, read the project, and say what was found."""
    with Store() as store:  # first, so that a broken database leaves nothing half done
        save_choice(mode, choice, config_path())
        # Before the profile is written, or stopping in between would leave one that
        # the next run takes for a stranger's.
        register(root, taken=store.profile_refs())
        if new is not None:
            create_profile(root, new)
        now = datetime.now(UTC)
        ids = read_seeds(root, load_profile(root)).ids
        warnings = look_up_seeds(store, ids, now) if ids else ()
        taxonomy = load_taxonomy()
        rescan(root, taxonomy, now=now)
        view, _ = load_view(root, taxonomy, store)

    for warning in (*warnings, *view.warnings):
        typer.echo(warning, err=True)
    typer.echo()
    _say_found(view)
    saved = "" if new is None else "Saved .delta/profile.yaml. It is yours to edit. "
    typer.echo(f"{saved}See everything with: dradar profile\n")
    _say_where(mode, _settings(choice) if choice else config.llm)
    typer.echo(f"\n{NEXT}")
