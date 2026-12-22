"""The `dradar` command."""

import json
from datetime import UTC, datetime, timedelta
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from delta_radar import __version__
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
