"""Splitting a paper's text into numbered sentences, and choosing which to send.

Pure. The text is untrusted paper text and stays data. IDs are stable for the same
input, and a change in one section changes no other section's IDs.
"""

import re
from collections.abc import Sequence
from typing import NamedTuple

from delta_radar.sources.base import Section, clean_text

SPLITTER = 1  # raise it whenever split() or number() can answer differently

# Compared without case. Too many only joins two sentences; too few cuts off a condition.
_ABBREVIATIONS = tuple(
    [
        "e.g.",
        "i.e.",
        "al.",
        "fig.",
        "figs.",
        "eq.",
        "eqs.",
        "eqn.",
        "eqns.",
        "sec.",
        "secs.",
        "sect.",
        "sects.",
        "tab.",
        "tabs.",
        "ref.",
        "refs.",
        "alg.",
        "algs.",
        "thm.",
        "prop.",
        "lem.",
        "cor.",
        "def.",
        "app.",
        "ch.",
        "vol.",
        "pp.",
        "etc.",
        "vs.",
        "cf.",
        "ca.",
        "resp.",
        "approx.",
        "avg.",
        "max.",
        "min.",
        "std.",
        "incl.",
        "viz.",
        "w.r.t.",
        "no.",
        "st.",
        "dr.",
        "prof.",
        "mr.",
        "mrs.",
        "ms.",
    ]
)
# One pattern, not a loop: a megabyte of text has hundreds of thousands of dots to ask about.
_ABBREVIATION = re.compile(rf"(?<![^\W_])(?:{'|'.join(map(re.escape, _ABBREVIATIONS))})\Z", re.I)
_LONGEST = max(map(len, _ABBREVIATIONS))
_CLOSERS = frozenset(")]}\"'\u201d\u2019\u00bb")
_OPENERS = frozenset("([{\"'\u201c\u2018\u00ab")
_MAX_BRACKET = 300
_SHORT_PIECE = 15
_MAX_SECTION, _MAX_N = 999, 99_999  # what the form of an ID holds

_MIN_WORDS = 4
_MAX_SENTENCE = 600
_REST, _LAST = 4, 5
_RANKS = (  # words in a section title, checked in this order; the abstract is rank 0
    (_LAST, ("related work", "background", "appendix", "acknowledg")),
    (1, ("result", "experiment", "evaluation", "ablation", "finding", "performance")),
    (2, ("method", "approach", "model", "architecture", "algorithm", "training", "implementation")),
    (3, ("conclusion", "discussion", "limitation", "introduction")),
)
_SHARES = ((0, 1.0), (1, 0.45), (2, 0.35))  # rank, share of the limit in the first pass


class Sentence(NamedTuple):
    sid: str
    section: str
    text: str
    anchor: str | None
    top: str  # the level 1 section's title; its own for a level 1 section


def _bracketed_until(text: str) -> list[int]:
    """For each "(", where its ")" is, if that is close enough; else 0."""
    until = [0] * len(text)
    opened: list[int] = []
    for i, char in enumerate(text):
        if char == "(":
            opened.append(i)
        elif char == ")" and opened:
            start = opened.pop()
            if i - start <= _MAX_BRACKET:
                until[start] = i
    return until


def _is_abbreviation(text: str, dot: int) -> bool:
    before = text[max(0, dot - 2) : dot]
    # A single letter, such as an initial.
    if before[-1:].isalpha() and not (
        len(before) == 2 and (before[0].isalnum() or before[0] in "'\u2019")
    ):
        return True
    # The lookbehind sees the character before pos, so a word's tail doesn't count.
    return _ABBREVIATION.search(text, max(0, dot + 1 - _LONGEST), dot + 1) is not None


def _ends_here(text: str, space: int) -> bool:
    after = text[space + 1]  # clean text never ends in a space
    if not (after.isupper() or after.isdigit() or after in _OPENERS):
        return False
    end = space - 1
    while end >= 0 and text[end] in _CLOSERS:
        end -= 1
    if end < 0 or text[end] not in ".!?":
        return False
    return text[end] != "." or not _is_abbreviation(text, end)


def split(text: str) -> list[str]:
    """The sentences of a text. Joined with spaces they are clean_text(text) again."""
    text = clean_text(text)
    if not text:
        return []
    until = _bracketed_until(text)
    inside = 0
    cuts: list[int] = []  # the spaces to cut at
    for i, char in enumerate(text):
        inside = max(inside, until[i])
        if char == " " and inside <= i and _ends_here(text, i):
            cuts.append(i)
    # A short piece joins the one before it: the cut in front of it goes.
    ends = [*cuts[1:], len(text)]
    kept = [cut for cut, end in zip(cuts, ends, strict=False) if end - cut - 1 >= _SHORT_PIECE]
    return [
        text[start + 1 : end] for start, end in zip([-1, *kept], [*kept, len(text)], strict=True)
    ]


def number(abstract: str, sections: Sequence[Section]) -> list[Sentence]:
    """Every sentence with an ID s<section>.<subsection>.<n>. Section 0 is the abstract."""
    found = [
        Sentence(f"s0.0.{n}", "Abstract", text, None, "Abstract")
        for n, text in enumerate(split(abstract)[:_MAX_N], 1)
    ]
    major = minor = 0
    top = ""
    for part in sections:
        if part.level == 2 and major:  # one before any section counts as a section
            minor += 1
        else:
            major, minor, top = major + 1, 0, part.title
        if major > _MAX_SECTION or minor > _MAX_SECTION:
            continue
        texts = (text for paragraph in part.paragraphs for text in split(paragraph))
        # range comes first, so that zip stops before it splits more than it needs
        found += (
            Sentence(f"s{major}.{minor}.{n}", part.title, text, part.anchor, top)
            for n, text in zip(range(1, _MAX_N + 1), texts, strict=False)
        )
    return found


def _title_rank(title: str) -> int:
    title = title.casefold()
    return next((rank for rank, words in _RANKS if any(word in title for word in words)), _REST)


def _rank(sentence: Sentence) -> int:
    if sentence.sid.startswith("s0."):
        return 0
    own, top = _title_rank(sentence.section), _title_rank(sentence.top)
    if top == _LAST or own == _REST:
        return top
    return own


def _is_whole(sentence: Sentence) -> bool:
    """Outside the abstract, a piece without an end mark is likely cut by a formula or list."""
    return sentence.sid.startswith("s0.") or sentence.text.rstrip("".join(_CLOSERS)).endswith(
        (".", "!", "?")
    )


def select(sentences: Sequence[Sentence], limit: int) -> list[Sentence]:
    """The sentences worth sending that fit in limit characters, in document order.

    A subsection whose own title says nothing takes the rank of its section, and
    everything under related work or an appendix comes last.
    """
    ranked: list[tuple[int, int, int]] = []  # rank, position, length as a prompt line
    for i, sentence in enumerate(sentences):
        if len(sentence.text.split()) < _MIN_WORDS or len(sentence.text) > _MAX_SENTENCE:
            continue
        if not _is_whole(sentence):
            continue
        ranked.append((_rank(sentence), i, len(f"[{sentence.sid}] {sentence.text}\n")))
    ranked.sort()

    chosen: set[int] = set()
    used = 0
    for wanted, share in _SHARES:
        quota = int(limit * share)
        for rank, i, size in ranked:
            if rank == wanted and size <= quota and used + size <= limit:
                chosen.add(i)
                quota -= size
                used += size
    for _, i, size in ranked:
        if i not in chosen and used + size <= limit:
            chosen.add(i)
            used += size
    return [sentences[i] for i in sorted(chosen)]
