"""The model's ranking of the shortlist: the prompt that goes out and what comes back.

Only titles, abstracts and ProfileFacts go into a prompt, each field picked by name. A
candidate's closest_seed can be the title of a useful paper, which must stay here.
"""

import html
import re
from collections.abc import Sequence
from typing import Literal, NamedTuple

from pydantic import BaseModel

from delta_radar import prompts
from delta_radar.config import Provider
from delta_radar.llm import LLM, LLMError
from delta_radar.match.candidates import Candidate
from delta_radar.match.threshold import Judged
from delta_radar.profile.build import ProfileFacts
from delta_radar.sources.base import clean_text, shorten

_MAX_TECHNIQUES = 25
_NOTES_CHARS = 2000
_MAX_SEEDS = 10
_SEED_CHARS = 120
_TITLE_CHARS = 200
_ABSTRACT_CHARS = 1200
_WHY_CHARS = 240

# Small open models have small limits: Ollama's context, Groq's tokens per minute.
_BATCH: dict[Provider, int] = {"ollama": 4, "groq": 10}
_DEFAULT_BATCH = 20

_WRAPPING = " \"'*_`\u201c\u201d\u2018\u2019"  # and curly quotes
_NOT_ALLOWED = ("<", ">", "://", "www.", "](")
_DIGIT = re.compile(r"\d")
_EDGES = re.compile(r"^[\W_]+|[\W_]+$")


class RankedItem(BaseModel):
    id: str
    score: Literal[0, 1, 2]
    why: str


class Ranking(BaseModel):
    items: list[RankedItem]


def _data(text: str, limit: int) -> str:
    """Cut, then escaped, so that no text can close the block it is in."""
    return html.escape(shorten(text, limit), quote=False)


class _Said(NamedTuple):
    """What the prompt says about the user's work, cut but not yet escaped."""

    techniques: tuple[tuple[str, float], ...]
    notes: str
    seed_titles: tuple[str, ...]


def _said(facts: ProfileFacts) -> _Said:
    strongest = sorted(facts.techniques, key=lambda t: -t.weight)[:_MAX_TECHNIQUES]
    return _Said(
        tuple((t.name, t.weight) for t in strongest),
        shorten(facts.notes, _NOTES_CHARS),
        tuple(shorten(title, _SEED_CHARS) for title in facts.seed_titles[:_MAX_SEEDS]),
    )


def _work(said: _Said) -> str:
    terms = ", ".join(f"{name} {weight:.2f}" for name, weight in said.techniques)
    fields = (
        ("Techniques (weight 0 to 1)", terms),
        ("Notes", said.notes),
        ("Papers this person values", "; ".join(said.seed_titles)),
    )
    lines = [f"{label}: {html.escape(value, quote=False)}" for label, value in fields if value]
    return "\n".join(["<work>", *lines, "</work>"])


def _paper(candidate: Candidate) -> str:
    fields = (
        ("Title", _data(candidate.title, _TITLE_CHARS)),
        ("Abstract", _data(candidate.abstract, _ABSTRACT_CHARS)),
    )
    lines = [f"{label}: {value}" for label, value in fields if value]
    paper_id = html.escape(candidate.paper_id)
    return "\n".join([f'<paper id="{paper_id}">', *lines, "</paper>"])


def user_prompt(facts: ProfileFacts, candidates: Sequence[Candidate]) -> str:
    return "\n\n".join([_work(_said(facts)), *map(_paper, candidates)])


def _plain(word: str) -> str:
    return _EDGES.sub("", word.casefold())


def clean_why(text: str, known: str) -> str | None:
    """One safe line, or None. A number must come from the user's work or the paper's title."""
    # Entities first: they can hide a tag or a link, and a view would show them as they are.
    why = shorten(clean_text(html.unescape(text)).strip(_WRAPPING), _WHY_CHARS)
    if not why or any(mark in why.casefold() for mark in _NOT_ALLOWED):
        return None
    words = {_plain(word) for word in known.split()}
    if any(_DIGIT.search(word) and _plain(word) not in words for word in why.split()):
        return None
    return why


def rerank(
    llm: LLM,
    provider: Provider,
    facts: ProfileFacts,
    candidates: Sequence[Candidate],
    *,
    run_id: str,
) -> dict[str, Judged]:
    """The model's score and why-line for each candidate it judged, by paper ID."""
    size = _BATCH.get(provider, _DEFAULT_BATCH)
    system = prompts.load("rerank")
    # Without our labels and the weights: their numbers are not facts about the work.
    said = _said(facts)
    work = "\n".join([*(name for name, _ in said.techniques), said.notes, *said.seed_titles])
    judged: dict[str, Judged] = {}
    for start in range(0, len(candidates), size):
        batch = candidates[start : start + size]
        answer = llm.complete_json(
            "rerank", system, user_prompt(facts, batch), Ranking, run_id=run_id
        )
        titles = {candidate.paper_id: candidate.title for candidate in batch}
        for item in answer.items:
            if item.id in titles and item.id not in judged:
                why = clean_why(item.why, f"{work}\n{titles[item.id]}")
                judged[item.id] = Judged(item.score, why)
    # A model that skips most papers would otherwise look like a quiet week.
    if 2 * len(judged) < len(candidates):
        raise LLMError(
            f"The model scored only {len(judged)} of {len(candidates)} papers. Try a larger model."
        )
    return judged
