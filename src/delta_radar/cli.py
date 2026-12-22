"""The `dradar` command."""

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated

import typer
from rich.console import Console
from rich.progress import Progress, TaskID
from rich.table import Table
from rich.text import Text

from delta_radar import __version__
from delta_radar.config import ConfigError, load_config
from delta_radar.embed import EmbedError
from delta_radar.ingest import FetchReport, refresh
from delta_radar.ingest import Progress as Step
from delta_radar.sources.base import SourceError
from delta_radar.store import Store, StoreError, UsageRow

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
        with Store() as store, _progress_bars() as step:
            report = refresh(store, config, days=days, now=datetime.now(UTC), progress=step)
    except (ConfigError, StoreError, SourceError) as error:
        raise _fail(str(error)) from None
    except EmbedError as error:
        raise _fail(f"{error}\nThe papers are saved.") from None
    except KeyboardInterrupt:
        raise _fail("Stopped. Run the same command to carry on.", 130) from None
    typer.echo(report.model_dump_json() if as_json else _result_line(report))
    for warning in report.warnings:
        typer.echo(warning, err=True)
