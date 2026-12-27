"""The wording every view shares. Plain strings: a view must never read them as markup."""

from datetime import datetime

from delta_radar.radar import Pick, RadarResult
from delta_radar.sources.arxiv import seed_id

_BASIC = "matched locally, not AI-ranked (basic mode)"
_AGENT = "ranked by your AI app (agent mode)"
# How the lines of match.candidates.reason start: local facts, not a model's opinion.
_LOCAL_REASONS = (
    "Matches your work on: ",
    "Close to a paper you value: ",
    "Close to your notes and techniques",
)


def ranked_label(ranked_by: str) -> str:
    """How the picks were ranked, with the exact strings of DESIGN.md."""
    if ranked_by == "basic":
        return _BASIC
    if ranked_by == "agent":
        return _AGENT
    return f"ranked by {ranked_by.removeprefix('key:')} (key mode)"


def day(moment: datetime) -> str:
    """8 Dec 2026, in local time."""
    local = moment.astimezone()
    return f"{local.day} {local:%b %Y}"


def _days(number: int) -> str:
    return f"{number} day" if number == 1 else f"{number} days"


def heading(result: RadarResult) -> str:
    if result.days == 7:
        period = f"week of {day(result.start)}"
    elif result.days == 1:
        period = day(result.made_at)
    else:
        period = f"last {_days(result.days)}"
    papers = "paper" if result.considered == 1 else "papers"
    count = f"{len(result.picks):,} of {result.considered:,} new {papers}"
    return f"dradar · radar · {result.name} · {period} · {count}"


def empty_line(result: RadarResult) -> str:
    if not result.considered:
        return f"No new papers in the last {_days(result.days)}."
    when = "this week" if result.days == 7 else "this time"
    return f"Nothing relevant {when}. That's the point."


def why_line(result: RadarResult, pick: Pick) -> str:
    """A model's why-line is its opinion, and every view says so."""
    if result.ranked_by == "basic" or pick.why.startswith(_LOCAL_REASONS):
        return pick.why
    return f"Why for you: {pick.why} (model's opinion, not checked against the paper)"


def paper_url(paper_id: str) -> str | None:
    """The arXiv page, only for an ID that arXiv can have."""
    if seed_id(paper_id) != paper_id:
        return None
    return f"https://arxiv.org/abs/{paper_id}"
