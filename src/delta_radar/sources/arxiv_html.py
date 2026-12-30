"""An arXiv HTML page (LaTeXML output) to sections.

Pure: no network. The page is untrusted text. The standard library's parser doesn't
check end tags (https://docs.python.org/3/library/html.parser.html), so this keeps
its own stack of open tags.
"""

import re
import unicodedata
from collections import Counter
from html.parser import HTMLParser
from typing import Literal

from delta_radar.sources.base import Section, clean_text

_MAX_DEPTH = 500
_MAX_SECTIONS = 200
_MAX_CHARS = 1_000_000
_MIN_CHARS = 3_000
_MAX_FORMULA = 80

_VOID = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    ]
)
_SKIPPED_TAGS = frozenset(["script", "style", "nav", "header", "footer"])
_SKIPPED_CLASSES = frozenset(
    [
        "ltx_abstract",
        "ltx_authors",
        "ltx_bibliography",
        "ltx_note",
        "ltx_tabular",
        "ltx_equation",
        "ltx_equationgroup",
        "ltx_eqn_table",
        "ltx_ERROR",
    ]
)
_HEADINGS: dict[str, Literal[1, 2]] = {
    "ltx_title_section": 1,
    "ltx_title_appendix": 1,
    "ltx_title_subsection": 2,
}
_PARAGRAPHS = frozenset(["ltx_p", "ltx_caption"])

_SYMBOLS = {
    "times": "×",  # noqa: RUF001
    "pm": "±",
    "sim": "∼",  # noqa: RUF001
    "approx": "≈",
    "leq": "≤",
    "geq": "≥",
    "rightarrow": "→",
    "cdot": "·",
}
_GREEK = frozenset(
    [
        "alpha",
        "beta",
        "gamma",
        "delta",
        "epsilon",
        "zeta",
        "eta",
        "theta",
        "iota",
        "kappa",
        "lambda",
        "mu",
        "nu",
        "xi",
        "omicron",
        "pi",
        "rho",
        "sigma",
        "tau",
        "upsilon",
        "phi",
        "chi",
        "psi",
        "omega",
    ]
)
_WRAPPER = re.compile(r"\\(?:text|mathrm|mathbf)(?=\{)")
_COMMAND = re.compile(r"\\([A-Za-z]+|%)")


def _symbol(match: re.Match[str]) -> str:
    name = match[1]
    if name == "%":
        return "%"
    if name.lower() in _GREEK and name[1:].islower():
        case = "SMALL" if name[0].islower() else "CAPITAL"
        letter = name.upper().replace("LAMBDA", "LAMDA")  # Unicode's spelling
        return unicodedata.lookup(f"GREEK {case} LETTER {letter}")
    return _SYMBOLS.get(name, match[0])


def _runs_into_a_number(text: str) -> bool:
    """Whether a ^ or _ group is followed by a digit: x^{2}3 would read as x^23."""
    scripts: list[bool] = []  # one per open brace: does it follow ^ or _?
    before = ""
    closed = False
    for char in text:
        if closed and char.isdigit():
            return True
        closed = False
        if char == "{":
            scripts.append(before in ("^", "_"))
        elif char == "}" and scripts:
            closed = scripts.pop()
        before = char
    return False


def plain_math(alttext: str) -> str:
    """A short formula as plain text, or "[formula]" if it can't be written that way."""
    text = _COMMAND.sub(_symbol, _WRAPPER.sub("", alttext))
    if _runs_into_a_number(text):
        return "[formula]"
    text = clean_text(text.translate(str.maketrans("", "", "${}")))
    return "[formula]" if "\\" in text or len(text) > _MAX_FORMULA else text


class _TooDeep(Exception):
    pass


class _Full(Exception):
    """A limit is reached: keep what there is."""


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, Literal[1, 2], str | None, list[str]]] = []
        self.chars = 0
        self._open: list[tuple[str, str | None]] = []  # tag, id
        self._names: Counter[str] = Counter()  # of the open tags
        # Where in the stack these start; None when not inside one.
        self._skip: int | None = None
        self._capture: int | None = None
        self._level: Literal[1, 2] | None = None  # set while the capture is a heading
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "br":
            self._add(" ")
        if tag in _VOID:
            return
        if len(self._open) >= _MAX_DEPTH:
            raise _TooDeep
        depth = len(self._open)
        self._open.append((tag, values.get("id")))
        self._names[tag] += 1
        if self._skip is not None:
            return
        classes = set((values.get("class") or "").split())
        if tag == "math":
            alttext = values.get("alttext")
            self._add("[formula]" if alttext is None else plain_math(alttext))
            self._skip = depth  # it holds the formula twice
        elif tag in _SKIPPED_TAGS or classes & _SKIPPED_CLASSES:
            self._skip = depth
        elif self._capture is not None:
            if classes & _PARAGRAPHS:
                self._add(" ")
        else:
            level: Literal[1, 2] | None = next(
                (n for name, n in _HEADINGS.items() if name in classes), None
            )
            if level is not None or classes & _PARAGRAPHS:
                self._capture, self._level, self._text = depth, level, []

    def handle_endtag(self, tag: str) -> None:
        if not self._names[tag]:  # a stray end tag costs no search
            return
        depth = len(self._open) - 1
        while self._open[depth][0] != tag:
            depth -= 1
        # An outer tag that closes an unfinished skipped part or paragraph leaves us
        # with only part of the text: drop it. A heading counts either way.
        cut = False
        if self._skip is not None and depth <= self._skip:
            cut = depth < self._skip
            self._skip = None
        if self._capture is not None and depth <= self._capture:
            whole = depth == self._capture and not cut
            self._capture = None
            if whole or self._level is not None:
                self._finish()
        for name, _ in self._open[depth:]:
            self._names[name] -= 1
        del self._open[depth:]

    def handle_data(self, data: str) -> None:
        if self._skip is None:
            self._add(data)

    def _add(self, text: str) -> None:
        if self._capture is not None and self._skip is None:
            self._text.append(text)

    def _finish(self) -> None:
        """Called while the closing element's ancestors are still on the stack."""
        text = clean_text("".join(self._text))
        if self._level is not None:
            if len(self.found) == _MAX_SECTIONS:
                raise _Full
            anchor = next((ident for tag, ident in reversed(self._open) if tag == "section"), None)
            self.found.append((text, self._level, anchor, []))
        elif text and self.found:  # text before the first heading belongs to no section
            if self.chars + len(text) > _MAX_CHARS:
                raise _Full
            self.chars += len(text)
            self.found[-1][3].append(text)


def parse_html(content: bytes) -> tuple[Section, ...]:
    """The page's sections in order, or () if it can't be used. Never raises.

    A paragraph whose end never comes is left out: half a sentence can say the opposite.
    """
    page = _Page()
    try:
        try:
            page.feed(content.decode("utf-8", "replace"))
            page.close()
        except _Full:
            pass
        sections = tuple(
            Section(title=title, level=level, anchor=anchor, paragraphs=tuple(paragraphs))
            for title, level, anchor, paragraphs in page.found
        )
    except Exception:  # too deep, or the parser gave up on bad markup
        return ()
    main = sum(section.level == 1 for section in sections)
    return sections if main >= 2 and page.chars >= _MIN_CHARS else ()
