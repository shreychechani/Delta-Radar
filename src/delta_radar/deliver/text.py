"""The wording every view shares. Plain strings: a view must never read them as markup."""

from datetime import datetime

from delta_radar.radar import Pick, RadarResult
from delta_radar.sources.arxiv import seed_id

_BASIC = "matched locally, not AI-ranked (basic mode)"
_AGENT = "ranked by your AI app (agent mode)"
_TRUSTED = {"author": "From an author you trust", "venue": "From a venue you trust"}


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
    if result.ranked_by == "basic" or pick.why_is_local:
        return pick.why
    return _opinion(pick.why)


def _opinion(why: str) -> str:
    return f"Why for you: {why} (model's opinion, not checked against the paper)"


def history_why(ranked_by: str, why: str) -> str:
    """History rows don't record whose line it is, so outside basic mode all are labelled."""
    return why if ranked_by == "basic" or not why else _opinion(why)


def mode_tag(ranked_by: str) -> str:
    return f"{ranked_by.partition(':')[0]} mode"


def trusted_lines(pick: Pick) -> list[str]:
    return [line for name, line in _TRUSTED.items() if name in pick.trusted]


def paper_url(paper_id: str) -> str | None:
    """The arXiv page, only for an ID that arXiv can have."""
    if seed_id(paper_id) != paper_id:
        return None
    return f"https://arxiv.org/abs/{paper_id}"
