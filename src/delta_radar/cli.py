"""The `dradar` command."""

import json
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.padding import Padding
from rich.progress import Progress, TaskID
from rich.table import Table
from rich.text import Text

from delta_radar import __version__
from delta_radar import init as setup
from delta_radar.config import ConfigError, Mode, load_config
from delta_radar.deliver.markdown import render_radar
from delta_radar.deliver.terminal import print_radar
from delta_radar.embed import EmbedError
from delta_radar.ingest import FetchReport, refresh
from delta_radar.ingest import Progress as Step
from delta_radar.llm import LLMError
from delta_radar.profile.build import ProfileView, load_view, rescan
from delta_radar.profile.model import (
    ProfileError,
    find_root,
    load_profile,
    registered,
    save_digest,
)
from delta_radar.profile.repo_scan import ScanError, _same
from delta_radar.profile.seeds import read_seeds
from delta_radar.radar import (
    Options,
    RadarError,
    RadarResult,
    Target,
    all_targets,
    current_target,
)
from delta_radar.radar import run as run_radar
from delta_radar.sources.base import SourceError
from delta_radar.store import Store, StoreError, UsageRow
from delta_radar.taxonomy.idf import count_papers
from delta_radar.taxonomy.loader import Taxonomy, load_taxonomy

# Local variables in a traceback could show a key or paper text.
app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"delta-radar {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Show the version and exit."
        ),
    ] = False,
) -> None:
    """Find the few new papers that matter to your project."""


def _calls(count: int) -> str:
    return f"{count} call" if count == 1 else f"{count} calls"


def _print_usage(rows: list[UsageRow]) -> None:
    table = Table()
    # "fold" wraps a long value on a narrow terminal instead of cutting it off.
    for header in ("Task", "Model"):
        table.add_column(header, overflow="fold")
    for header in ("Calls", "Tokens in", "Tokens out", "Cost"):
        table.add_column(header, justify="right", overflow="fold")
    unpriced: dict[str, int] = {}
    for row in rows:
        if row.unpriced_calls:
            unpriced[row.model] = unpriced.get(row.model, 0) + row.unpriced_calls
        cost = "not priced" if row.unpriced_calls == row.calls else f"${row.cost_usd:.4f}"
        # Text, not str: Rich would read "[...]" in a model name as markup.
        table.add_row(
            Text(row.task),
            Text(row.model),
            str(row.calls),
            str(row.in_tokens),
            str(row.out_tokens),
            cost,
        )
    Console().print(table)
    # An unknown price is never shown as $0.
    if all(row.unpriced_calls == row.calls for row in rows):
        typer.echo("Total not priced")
    else:
        typer.echo(f"Total ${sum(row.cost_usd for row in rows):.4f}")
    for model, count in unpriced.items():
        printable = "".join(char if char.isprintable() else "?" for char in model)
        typer.echo(
            f"{_calls(count)} used a model delta-radar has no price for. "
            f"Add one under [llm.prices.{json.dumps(printable, ensure_ascii=False)}] in config.toml."
        )


@app.command()
def cost(
    days: Annotated[int, typer.Option(min=1, help="How many days back to count.")] = 30,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON for scripts.")] = False,
) -> None:
    """Show what your model calls used and cost. Read from this machine only."""
    # Capped so that a huge --days doesn't overflow the date.
    since = datetime.now(UTC) - timedelta(days=min(days, 36_500))
    try:
        with Store() as store:
            rows = store.usage_since(since)
    except StoreError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    if as_json:
        report = {
            "days": days,
            "total_usd": sum((row.cost_usd for row in rows), 0.0),
            "unpriced_calls": sum(row.unpriced_calls for row in rows),
            "rows": [row.model_dump() for row in rows],
        }
        typer.echo(json.dumps(report))
    elif not rows:
        typer.echo(f"No model calls in the last {'1 day' if days == 1 else f'{days} days'}.")
    else:
        _print_usage(rows)


def _count(number: int, one: str, many: str | None = None) -> str:
    return f"{number:,} {one if number == 1 else many or one + 's'}"


def _is_terminal() -> bool:
    return sys.stderr.isatty()


@contextmanager
def _progress_bars() -> Iterator[Step]:
    """One bar per stage on stderr, only on a terminal, gone at the end."""
    console = Console(stderr=True, force_terminal=True)
    with Progress(console=console, transient=True, disable=not _is_terminal()) as bars:
        tasks: dict[str, TaskID] = {}

        def step(label: str, done: int, total: int) -> None:
            if label not in tasks:
                tasks[label] = bars.add_task(label, total=total)
            bars.update(tasks[label], completed=done)

        yield step


def _result_line(report: FetchReport) -> str:
    window = _count(report.days, "day")
    if not report.new and not report.updated:
        if not report.ready:
            return f"No papers found for these categories in the last {window}."
        verb = "is" if report.ready == 1 else "are"
        return f"Nothing new. {_count(report.ready, 'paper')} from the last {window} {verb} ready."
    return (
        f"{_count(report.new, 'new paper')}, {report.updated:,} updated. "
        f"{_count(report.ready, 'paper')} ready."
    )


def _fail(message: str, code: int = 1) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code)


def _model_failed(message: str, every: bool) -> typer.Exit:
    # No fallback: local picks under a key-mode setup would look like the model's choice.
    command = "dradar radar --all --basic" if every else "dradar radar --basic"
    return _fail(f"{message}\nTo match on this machine instead: {command}")


def _profile_seeds() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The seed IDs of every registered profile, and what could not be read."""
    ids: dict[str, None] = {}
    warnings: list[str] = []
    try:
        entries = registered()
    except ProfileError as error:
        return (), (str(error),)
    for ref, folder in entries:
        if not os.path.isdir(folder):
            warnings.append(f"Skipped profile {ref}: its folder is gone.")
            continue
        try:
            seeds = read_seeds(folder, load_profile(folder))
        except ProfileError as error:
            warnings.append(f"Skipped profile {ref}: {error}.")
            continue
        ids.update(dict.fromkeys(seeds.ids))
        warnings += [f"Profile {ref}: {warning}" for warning in seeds.warnings]
    return tuple(ids), tuple(warnings)


@app.command()
def fetch(
    days: Annotated[int, typer.Option(min=1, max=90, help="How many days back to fetch.")] = 7,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON for scripts.")] = False,
) -> None:
    """Bring new papers into the local database and prepare them for matching."""
    try:
        config = load_config()
        if not as_json:
            window = _count(days, "day")
            categories = _count(len(config.categories), "category", "categories")
            typer.echo(f"dradar · fetch · last {window} · {categories}")
        seeds, skipped = _profile_seeds()
        with Store() as store, _progress_bars() as step:
            report = refresh(
                store, config, days=days, now=datetime.now(UTC), progress=step, seeds=seeds
            )
    except (ConfigError, StoreError, SourceError) as error:
        raise _fail(str(error)) from None
    except EmbedError as error:
        raise _fail(f"{error}\nThe papers are saved.") from None
    except KeyboardInterrupt:
        raise _fail("Stopped. Run the same command to carry on.", 130) from None
    report = report.model_copy(update={"warnings": (*skipped, *report.warnings)})
    typer.echo(report.model_dump_json() if as_json else _result_line(report))
    for warning in report.warnings:
        typer.echo(warning, err=True)


def _say(warnings: Sequence[str]) -> None:
    for warning in warnings:
        typer.echo(warning, err=True)


def _save_digests(
    results: Sequence[RadarResult], targets: Sequence[Target]
) -> tuple[dict[str, str], list[str]]:
    """A digest in the project of each new run with picks: ref -> file, and what failed."""
    roots = {target.ref: target.root for target in targets}
    saved: dict[str, str] = {}
    warnings: list[str] = []
    for result in results:
        if result.repeated or not result.picks:
            continue
        name = f"radar-{result.made_at.astimezone():%Y-%m-%d}.md"
        try:
            save_digest(roots[result.ref], name, render_radar(result))
        except ProfileError as error:
            warnings.append(f"The digest was not saved: {error}")
        else:
            saved[result.ref] = f".delta/digests/{name}"
    return saved, warnings


_NO_TARGET = "No profile could run. Run dradar init in your project folder."


@app.command()
def radar(
    days: Annotated[
        int | None,
        typer.Option(min=1, max=90, help="Look this many days back instead of since last time."),
    ] = None,
    basic: Annotated[
        bool, typer.Option("--basic", help="Match on this machine, with no model.")
    ] = False,
    no_fetch: Annotated[
        bool, typer.Option("--no-fetch", help="Use only the papers already on this machine.")
    ] = False,
    again: Annotated[
        bool, typer.Option("--again", help="Match again instead of showing today's result.")
    ] = False,
    every: Annotated[
        bool, typer.Option("--all", help="Run every project set up on this machine.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON for scripts.")] = False,
) -> None:
    """Show the few new papers that matter to this project."""
    gone: tuple[str, ...] = ()
    try:
        config = load_config()
        if every:
            targets, gone = all_targets()
            if not targets:
                _say(gone)
                raise _fail(_NO_TARGET)
        else:
            targets = [current_target(Path.cwd())]
        seeds, skipped = _profile_seeds()
        options = Options(days=days, basic=basic, fetch=not no_fetch, again=again)
        with Store() as store, _progress_bars() as step:
            outcome = run_radar(
                store,
                config,
                targets,
                options,
                now=datetime.now(UTC),
                seeds=seeds,
                progress=step,
            )
    except (ConfigError, StoreError, ProfileError, ScanError, RadarError, SourceError) as error:
        _say(gone)
        raise _fail(str(error)) from None
    except LLMError as error:
        _say(gone)
        raise _model_failed(str(error), every) from None
    except KeyboardInterrupt:
        raise _fail("Stopped. Run the same command to carry on.", 130) from None
    saved, unsaved = _save_digests(outcome.results, targets)
    # The seeds and the run both read the profile, so both can say the same thing.
    warnings = tuple(dict.fromkeys((*gone, *skipped, *outcome.warnings, *unsaved)))
    if as_json:
        if outcome.results or outcome.stopped is None:
            report = {
                "results": [result.model_dump(mode="json") for result in outcome.results],
                "warnings": warnings,
            }
            typer.echo(json.dumps(report))
    else:
        console = Console(highlight=False)
        for number, result in enumerate(outcome.results):
            if number:
                console.print()
            print_radar(result, console)
            if result.ref in saved:
                console.print()
                console.print(Text(f"Saved in {saved[result.ref]}"))
    _say(warnings)
    if outcome.stopped is not None:
        raise _model_failed(outcome.stopped, every)
    if config.mode is Mode.AGENT:
        typer.echo(setup.AGENT_NOT_READY, err=True)


@app.command("init")
def init_project(
    mode: Annotated[Mode | None, typer.Option(help="How to run it.")] = None,
    provider: Annotated[
        setup.ProviderChoice | None, typer.Option(help="Who runs the model, in key mode.")
    ] = None,
    model: Annotated[
        str | None, typer.Option(metavar="NAME", help="The model, in key mode.")
    ] = None,
    name: Annotated[str | None, typer.Option(help="The profile's name.")] = None,
    notes: Annotated[str | None, typer.Option(help="What you are working on.")] = None,
    seed: Annotated[
        list[str] | None,
        typer.Option(metavar="ID", help="An arXiv ID or link of a paper you value. Repeatable."),
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", help="Ask nothing and use the defaults.")] = False,
) -> None:
    """Set up delta-radar for the project in this folder."""
    options = setup.Options(mode, provider, model, name, notes, tuple(seed or ()), yes)
    try:
        setup.run(options)
    except (setup.InitError, ConfigError, ProfileError, ScanError, StoreError) as error:
        raise _fail(str(error)) from None
    except KeyboardInterrupt:
        raise _fail("Stopped. Run dradar init to carry on.", 130) from None
    except (typer.Abort, typer.Exit):
        raise
    except Exception as error:  # a library's message could quote a file: show only its type
        raise _fail(f"dradar init could not finish ({type(error).__name__}).") from None


_NO_PROFILE = "No profile here. Run dradar init in your project folder."
_CHANGE = "To change this, edit .delta/profile.yaml. Your weights win, and 0 hides a technique."
_A_MODEL_MAY_SEE = (
    "A model may see the technique names and weights, notes, seed titles and trusted names "
    "shown here. Nothing else."
)
_RECENT = timedelta(days=30)


def _ref_of(root: Path) -> str | None:
    return next((ref for ref, folder in registered() if _same(folder, root)), None)


def _recent_mentions(store: Store, taxonomy: Taxonomy, now: datetime) -> dict[str, int] | None:
    """slug -> local papers of the last 30 days that mention it; None if there are no papers."""
    texts = store.recent_texts(now - _RECENT)
    if not texts:
        return None
    counts = count_papers(taxonomy, (f"{paper.title}\n{paper.abstract}" for paper in texts))
    return dict(counts.by_slug)


def _print_profile(view: ProfileView, ref: str | None, papers: dict[str, int] | None) -> None:
    # Names, notes and titles come from files and papers. They are only ever printed as
    # Text, so that Rich reads no markup or emoji codes in them.
    console = Console(highlight=False)

    def line(text: str = "") -> None:
        console.print(Text(text))

    line(" · ".join(["dradar", "profile", view.name, *([ref] if ref else [])]))
    if view.scanned_at is None:
        line("Not scanned yet. Run: dradar profile --rescan")
    else:
        day = view.scanned_at.astimezone()
        line(f"{_count(view.scanned_files or 0, 'file')} read on {day.day} {day:%b %Y}")
    line()

    if view.techniques:
        table = Table(box=None, pad_edge=False, padding=(0, 2, 0, 0))
        table.add_column("Technique", overflow="fold")
        table.add_column("Weight", justify="right", no_wrap=True)
        table.add_column("Why", overflow="fold")
        if papers is not None:
            table.add_column("Papers", justify="right", no_wrap=True)
        for technique in view.techniques:
            row = [technique.name, f"{technique.weight:.2f}", ", ".join(technique.why)]
            if papers is not None:
                row.append(f"{papers.get(technique.slug, 0):,}")
            table.add_row(*(Text(cell) for cell in row))
        console.print(Padding(table, (0, 0, 0, 2), expand=False))
    else:
        line(
            "No techniques yet. Add a sentence to notes, or a few seed papers, "
            "in .delta/profile.yaml."
        )
    line()

    seeds = []
    for seed in view.seeds:
        if seed.title is None:
            seeds.append(seed.id or "")
        else:
            seeds.append(seed.title if seed.id is None else f"{seed.title} ({seed.id})")
    fields = Table.grid(padding=(0, 2))
    fields.add_column(min_width=7, no_wrap=True)
    fields.add_column(overflow="fold")
    for label, value in (
        ("Notes", view.notes),
        ("Seeds", "\n".join(seeds)),
        ("Trusted", " · ".join((*view.trusted_authors, *view.trusted_venues))),
    ):
        fields.add_row(label, Text(value or "none"))
    console.print(fields)
    line()
    line(_CHANGE)
    line(_A_MODEL_MAY_SEE)


@app.command()
def profile(
    again: Annotated[
        bool, typer.Option("--rescan", help="Read the project's files again first.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON for scripts.")] = False,
) -> None:
    """Show what delta-radar knows about this project, and what a model may see."""
    try:
        root = find_root(Path.cwd())
        if root is None:
            raise _fail(_NO_PROFILE)
        now = datetime.now(UTC)
        taxonomy = load_taxonomy()
        with Store() as store:
            if again:
                load_profile(root)  # a broken profile stops here, before anything is written
                rescan(root, taxonomy, now=now)
            view, taxonomy = load_view(root, taxonomy, store)
            papers = _recent_mentions(store, taxonomy, now)
        ref = _ref_of(root)
    except (ProfileError, ScanError, StoreError) as error:
        raise _fail(str(error)) from None
    for warning in view.warnings:
        typer.echo(warning, err=True)
    if as_json:
        typer.echo(json.dumps(view.model_dump(mode="json") | {"ref": ref, "papers": papers}))
    else:
        _print_profile(view, ref, papers)
