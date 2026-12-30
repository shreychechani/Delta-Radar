"""Paper model, source plugin protocol and registry.

Every paper field is untrusted text from outside: it is cleaned and checked here.
"""

import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime
from importlib.metadata import EntryPoint, entry_points
from typing import Annotated, Literal, NamedTuple, Protocol, runtime_checkable

import httpx2
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)

from delta_radar import __version__

PROJECT_URL = "https://github.com/shreychechani/Delta-Radar"
USER_AGENT = f"delta-radar/{__version__} (+{PROJECT_URL})"
ENTRY_POINT_GROUP = "delta_radar.sources"

_BUILT_IN: dict[str, str] = {"arxiv": "delta_radar.sources.arxiv:ArxivSource"}

# The host must not be the tail of another one (evilgithub.com, gist.github.com).
_CODE_LINK = re.compile(
    r"(?<![^\W_])(?<![.@-])(?:https?://)?(?:www\.)?"
    r"(github\.com|gitlab\.com|codeberg\.org|bitbucket\.org)"
    r"/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)"
)
# Site pages, not repositories; "." and ".." would walk up the path.
_NOT_OWNERS = {".", "..", "orgs", "topics", "features", "sponsors", "about", "marketplace"}

_MODEL = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class SourceError(Exception):
    """A source failed. The message is safe to print: no URL, path or text from the server."""


def clean_text(text: str) -> str:
    """One line, without control characters, hidden direction marks or lone surrogates."""
    spaced = " ".join(text.split())  # first: line breaks and tabs are control characters too
    kept = "".join(c for c in spaced if unicodedata.category(c) not in {"Cc", "Cf", "Cs"})
    return " ".join(kept.split())  # a dropped character can leave two spaces side by side


def shorten(text: str, limit: int) -> str:
    """At most limit characters: cut at a word, with " …" added."""
    if len(text) <= limit:
        return text
    room = limit - 2
    head = text[: room + 1]
    cut = head.rfind(" ")
    kept = head[:cut].rstrip() if cut > 0 else ""
    return f"{kept or text[:room]} …"


class Answer(NamedTuple):
    status: int
    headers: httpx2.Headers
    body: bytes


class TooLarge(Exception):
    """An answer with a body over the caller's limit."""


def get_capped(
    client: httpx2.Client, url: str, params: Mapping[str, str], max_bytes: int
) -> Answer:
    """A GET without redirects that keeps at most max_bytes of the unpacked body."""
    with client.stream("GET", url, params=params, follow_redirects=False) as response:
        body = bytearray()
        for chunk in response.iter_bytes(65_536):
            if len(body) + len(chunk) > max_bytes:
                raise TooLarge
            body += chunk
        return Answer(response.status_code, response.headers, bytes(body))


def _clean_value(value: object) -> object:
    return clean_text(value) if isinstance(value, str) else value


def _drop_empty(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(name for name in names if name)


PaperId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9:._/-]{0,99}$")]
CodeUrl = Annotated[
    str,
    StringConstraints(
        pattern=r"^https://(github\.com|gitlab\.com|codeberg\.org|bitbucket\.org)"
        r"/[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$"
    ),
]
_CleanStr = Annotated[str, BeforeValidator(_clean_value)]
# Cut, not refused: a long note never rejects a paper.
_Note = Annotated[_CleanStr, AfterValidator(lambda text: text[:500])]


def find_code_url(*texts: str | None) -> str | None:
    """The first link to a code repository, texts in order. Never opened, only stored."""
    for text in texts:
        for match in _CODE_LINK.finditer((text or "").replace("\\_", "_")):
            host, owner, repo = match.groups()
            repo = repo.rstrip(".").removesuffix(".git").rstrip(".")  # "" for "." and ".."
            if owner.lower() in _NOT_OWNERS or not repo:
                continue
            if len(owner) <= 100 and len(repo) <= 100:
                return f"https://{host}/{owner}/{repo}"
    return None


class Paper(BaseModel):
    model_config = _MODEL

    id: PaperId  # base ID, no version
    version: int = Field(default=1, ge=1, le=2**31)
    source: _CleanStr
    title: _CleanStr = Field(min_length=1, max_length=1_000)
    abstract: _CleanStr = Field(min_length=1, max_length=20_000)
    authors: Annotated[tuple[_CleanStr, ...], AfterValidator(_drop_empty)] = ()
    # the primary one first
    categories: Annotated[tuple[_CleanStr, ...], AfterValidator(_drop_empty)] = ()
    published: AwareDatetime  # when version 1 was submitted
    code_url: CodeUrl | None = None
    comment: _Note = ""  # arXiv's note, such as "Accepted at ..."
    journal_ref: _Note = ""


class PaperSignal(BaseModel):
    model_config = _MODEL

    paper_id: PaperId
    upvotes: int = Field(ge=0, le=2**31)
    code_url: CodeUrl | None = None


_Anchor = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,60}")


def _anchor(value: str | None) -> str | None:
    return value if value is not None and _Anchor.fullmatch(value) else None


class Section(BaseModel):
    """A part of a paper's full text. Untrusted, like every paper field."""

    model_config = _MODEL

    # as printed, such as "4.1 Results"
    title: Annotated[_CleanStr, AfterValidator(lambda text: text[:200])]
    level: Literal[1, 2]
    anchor: Annotated[str | None, AfterValidator(_anchor)] = None  # the page's own id
    paragraphs: Annotated[tuple[_CleanStr, ...], AfterValidator(_drop_empty)]  # one line each


class FullText(BaseModel):
    model_config = _MODEL

    paper_id: PaperId
    version: int = Field(ge=1, le=2**31)
    kind: Literal["html", "pdf"]
    sections: tuple[Section, ...]


@runtime_checkable
class Source(Protocol):
    name: str
    rate_limit_seconds: float

    def fetch_new(
        self, since: datetime, until: datetime, categories: Sequence[str]
    ) -> Iterator[Paper]:
        """Papers first submitted between since and until, both with a time zone.

        Unknown categories are ignored. A paper may be returned twice.
        """
        ...

    def search(self, query: str, window: tuple[date, date], limit: int) -> Iterator[Paper]: ...

    def full_text(self, paper_id: str, version: int) -> FullText | None:
        """The text of one version of a paper.

        None: this source has no readable text of it. SourceError: it could not be asked.
        """
        ...


def make_client(*, follow_redirects: bool = False) -> httpx2.Client:
    """The one HTTP client for sources. Call it as base.make_client so tests can patch it."""
    return httpx2.Client(
        headers={"User-Agent": USER_AGENT},
        limits=httpx2.Limits(max_connections=1),
        timeout=httpx2.Timeout(60, connect=10),
        follow_redirects=follow_redirects,
    )


def load_source(name: str) -> Source:
    """A built-in source, or else the installed plugin of that name."""
    if name in _BUILT_IN:  # first, so a plugin can't replace a built-in
        found = [EntryPoint(name, _BUILT_IN[name], ENTRY_POINT_GROUP)]
    else:
        found = list(entry_points(group=ENTRY_POINT_GROUP, name=name))
    if not found:
        raise SourceError(f'There is no source called "{name}". Check sources in config.toml.')
    if len(found) > 1:
        raise SourceError(f'Two installed packages provide a source called "{name}".')
    # Raise outside the except block: a plugin's exception must not stay attached.
    try:
        source = found[0].load()()
        # Inside the try: reading a plugin's attributes runs its code.
        if isinstance(source, Source) and source.name == name:
            return source
    except Exception as error:
        problem = f"could not be loaded ({type(error).__name__})"
    else:
        problem = "does not follow the delta-radar source interface"
    raise SourceError(f'The source "{name}" {problem}.')
