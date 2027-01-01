"""The local half of the claim check: does the quote, and do the numbers, match the sentence?

Pure. Claims are a model's words and sentences a paper's: both are untrusted. A claim is
dropped with a reason code, never cut or repaired.
"""

import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from typing import Literal, NamedTuple

from pydantic import BaseModel
from rapidfuzz import fuzz

from delta_radar.cards.sentences import Sentence
from delta_radar.llm import clean_line
from delta_radar.sources.base import clean_text

_MAX_CLAIMS = 6
_MAX_CLAIM = 300
_MIN_WORDS = 4
_MIN_RATIO = 92

_STRAIGHT = str.maketrans(
    {
        **dict.fromkeys("\u2018\u2019\u201a\u201b\u02bc\u2032", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f", '"'),
        "\u2212": "-",  # minus
        "\u00d7": "x",
    }
)
# A number with its power ("10^-5", "1e-5") and, if attached, its unit. ".5" is one too.
_NUMBER = re.compile(
    r"(?P<value>(?<![\w.])\.\d+|\d+(?:[.,]\d+)*)"
    r"(?P<power>(?:[\^_]|e(?=[+-]?\d))[+-]?\d+)?"
    r"(?P<unit>\s?%|\s?percent\b|[xkmbt](?![^\W_]))?"
)
_THOUSANDS = re.compile(r",(?=\d{3}(?!\d))")
_BRACED_POWER = re.compile(r"\^\{\s*([+-]?\d+)\s*\}")
_NEGATION = re.compile(r"\b(?:no|not|never|without|cannot|neither|nor)\b|n't")
# The same, with the word it negates.
_NEGATED = re.compile(rf"(?:{_NEGATION.pattern})(?:\W+\w+)?")
_EDGES = re.compile(r"^[\W_]+|[\W_]+$")
_NEGATION_REACH = 5  # words before a quote in which a negation still bears on it
# Superscript and subscript digits after a digit. NFKC would make 10\u00b2 into 102.
_SUPER = re.compile(r"(?<=\d)[\u00b2\u00b3\u00b9\u2070\u2074-\u207e]+")
_SUB = re.compile(r"(?<=\d)[\u2080-\u208e]+")

Problem = Literal[
    "not_usable", "unknown_sid", "quote_mismatch", "number_mismatch", "partial", "no", "no_verdict"
]


class DraftClaim(BaseModel):
    text: str
    sid: str
    quote: str


class Checked(NamedTuple):
    claim: DraftClaim
    sentence: Sentence | None
    problem: Problem | None  # None: passed so far


def _apart(text: str) -> str:
    """A space between a digit and a sign that NFKC writes out as digits: 2\u00bd is not 21."""
    out: list[str] = []
    for char in text:
        if (
            out
            and out[-1].isdigit()
            and not char.isascii()
            and unicodedata.category(char) != "Nd"
            and any(c in "0123456789" for c in unicodedata.normalize("NFKC", char))
        ):
            out.append(" ")
        out.append(char)
    return "".join(out)


def _trim(text: str) -> str:
    """Without outer spaces, quotes and dots. The dot of ".5" stays."""
    start = 0
    while start < len(text) and (
        text[start] in " \"'" or (text[start] == "." and not text[start + 1 : start + 2].isdigit())
    ):
        start += 1
    return text[start:].rstrip(" \"'.")


def _fold(text: str) -> str:
    text = _SUB.sub(r"_\g<0>", _SUPER.sub(r"^\g<0>", clean_text(text)))
    text = unicodedata.normalize("NFKC", _apart(text)).casefold()
    # Casefolding can undo NFKC, and NFKC can bring back spaces.
    text = clean_text(unicodedata.normalize("NFKC", text)).translate(_STRAIGHT)
    text = "".join("-" if unicodedata.category(c) == "Pd" else c for c in text)
    return _trim(_BRACED_POWER.sub(r"^\1", text).replace("^+", "^"))


def normalise(text: str) -> str:
    """The form in which a quote and a sentence are compared."""
    while (folded := _fold(text)) != text:
        text = folded
    return text


class _Number(NamedTuple):
    sign: str
    value: str  # with its power
    unit: str


def _numbers_in(text: str) -> list[_Number]:
    """The numbers of a normalised text, as often and in the order they stand."""
    found = []
    for match in _NUMBER.finditer(text):
        value = _THOUSANDS.sub("", match["value"])
        if value.startswith("."):
            value = f"0{value}"
        if value.count(".") == 1 and "," not in value:
            value = value.rstrip("0").rstrip(".")
        start = match.start()
        # A minus, not the hyphen of "gpt-4" or of a range.
        signed = text[:start].endswith("-") and not text[:start][-2:-1].isalnum()
        unit = (match["unit"] or "").strip().replace("percent", "%")
        power = (match["power"] or "").replace("+", "")  # 1e+5 is 1e5
        found.append(_Number("-" if signed else "", value + power, unit))
    return found


def numbers(text: str) -> frozenset[str]:
    """The numbers in a text, without sign or unit, so that 1,000 is 1000 and 4.0 is 4."""
    return frozenset(number.value for number in _numbers_in(normalise(text)))


def _numbers_fit(claim: str, sentence: str) -> bool:
    """Whether the sentence has each number of the claim, with the unit the claim gives it.

    Signs are not compared: a claim says "falls by 3" where the paper prints -3.
    """
    there = _numbers_in(normalise(sentence))
    values = {number.value for number in there}
    units = {(number.value, number.unit) for number in there}
    return all(
        number.value in values and (not number.unit or (number.value, number.unit) in units)
        for number in _numbers_in(normalise(claim))
    )


def _locate(quote: str, sentence: str) -> int | None:
    """Where the normalised quote starts in the normalised sentence, or None if it isn't there."""
    words = sum(any(c.isalnum() for c in word) for word in quote.split())
    if not quote or (words < _MIN_WORDS and quote != sentence):
        return None
    # At word edges, and no number cut short: "3" of "3.5", "10" of "10^6" or of "10-20".
    before = r"(?<!\w)(?<!\d[.,])"
    if re.match(r"\.?\d", quote):
        before += r"(?<![.^-])"  # nor its front: the "5" of ".5", "-5" or "10^5"
    exact = re.search(rf"{before}{re.escape(quote)}(?!\w|[.,]\d|\^|-\d)", sentence)
    if exact:
        return exact.start()
    # A longer quote has text of its own around the sentence.
    if len(quote) > len(sentence):
        return None
    for start, span in _spans(quote, sentence):
        # One changed digit or a "not" hardly lowers the score of a long quote.
        if (
            fuzz.ratio(quote, span) >= _MIN_RATIO
            and _numbers_in(quote) == _numbers_in(span)
            and _NEGATED.findall(quote) == _NEGATED.findall(span)
        ):
            return start
    return None


def _bare(word: str) -> str:
    return _EDGES.sub("", word) or word


def _spans(quote: str, sentence: str) -> Iterator[tuple[int, str]]:
    """The parts of the sentence that begin with the quote's first word and end with its last.

    A part chosen by score alone can slide past a "not" near one end of the quote.
    """
    words = quote.split()
    first, last = _bare(words[0]), _bare(words[-1])
    found = list(re.finditer(r"\S+", sentence))
    ends = [match.end() for match in found if _bare(match[0]) == last]
    for match in found:
        if _bare(match[0]) == first:
            for end in ends:
                if end > match.start():
                    yield match.start(), _trim(sentence[match.start() : end])


def quote_matches(quote: str, sentence: str) -> bool:
    """Whether the quote is, nearly word for word, part of the sentence."""
    return _locate(normalise(quote), normalise(sentence)) is not None


def _negation_cut_off(sentence: str, start: int) -> bool:
    """Whether a negation stands shortly before the place where the quote starts."""
    words = list(re.finditer(r"\S+", sentence[:start]))[-_NEGATION_REACH:]
    return bool(words) and any(
        words[0].start() <= found.start() < start for found in _NEGATION.finditer(sentence)
    )


def _compare(claim: DraftClaim, text: str) -> Problem | None:
    """What is wrong with a claim's quote or numbers, against the sentence it cites."""
    sentence = normalise(text)
    start = _locate(normalise(claim.quote), sentence)
    if start is None:
        return "quote_mismatch"
    # "beats the baseline", quoted from "never beats the baseline", for a claim without "never".
    if _negation_cut_off(sentence, start) and not _NEGATION.search(normalise(claim.text)):
        return "quote_mismatch"
    if not _numbers_fit(claim.text, text):
        return "number_mismatch"
    return None


def check_quotes(claims: Sequence[DraftClaim], sentences: Mapping[str, Sentence]) -> list[Checked]:
    """The first 6 claims, cleaned, each with its sentence and what is wrong with it."""
    checked: list[Checked] = []
    seen: set[str] = set()
    for draft in claims[:_MAX_CLAIMS]:
        line = clean_line(draft.text)
        # Cleaned whether it passes or not: dropped claims are stored too.
        claim = DraftClaim(
            text=clean_text(draft.text) if line is None else line,
            sid=clean_text(draft.sid),
            quote=clean_text(draft.quote),
        )
        sentence = sentences.get(claim.sid)
        problem: Problem | None = None
        if line is None or len(line) > _MAX_CLAIM or normalise(line) in seen:
            problem = "not_usable"
        elif sentence is None:
            problem = "unknown_sid"
        else:
            problem = _compare(claim, sentence.text)
        if line is not None and len(line) <= _MAX_CLAIM:
            seen.add(normalise(line))
        checked.append(Checked(claim, sentence, problem))
    return checked
