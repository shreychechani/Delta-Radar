"""A radar result on the terminal.

Profile, paper and model text is only ever printed as Text, so that Rich reads no
markup or emoji codes in it.
"""

from rich.console import Console
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

from delta_radar.deliver.text import empty_line, heading, paper_url, ranked_label, why_line
from delta_radar.radar import Pick, RadarResult
from delta_radar.sources.base import shorten

_ABSTRACT = 600
_INDENT = (0, 0, 0, 3)
_REPEATED = "Same result as earlier today. For a new match: dradar radar --again"
_TRUSTED = {"author": "From an author you trust", "venue": "From a venue you trust"}


def _print_pick(result: RadarResult, number: int, pick: Pick, console: Console) -> None:
    title = Table.grid(padding=(0, 2), expand=True)
    title.add_column(width=1 if number < 10 else 2, no_wrap=True)
    title.add_column(ratio=1, overflow="fold")
    title.add_column(justify="right", overflow="fold")
    title.add_row(Text(str(number)), Text(pick.title, style="bold"), Text(pick.paper_id))
    console.print(title)

    lines = [why_line(result, pick)]
    lines += [line for name, line in _TRUSTED.items() if name in pick.trusted]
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
