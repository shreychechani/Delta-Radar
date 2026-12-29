"""A radar result on the terminal.

Profile, paper and model text is only ever printed as Text, so that Rich reads no
markup or emoji codes in it.
"""

from collections.abc import Mapping, Sequence

from rich.console import Console
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

from delta_radar.deliver.text import (
    day,
    empty_line,
    heading,
    history_why,
    mode_tag,
    paper_url,
    ranked_label,
    trusted_lines,
    why_line,
)
from delta_radar.radar import Pick, RadarResult
from delta_radar.sources.base import shorten
from delta_radar.store import HistoryRow

_ABSTRACT = 600
_INDENT = (0, 0, 0, 3)
_REPEATED = "Same result as earlier today. For a new match: dradar radar --again"
_FEEDBACK = {"useful": "useful", "skip": "skipped"}


def _print_pick(result: RadarResult, number: int, pick: Pick, console: Console) -> None:
    title = Table.grid(padding=(0, 2), expand=True)
    title.add_column(width=1 if number < 10 else 2, no_wrap=True)
    title.add_column(ratio=1, overflow="fold")
    title.add_column(justify="right", overflow="fold")
    title.add_row(Text(str(number)), Text(pick.title, style="bold"), Text(pick.paper_id))
    console.print(title)

    lines = [why_line(result, pick)]
    lines += trusted_lines(pick)
    lines.append(shorten(pick.abstract, _ABSTRACT))
    links = [url] if (url := paper_url(pick.paper_id)) else []
    if pick.code_url:
        links.append(f"code: {pick.code_url}")
    if links:
        lines.append(" · ".join(links))
    for line in lines:
        console.print(Padding(Text(line), _INDENT))
    console.print()
    commands = f"useful: dradar useful {pick.paper_id}   skip: dradar skip {pick.paper_id}"
    console.print(Padding(Text(commands), _INDENT))


def print_radar(result: RadarResult, console: Console) -> None:
    console.print(Text(heading(result)))
    console.print(Text(ranked_label(result.ranked_by)))
    console.print()
    if not result.picks:
        console.print(Text(empty_line(result)))
    for number, pick in enumerate(result.picks, 1):
        if number > 1:
            console.print()
        _print_pick(result, number, pick, console)
    if result.repeated:
        console.print()
        console.print(Text(_REPEATED))


def print_history(rows: Sequence[HistoryRow], names: Mapping[str, str], console: Console) -> None:
    """names: profile ref -> name. A ref without one is shown as it is."""
    papers = "paper" if len(rows) == 1 else "papers"
    console.print(Text(f"dradar · history · {len(rows):,} {papers}"))
    console.print()
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column(overflow="fold")
    for row in rows:
        table.add_row(Text(day(row.shown_at)), Text(f"{row.paper_id}  {row.title}"))
        details = [
            names.get(row.profile, row.profile),
            history_why(row.ranked_by, row.why),
            mode_tag(row.ranked_by),
            _FEEDBACK.get(row.feedback or "", ""),
        ]
        table.add_row(Text(""), Text(" · ".join(part for part in details if part)))
    console.print(table)
