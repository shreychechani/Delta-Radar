"""A radar result as a Markdown digest.

Profile, paper and model text is escaped, so that it can't add a link, an image, HTML or
formatting. The only links delta-radar writes are addresses it built or checked itself. A
viewer may still link a bare email address in the text: escaping @ can't stop GFM's autolinks.
"""

import re

from delta_radar.deliver.text import (
    empty_line,
    heading,
    paper_url,
    ranked_label,
    trusted_lines,
    why_line,
)
from delta_radar.radar import Pick, RadarResult
from delta_radar.sources.base import clean_text

# A backslash works before any ASCII punctuation:
# https://spec.commonmark.org/0.31.2/#backslash-escapes
_SPECIAL = re.compile(r"([\\`*_\[\]<>#|~&!@])")
# GitHub links bare addresses too: https://github.github.com/gfm/#autolinks-extension-
_WWW = re.compile(r"(www)\.", re.IGNORECASE)
_NUMBERED = re.compile(r"^(\d{1,9})([.)])")  # "1. " would start a list


def escape(text: str) -> str:
    """text as one line of Markdown that reads as it is written."""
    escaped = _SPECIAL.sub(r"\\\1", clean_text(text))
    if escaped.startswith(("-", "+", "=")):
        escaped = "\\" + escaped
    escaped = _NUMBERED.sub(r"\1\\\2", escaped)
    return _WWW.sub(r"\1\\.", escaped.replace("://", "\\://"))


def _pick(result: RadarResult, pick: Pick) -> list[str]:
    parts = [f"## {escape(pick.title)}", escape(why_line(result, pick))]
    parts += trusted_lines(pick)
    parts.append(escape(pick.abstract))
    links = [f"<{url}>"] if (url := paper_url(pick.paper_id)) else []
    if pick.code_url:
        links.append(f"code: <{pick.code_url}>")
    if links:
        parts.append(" · ".join(links))
    # A paper ID has no backtick or space (sources.base.PaperId).
    parts.append(f"useful: `dradar useful {pick.paper_id}` · skip: `dradar skip {pick.paper_id}`")
    return parts


def render_radar(result: RadarResult) -> str:
    parts = [f"# {escape(heading(result))}", escape(ranked_label(result.ranked_by))]
    if not result.picks:
        parts.append(empty_line(result))
    for pick in result.picks:
        parts += _pick(result, pick)
    return "\n\n".join(parts) + "\n"
