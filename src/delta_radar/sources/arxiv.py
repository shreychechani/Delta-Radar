"""arXiv: queries through its API, and the full text of a paper from its HTML page.

The API is https://info.arxiv.org/help/api/user-manual.html; arXiv's rules for robots
are at https://info.arxiv.org/help/robots.html. Everything in an answer is untrusted
text.
"""

import io
import logging
import re
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, NamedTuple

import feedparser
import httpx2

from delta_radar.config import is_category
from delta_radar.sources import base
from delta_radar.sources.arxiv_html import parse_html
from delta_radar.sources.base import FullText, Paper, SourceError, find_code_url
from delta_radar.sources.limiter import RateLimiter
from delta_radar.store import default_db_path

API_URL = "https://export.arxiv.org/api/query"
# Not the export host: its robots.txt disallows everything.
HTML_URL = "https://arxiv.org/html/"
PAGE_SIZE = 1000  # arXiv allows 2,000; smaller pages answer faster
MAX_RESULTS = 30_000  # arXiv's cap per query

_SEARCH_WORDS = 12
_SEARCH_LIMIT = 200
_IDS_PER_REQUEST = 100
_WAITS = (10, 30, 60)  # before tries 2, 3 and 4
_MAX_RETRY_AFTER = 120
_MAX_BYTES = 50_000_000  # of one unpacked answer
_MAX_PAGE_BYTES = 10_000_000  # of one unpacked full-text page
_PAGE_PAUSE = 15  # seconds: the delay arxiv.org/robots.txt asks for after /html

_ID = re.compile(
    r"(?:arXiv:|https?://(?:(?:www|export)\.)?arxiv\.org/(?:abs|pdf)/)?"
    r"(\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})"
    r"(?:v([1-9]\d{0,3}))?",
    re.ASCII,
)
# https://arxiv.org/archive, the archives that old identifiers were issued in
_ARCHIVES = frozenset(
    [
        "astro-ph",
        "cond-mat",
        "cs",
        "gr-qc",
        "hep-ex",
        "hep-lat",
        "hep-ph",
        "hep-th",
        "math",
        "math-ph",
        "nlin",
        "nucl-ex",
        "nucl-th",
        "physics",
        "q-bio",
        "quant-ph",
        "acc-phys",
        "adap-org",
        "alg-geom",
        "ao-sci",
        "atom-ph",
        "bayes-an",
        "chao-dyn",
        "chem-ph",
        "cmp-lg",
        "comp-gas",
        "dg-ga",
        "funct-an",
        "mtrl-th",
        "patt-sol",
        "plasm-ph",
        "q-alg",
        "solv-int",
        "supr-con",
    ]
)
_WORD = re.compile(r"[^\W_]+(?:-[^\W_]+)*")

_NOT_ACCEPTED = "arXiv did not accept the request."
_UNREADABLE = "arXiv sent an answer delta-radar could not read. Try again later."
_RATE_LIMITED = "arXiv is rate-limiting. Wait a few minutes and run the command again."
_UNREACHABLE = "Could not reach arXiv. Check your connection and run the command again."
_FORBIDDEN = "arXiv refused to give the full text (HTTP 403). Try again much later."
_TOO_MANY = "That is too many papers for one arXiv request. Use fewer days or categories."

_log = logging.getLogger(__name__)


def split_id(text: str) -> tuple[str, int | None] | None:
    """An arXiv ID, "arXiv:" name or abs/pdf link as (base ID, version), or None."""
    match = _ID.fullmatch(text)
    if match is None:
        return None
    base_id, version = match.groups()
    return base_id, None if version is None else int(version)


def seed_id(text: str) -> str | None:
    """split_id for text the user wrote: only an ID that can exist, as arXiv answers it.

    No version, and no subject class on an old ID (math.GT/0309136 is math/0309136).
    https://info.arxiv.org/help/arxiv_identifier.html
    """
    found = split_id(text)
    if found is None:
        return None
    archive, slash, number = found[0].rpartition("/")
    archive = archive.partition(".")[0]
    if slash and archive not in _ARCHIVES:
        return None
    yymm, sequence = number[:4], number[5:]
    if not "01" <= yymm[2:] <= "12":
        return None
    if slash:
        return f"{archive}/{number}"
    # The new scheme started in 0704, with 4 digits after the dot, and 5 from 1501.
    if yymm < "0704" or len(sequence) != (4 if yymm < "1501" else 5):
        return None
    return number


class FeedPage(NamedTuple):
    total: int
    # The plan's name for it; it hides tuple.count, which nothing here uses.
    count: int  # pyright: ignore[reportIncompatibleMethodOverride]  # includes skipped entries
    papers: list[Paper]


class _Unreadable(Exception):
    """An answer that is not a whole feed. Asking again may help."""


def _paper(entry: Any) -> Paper | None:  # feedparser has no useful types
    try:
        found = split_id(entry["id"])
        if found is None:
            return None
        terms = [entry.get("arxiv_primary_category", {}).get("term", "")]
        terms += [tag.get("term") or "" for tag in entry.get("tags", [])]
        return Paper(
            id=found[0],
            version=found[1] or 1,
            source="arxiv",
            title=entry["title"],
            abstract=entry["summary"],
            authors=tuple(author.get("name", "") for author in entry.get("authors", [])),
            categories=tuple(dict.fromkeys(term for term in terms if is_category(term))),
            published=datetime.fromisoformat(entry["published"]),
            code_url=find_code_url(entry.get("arxiv_comment"), entry["summary"]),
            comment=entry.get("arxiv_comment") or "",
            journal_ref=entry.get("arxiv_journal_ref") or "",
        )
    except (AttributeError, KeyError, TypeError, ValueError):  # pydantic's is a ValueError
        return None


def parse_feed(content: bytes) -> FeedPage:
    """One answer as a page. Raises only _Unreadable or SourceError."""
    try:
        return _read_feed(content)
    except (_Unreadable, SourceError):
        raise
    except Exception:  # feedparser raises many types on bad bytes
        raise _Unreadable from None


def _read_feed(content: bytes) -> FeedPage:
    # Always a stream: feedparser may open a string or bytes as a URL or file name.
    feed: Any = feedparser.parse(io.BytesIO(content))
    total = feed.feed.get("opensearch_totalresults", "")
    if feed.bozo or not (
        isinstance(total, str) and len(total) <= 9 and total.isascii() and total.isdigit()
    ):
        raise _Unreadable
    if any("/api/errors" in entry.get("id", "") for entry in feed.entries):
        raise SourceError(_NOT_ACCEPTED)
    papers = [paper for entry in feed.entries if (paper := _paper(entry)) is not None]
    skipped = len(feed.entries) - len(papers)
    if skipped:
        noun = "paper" if skipped == 1 else "papers"
        _log.warning("Skipped %d %s from arXiv that could not be read.", skipped, noun)
    return FeedPage(int(total), len(feed.entries), papers)


def _refused(content: bytes) -> bool:
    """Whether the body is arXiv's own error entry."""
    try:
        parse_feed(content)
    except SourceError:
        return True
    except _Unreadable:
        return False
    return False


class _Retry(NamedTuple):
    message: str  # for after the last try
    rate_limited: bool = False
    retry_after: int = 0


def _retry_after(headers: httpx2.Headers) -> int:
    value = headers.get("Retry-After", "")
    if not (value.isascii() and value.isdigit()):
        return 0
    # By length first: int() refuses a very long number.
    return _MAX_RETRY_AFTER if len(value) > 3 else min(int(value), _MAX_RETRY_AFTER)


def _try_once(client: httpx2.Client, params: dict[str, str], start: int) -> FeedPage | _Retry:
    try:
        answer = base.get_capped(client, API_URL, params, _MAX_BYTES)
    except base.TooLarge:
        answer = None  # asking again would only download it again
    except httpx2.TransportError:
        return _Retry(_UNREACHABLE)
    except httpx2.DecodingError:
        return _Retry(_UNREADABLE)
    if answer is None:
        raise SourceError(_UNREADABLE)
    status = answer.status
    if status in (429, 503):
        return _Retry(_RATE_LIMITED, True, _retry_after(answer.headers))
    if 500 <= status < 600:
        message = f"arXiv returned HTTP {status}. Try again later."
        return _Retry(message, retry_after=_retry_after(answer.headers))
    if status == 400 and _refused(answer.body):
        raise SourceError(_NOT_ACCEPTED)
    if status != 200:
        raise SourceError(f"arXiv returned HTTP {status}.")
    try:
        page = parse_feed(answer.body)
    except _Unreadable:
        return _Retry(_UNREADABLE)
    if page.count == 0 and start < page.total:  # a known arXiv hiccup
        return _Retry(_UNREADABLE)
    return page


def _try_page(client: httpx2.Client, url: str) -> bytes | _Retry | None:
    """One full-text page: its bytes, or None if there is none to read."""
    try:
        answer = base.get_capped(client, url, {}, _MAX_PAGE_BYTES)
    except base.TooLarge:
        return None
    except httpx2.TransportError:
        return _Retry(_UNREACHABLE)
    except httpx2.DecodingError:
        return _Retry(_UNREADABLE)
    status = answer.status
    if status == 200:
        return answer.body
    if status in (404, 410) or 300 <= status < 400:
        return None
    if status == 403:  # never again: arXiv treats requests after a 403 as an attack
        raise SourceError(_FORBIDDEN)
    if status == 429 or 500 <= status < 600:
        limited = status in (429, 503)
        message = _RATE_LIMITED if limited else f"arXiv returned HTTP {status}. Try again later."
        return _Retry(message, limited, _retry_after(answer.headers))
    raise SourceError(f"arXiv returned HTTP {status}.")


def _retrying(rate_limited: bool, seconds: float) -> None:
    reason = "is rate-limiting" if rate_limited else "did not answer"
    _log.warning("arXiv %s; retrying in %d s", reason, seconds)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y%m%d%H%M")


def _submitted(first: datetime, last: datetime) -> str:
    return f"submittedDate:[{_stamp(first)} TO {_stamp(last)}]"


class ArxivSource:
    name: str = "arxiv"
    rate_limit_seconds: float = 3.0

    def __init__(
        self, *, http_client: httpx2.Client | None = None, limiter: RateLimiter | None = None
    ) -> None:
        self._client = http_client
        self._limiter = limiter or RateLimiter(
            default_db_path().parent / "arxiv-limit.db", self.rate_limit_seconds
        )

    def fetch_new(
        self, since: datetime, until: datetime, categories: Sequence[str]
    ) -> Iterator[Paper]:
        """Papers first submitted between since and until, oldest first."""
        if since.utcoffset() is None or until.utcoffset() is None:
            raise ValueError("since and until need a time zone")
        if since >= until:
            raise ValueError("since must be before until")
        if not categories or not all(is_category(name) for name in categories):
            raise ValueError("use arXiv category names such as cs.LG")
        first = since.astimezone(UTC).replace(second=0, microsecond=0)
        last = until.astimezone(UTC)
        if last.second or last.microsecond:
            last = last.replace(second=0, microsecond=0) + timedelta(minutes=1)
        wanted = " OR ".join(f"cat:{name}" for name in categories)
        query = f"({wanted}) AND {_submitted(first, last)}"
        yield from self._pages(query, "submittedDate", "ascending")

    def search(self, query: str, window: tuple[date, date], limit: int) -> Iterator[Paper]:
        """Papers with every word of the query, submitted in the window, best match first."""
        words = _WORD.findall(query)[:_SEARCH_WORDS]
        if not words:
            raise ValueError("the search has no words")
        if not 1 <= limit <= _SEARCH_LIMIT:
            raise ValueError(f"limit must be from 1 to {_SEARCH_LIMIT}")
        first = datetime.combine(window[0], time())
        last = datetime.combine(window[1] + timedelta(days=1), time())
        # The quotes keep words such as OR from acting as operators.
        terms = " AND ".join(f'all:"{word}"' for word in words)
        yield from self._pages(
            f"{terms} AND {_submitted(first, last)}", "relevance", "descending", limit
        )

    def by_ids(self, ids: Sequence[str]) -> Iterator[Paper]:
        """The latest version of each of these papers; an ID arXiv doesn't know gives none.

        The IDs must be as seed_id returns them: one bad ID can make arXiv refuse them all.
        """
        wanted = list(dict.fromkeys(ids))
        if any(seed_id(item) != item for item in wanted):
            raise ValueError("use arXiv IDs without a version, such as 2106.09685")
        if not wanted:
            return
        with self._open() as client:
            for first in range(0, len(wanted), _IDS_PER_REQUEST):
                batch = wanted[first : first + _IDS_PER_REQUEST]
                params = {
                    "id_list": ",".join(batch),
                    "start": "0",
                    "max_results": str(len(batch)),
                }
                page = self._request(client, params, 0)
                yield from (paper for paper in page.papers if paper.id in batch)

    def full_text(self, paper_id: str, version: int) -> FullText | None:
        """The text of one version from its HTML page, or None if there is none to read.

        The ID must be as seed_id returns it.
        """
        if seed_id(paper_id) != paper_id or not 1 <= version <= 9999:
            raise ValueError("use an arXiv ID such as 2106.09685 and its version number")
        with self._open() as client:
            body = self._page(client, f"{HTML_URL}{paper_id}v{version}")
        sections = () if body is None else parse_html(body)
        if not sections:
            return None
        return FullText(paper_id=paper_id, version=version, kind="html", sections=sections)

    def _page(self, client: httpx2.Client, url: str) -> bytes | None:
        """A full-text page, in up to 2 tries, each holding the limiter."""
        for last in (False, True):
            with self._limiter.slot():
                pause = _PAGE_PAUSE  # covers the 10 s wait; only Retry-After can add to it
                try:
                    result = _try_page(client, url)
                    if not isinstance(result, _Retry):
                        return result
                    pause = max(pause, result.retry_after)
                    if not last:
                        _retrying(result.rate_limited, pause)
                finally:  # also after a refusal
                    self._limiter.back_off(pause)
        raise SourceError(result.message)

    def _open(self) -> AbstractContextManager[httpx2.Client]:
        return base.make_client() if self._client is None else nullcontext(self._client)

    def _pages(
        self, query: str, sort_by: str, sort_order: str, limit: int | None = None
    ) -> Iterator[Paper]:
        with self._open() as client:
            start = 0
            while True:
                size = PAGE_SIZE if limit is None else min(PAGE_SIZE, limit - start)
                params = {
                    "search_query": query,
                    "start": str(start),
                    "max_results": str(size),
                    "sortBy": sort_by,
                    "sortOrder": sort_order,
                }
                page = self._request(client, params, start)
                if limit is None and page.total > MAX_RESULTS:
                    raise SourceError(_TOO_MANY)
                yield from page.papers if limit is None else page.papers[: limit - start]
                start += page.count
                if start >= page.total or (limit is not None and start >= limit):
                    return

    def _request(self, client: httpx2.Client, params: dict[str, str], start: int) -> FeedPage:
        """One page, in up to 4 tries, each holding the limiter."""
        waits = iter(_WAITS)
        while True:
            with self._limiter.slot():
                result = _try_once(client, params, start)
                if isinstance(result, FeedPage):
                    return result
                wait = next(waits, None)
                if wait is None:
                    if result.retry_after > 0:  # the next command waits too
                        self._limiter.back_off(result.retry_after)
                    break
                # The limiter does the waiting, so other processes wait too.
                seconds = max(wait, result.retry_after)
                self._limiter.back_off(seconds)
                _retrying(result.rate_limited, seconds)
        raise SourceError(result.message)
