"""sources/arxiv.py: queries, paging, parsing and retries. Recorded or hand-written feeds only."""

import logging
import unicodedata
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

import httpx2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from delta_radar.sources import arxiv, base
from delta_radar.sources.arxiv import ArxivSource, parse_feed, seed_id, split_id
from delta_radar.sources.arxiv_html import parse_html
from delta_radar.sources.base import FullText, Source, SourceError, load_source
from delta_radar.sources.limiter import RateLimiter

FIXTURES = Path(__file__).parent / "fixtures" / "arxiv"
SINCE = datetime(2026, 12, 8, tzinfo=UTC)
UNTIL = datetime(2026, 12, 9, tzinfo=UTC)

NOT_ACCEPTED = "arXiv did not accept the request."
UNREADABLE = "arXiv sent an answer delta-radar could not read. Try again later."
RATE_LIMITED = "arXiv is rate-limiting. Wait a few minutes and run the command again."
UNREACHABLE = "Could not reach arXiv. Check your connection and run the command again."
TOO_MANY = "That is too many papers for one arXiv request. Use fewer days or categories."


def recorded(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def entry(
    number: int = 1,
    *,
    title: str = "A title",
    summary: str = "An abstract.",
    published: str = "2026-12-08T10:00:00Z",
    categories: tuple[str, ...] = ("cs.LG",),
    primary: str = "cs.LG",
    comment: str = "",
) -> str:
    tags = "".join(f'<category term="{term}"/>' for term in categories)
    return (
        f"<entry><id>http://arxiv.org/abs/2612.{number:05d}v1</id>"
        f"<title>{escape(title)}</title><summary>{escape(summary)}</summary>"
        f"<published>{published}</published>{tags}"
        f"<arxiv:comment>{escape(comment)}</arxiv:comment>"
        f'<arxiv:primary_category term="{primary}"/>'
        "<author><name>Ada Lovelace</name></author></entry>"
    )


def feed(*entries: str, total: int | str | None = None) -> bytes:
    total = len(entries) if total is None else total
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">'
        f"<opensearch:totalResults>{total}</opensearch:totalResults>"
        f"{''.join(entries)}</feed>"
    ).encode()


def ok(content: bytes) -> httpx2.Response:
    return httpx2.Response(200, content=content)


class Server:
    """Gives the answers in order; the last one repeats."""

    def __init__(self, *answers: httpx2.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class SpyLimiter(RateLimiter):
    def __init__(self) -> None:
        super().__init__(Path("unused"), 3.0)
        self.slots = 0
        self.inside = False
        self.back_offs: list[float] = []

    @contextmanager
    def slot(self):
        assert not self.inside
        self.slots += 1
        self.inside = True
        try:
            yield
        finally:
            self.inside = False

    def back_off(self, seconds: float) -> None:
        assert self.inside
        self.back_offs.append(seconds)


def source(server: Callable[[httpx2.Request], httpx2.Response], limiter: RateLimiter | None = None):
    client = httpx2.Client(transport=httpx2.MockTransport(server), follow_redirects=True)
    return ArxivSource(http_client=client, limiter=limiter or SpyLimiter())


def fetch(src: ArxivSource):
    return list(src.fetch_new(SINCE, UNTIL, ["cs.IR"]))


# --- split_id ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2512.01234", ("2512.01234", None)),
        ("2512.01234v2", ("2512.01234", 2)),
        ("0704.0001v10", ("0704.0001", 10)),
        ("2512.01234v9999", ("2512.01234", 9999)),
        ("hep-th/9901001v3", ("hep-th/9901001", 3)),
        ("math.GT/0309136", ("math.GT/0309136", None)),
        ("arXiv:2512.01234v2", ("2512.01234", 2)),
        ("http://arxiv.org/abs/hep-th/9901001v3", ("hep-th/9901001", 3)),
        ("https://www.arxiv.org/pdf/2512.01234", ("2512.01234", None)),
        ("https://export.arxiv.org/abs/2512.01234v1", ("2512.01234", 1)),
    ],
)
def test_split_id_accepts(text, expected):
    assert split_id(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "2512.012",
        "2512.01234v0",
        "2512.01234v10000",
        "hep-th/9901001v10000",
        "2512.01234v",
        "2512.01234 ",
        "2512.01234\n",
        "x2512.01234",
        "hep-th/990100",
        "math.gt/0309136",
        "\u0662\u0665\u0661\u0662.\u0660\u0661\u0662\u0663\u0664",
        "https://evilarxiv.org/abs/2512.01234",
        "https://arxiv.org.evil.example/abs/2512.01234",
        "https://arxiv.org/list/2512.01234",
        "2512.01234v" + "9" * 5000,
    ],
)
def test_split_id_refuses(text):
    assert split_id(text) is None


new_ids = st.from_regex(r"[0-9]{4}\.[0-9]{4,5}", fullmatch=True)
old_ids = st.from_regex(r"[a-z]+(-[a-z]+)?(\.[A-Z]{2})?/[0-9]{7}", fullmatch=True)
prefixes = st.sampled_from(["", "arXiv:", "http://arxiv.org/abs/", "https://export.arxiv.org/pdf/"])


@given(prefixes, new_ids | old_ids, st.none() | st.integers(min_value=1, max_value=9999))
def test_split_id_round_trip(prefix, paper_id, version):
    suffix = "" if version is None else f"v{version}"
    assert split_id(f"{prefix}{paper_id}{suffix}") == (paper_id, version)


@given(st.text())
def test_split_id_never_raises(text):
    found = split_id(text)
    assert found is None or found[0] in text


# --- parse_feed ---

# --- seed_id ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2106.09685", "2106.09685"),
        ("arXiv:2106.09685v3", "2106.09685"),
        ("https://arxiv.org/abs/2106.09685v2", "2106.09685"),
        ("0704.0001", "0704.0001"),
        ("2412.12345", "2412.12345"),
        ("hep-th/9901001", "hep-th/9901001"),
        ("math.GT/0309136", "math/0309136"),  # arXiv answers without the subject class
        ("math/0309136", "math/0309136"),
        ("0704.00001", None),  # four digits until 1412
        ("0703.0001", None),  # the new scheme started in 0704
        ("0601.0001", None),
        ("1412.1234", "1412.1234"),
        ("1412.12345", None),
        ("1501.00001", "1501.00001"),
        ("1501.0001", None),  # five digits from 1501
        ("cs/0512001v1", "cs/0512001"),
        ("supr-con/9609004", "supr-con/9609004"),
        ("2100.09685", None),
        ("2113.09685", None),
        ("hep-th/9913001", None),
        ("hep-th/9900001", None),
        ("src/1234567", None),
        ("src.GT/0309136", None),
        ("not an id", None),
        ("", None),
    ],
)
def test_seed_id(text, expected):
    assert seed_id(text) == expected


def test_every_archive_is_known():
    names = (
        "astro-ph cond-mat cs gr-qc hep-ex hep-lat hep-ph hep-th math math-ph nlin nucl-ex "
        "nucl-th physics q-bio quant-ph acc-phys adap-org alg-geom ao-sci atom-ph bayes-an "
        "chao-dyn chem-ph cmp-lg comp-gas dg-ga funct-an mtrl-th patt-sol plasm-ph q-alg "
        "solv-int supr-con"
    )
    for name in names.split():
        assert seed_id(f"{name}/9901001") == f"{name}/9901001"


def numbered(yymm: str, digits: int) -> st.SearchStrategy[str]:
    return st.from_regex(rf"({yymm})\.[0-9]{{{digits}}}", fullmatch=True)


FOUR_DIGITS = r"07(0[4-9]|1[0-2])|(0[89]|1[0-4])(0[1-9]|1[0-2])"  # 0704 to 1412
FIVE_DIGITS = r"(1[5-9]|2[0-9])(0[1-9]|1[0-2])"  # from 1501
TOO_EARLY = r"0[0-6](0[1-9]|1[0-2])|070[1-3]"


@given(numbered(FOUR_DIGITS, 4) | numbered(FIVE_DIGITS, 5))
def test_seed_id_accepts_every_possible_new_id(paper):
    assert seed_id(paper) == paper


@given(
    numbered(FOUR_DIGITS, 5)
    | numbered(FIVE_DIGITS, 4)
    | numbered(TOO_EARLY, 4)
    | numbered(TOO_EARLY, 5)
)
def test_seed_id_refuses_every_impossible_new_id(paper):
    assert seed_id(paper) is None


@given(st.text(max_size=60))
def test_seed_id_gives_only_what_it_accepts_again(text):
    found = seed_id(text)
    assert found is None or seed_id(found) == found


def test_recorded_ids():
    page = parse_feed(recorded("ids.xml"))
    assert (page.total, page.count) == (3, 3)
    papers = {paper.id: paper for paper in page.papers}
    assert set(papers) == {"1706.03762", "2106.09685", "hep-th/9901001"}
    lora = papers["2106.09685"]
    assert lora.version == 2
    assert lora.source == "arxiv"
    assert lora.title == "LoRA: Low-Rank Adaptation of Large Language Models"
    assert lora.authors[0] == "Edward J. Hu"
    assert len(lora.authors) == 8
    assert lora.categories == ("cs.CL", "cs.AI", "cs.LG")
    assert lora.published == datetime(2021, 6, 17, 17, 37, 18, tzinfo=UTC)
    assert lora.code_url == "https://github.com/microsoft/LoRA"
    assert papers["hep-th/9901001"].code_url is None
    assert papers["hep-th/9901001"].categories == ("hep-th",)
    assert papers["hep-th/9901001"].abstract.startswith("We explicitly")


def test_recorded_comment_and_journal_reference():
    papers = {paper.id: paper for paper in parse_feed(recorded("ids.xml")).papers}
    string = papers["hep-th/9901001"]
    assert string.comment == "13 pages + 4 eps figures, PTPTeX, typographical errors corrected"
    assert string.journal_ref == "Prog.Theor.Phys.101:1155-1164,1999"
    assert papers["1706.03762"].comment == "15 pages, 5 figures"
    assert papers["1706.03762"].journal_ref == ""


def test_recorded_day():
    page = parse_feed(recorded("day.xml"))
    assert (page.total, page.count, len(page.papers)) == (19, 5, 5)


def test_recorded_empty_feed_gives_no_papers_and_no_retry():
    server = Server(ok(recorded("empty.xml")))
    assert fetch(source(server)) == []
    assert len(server.requests) == 1


@pytest.mark.parametrize("status", [200, 400])
def test_recorded_error_entry_is_refused_after_one_request(status, caplog):
    server = Server(httpx2.Response(status, content=recorded("error.xml")))
    with pytest.raises(SourceError) as raised:
        fetch(source(server))
    assert str(raised.value) == NOT_ACCEPTED
    assert raised.value.__context__ is None
    assert len(server.requests) == 1
    assert not caplog.records


def test_categories_primary_first_without_acm_or_msc_codes():
    content = feed(entry(categories=("cs.AI", "I.2.7", "68T50", "cs.CL"), primary="cs.CL"))
    assert parse_feed(content).papers[0].categories == ("cs.CL", "cs.AI")


def test_the_code_link_in_the_comment_wins_over_the_abstract():
    content = feed(entry(summary="At github.com/a/abstract.", comment="github.com/a/comment"))
    assert parse_feed(content).papers[0].code_url == "https://github.com/a/comment"


def test_text_is_cleaned_and_markup_is_left_alone():
    summary = "For a < b we use <b> tags & <script>x</script> &amp; more."
    content = feed(entry(title="Two\n  lines\u202e here", summary=summary))
    paper = parse_feed(content).papers[0]
    assert paper.title == "Two lines here"
    assert paper.abstract == summary


@pytest.mark.parametrize("code", range(0x7F, 0xA0))
def test_no_control_character_gets_through(code):
    # feedparser reads some C1 controls as the printable cp1252 character; the rest are dropped.
    page = parse_feed(feed(entry(title=f"a{chr(code)}31m b")))
    for paper in page.papers:
        assert not any(unicodedata.category(char) == "Cc" for char in paper.title)


def test_an_escape_code_is_never_accepted():
    # ESC is not legal XML, so the whole answer is unreadable.
    with pytest.raises(arxiv._Unreadable):
        parse_feed(feed(entry(title="a\x1b[31m b")))


@pytest.mark.parametrize(
    "broken",
    [
        entry(2, published="not a date"),
        entry(2, published="2026-12-08T10:00:00"),
        entry(2, title=""),
        entry(2).replace("http://arxiv.org/abs/2612.00002v1", "http://example.org/2"),
        entry(2).replace("<published>2026-12-08T10:00:00Z</published>", ""),
    ],
)
def test_one_broken_entry_does_not_lose_the_page(broken, caplog):
    page = parse_feed(feed(entry(1), broken, entry(3)))
    assert page.count == 3
    assert [paper.id for paper in page.papers] == ["2612.00001", "2612.00003"]
    assert [r.getMessage() for r in caplog.records] == [
        "Skipped 1 paper from arXiv that could not be read."
    ]


def test_skipped_entries_are_counted_once_per_page(caplog):
    parse_feed(feed(entry(1, title=""), entry(2, title="")))
    assert [r.getMessage() for r in caplog.records] == [
        "Skipped 2 papers from arXiv that could not be read."
    ]


def test_content_is_never_opened_as_a_path_or_url(tmp_path):
    saved = tmp_path / "feed.xml"
    saved.write_bytes(feed(entry()))
    with pytest.raises(arxiv._Unreadable):
        parse_feed(str(saved).encode())


def encoded(name: str) -> bytes:
    return feed(entry()).replace(b'encoding="UTF-8"', f'encoding="{name}"'.encode())


def corrupted(position: int, junk: bytes) -> bytes:
    content = recorded("day.xml")
    return content[:position] + junk + content[position + len(junk) :]


BAD_CONTENT = {
    "huge character reference": feed(entry()).replace(b"A title", b"&#99999999999;"),
    "total with an attribute": feed(entry()).replace(
        b"<opensearch:totalResults>", b'<opensearch:totalResults a="1">'
    ),
    "total of 5000 digits": feed(entry(), total="1" * 5000),
    "encoding undefined": encoded("undefined"),
    "encoding with a NUL byte": encoded("utf\x00-8"),
    "corrupted start, marked section": corrupted(0, b"<![x"),
    "corrupted start, declaration": corrupted(40, b"<!\x00["),
}


@pytest.mark.parametrize("content", BAD_CONTENT.values(), ids=BAD_CONTENT)
def test_bad_content_is_unreadable(content):
    with pytest.raises(arxiv._Unreadable):
        parse_feed(content)


@pytest.mark.parametrize("content", BAD_CONTENT.values(), ids=BAD_CONTENT)
def test_a_bad_400_body_is_a_plain_http_error(content):
    server = Server(httpx2.Response(400, content=content))
    with pytest.raises(SourceError) as raised:
        fetch(source(server))
    assert str(raised.value) == "arXiv returned HTTP 400."


FRAGMENTS = st.sampled_from(
    [
        b"&#99999999999;",
        b"<![",
        b"<!",
        b"<?xml",
        b' a="1"',
        b'encoding="undefined"',
        b"\x00",
        b"\xff\xfe",
        b"9" * 5000,
        b"<",
        b">",
        b'"',
        b"&",
    ]
)
EDITS = st.lists(
    st.tuples(
        st.integers(min_value=0, max_value=200) | st.integers(min_value=0, max_value=100_000),
        st.integers(min_value=0, max_value=50),
        FRAGMENTS | st.binary(max_size=12),
    ),
    min_size=1,
    max_size=5,
)


@pytest.mark.slow
@settings(max_examples=300, deadline=None)
@given(st.sampled_from(["day.xml", "empty.xml", "error.xml", "ids.xml"]), EDITS)
def test_mutated_feeds_only_give_a_page_or_a_known_error(name, edits):
    content = recorded(name)
    for position, removed, added in edits:
        position %= len(content) + 1
        content = content[:position] + added + content[position + removed :]
    try:
        page = parse_feed(content)
    except (arxiv._Unreadable, SourceError):
        return
    assert isinstance(page, arxiv.FeedPage)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html><body>503</body></html>",
        recorded("day.xml")[:2000],
        feed(entry(), total="many"),
        feed(entry(), total="-1"),
    ],
)
def test_unreadable_content(content):
    with pytest.raises(arxiv._Unreadable):
        parse_feed(content)


# --- queries and paging ---


def test_fetch_new_query():
    server = Server(ok(feed()))
    zone = timezone(timedelta(hours=5, minutes=30))
    since = datetime(2026, 12, 8, 5, 30, 59, tzinfo=zone)
    until = datetime(2026, 12, 9, 0, 0, 1, tzinfo=UTC)
    list(source(server).fetch_new(since, until, ["cs.LG", "cs.CL"]))
    url = server.requests[0].url
    assert str(url).startswith("https://export.arxiv.org/api/query?")
    assert dict(url.params) == {
        "search_query": "(cat:cs.LG OR cat:cs.CL) AND submittedDate:[202612080000 TO 202612090001]",
        "start": "0",
        "max_results": "1000",
        "sortBy": "submittedDate",
        "sortOrder": "ascending",
    }


@pytest.mark.parametrize(
    ("since", "until", "categories"),
    [
        (SINCE.replace(tzinfo=None), UNTIL, ["cs.IR"]),
        (SINCE, UNTIL.replace(tzinfo=None), ["cs.IR"]),
        (UNTIL, SINCE, ["cs.IR"]),
        (SINCE, SINCE, ["cs.IR"]),
        (SINCE, UNTIL, ["cs.IR OR all:x"]),
        (SINCE, UNTIL, []),
    ],
)
def test_fetch_new_refuses(since, until, categories):
    server = Server(ok(feed()))
    with pytest.raises(ValueError):  # noqa: PT011
        list(source(server).fetch_new(since, until, categories))
    assert not server.requests


def test_search_query():
    server = Server(ok(feed()))
    query = 'graph-based "RAG" OR (all:x) snake_case'
    list(source(server).search(query, (date(2026, 1, 1), date(2026, 1, 31)), 20))
    assert dict(server.requests[0].url.params) == {
        "search_query": 'all:"graph-based" AND all:"RAG" AND all:"OR" AND all:"all" AND all:"x"'
        ' AND all:"snake" AND all:"case" AND submittedDate:[202601010000 TO 202602010000]',
        "start": "0",
        "max_results": "20",
        "sortBy": "relevance",
        "sortOrder": "descending",
    }


def test_search_uses_at_most_12_words():
    server = Server(ok(feed()))
    query = " ".join(f"w{n}" for n in range(20))
    list(source(server).search(query, (date(2026, 1, 1), date(2026, 1, 1)), 1))
    assert server.requests[0].url.params["search_query"].count('all:"') == 12


@pytest.mark.parametrize(("query", "limit"), [('"?! _ -', 10), ("rag", 0), ("rag", 201)])
def test_search_refuses(query, limit):
    server = Server(ok(feed()))
    with pytest.raises(ValueError):  # noqa: PT011
        list(source(server).search(query, (date(2026, 1, 1), date(2026, 1, 2)), limit))
    assert not server.requests


def test_two_pages_and_start_counts_skipped_entries():
    server = Server(
        ok(feed(entry(1), entry(2, title=""), total=3)),
        ok(feed(entry(3), total=3)),
    )
    limiter = SpyLimiter()
    papers = fetch(source(server, limiter))
    assert [paper.id for paper in papers] == ["2612.00001", "2612.00003"]
    assert [request.url.params["start"] for request in server.requests] == ["0", "2"]
    assert limiter.slots == 2


def test_search_stops_at_limit():
    server = Server(ok(feed(entry(1), entry(2), total=50)))
    window = (date(2026, 1, 1), date(2026, 1, 2))
    assert len(list(source(server).search("rag", window, 2))) == 2
    assert len(server.requests) == 1


@pytest.mark.parametrize("limit", [1, 3])
def test_search_never_yields_more_than_its_limit(limit):
    server = Server(
        ok(feed(entry(1), entry(2), total=50)), ok(feed(*map(entry, range(3, 9)), total=50))
    )
    window = (date(2026, 1, 1), date(2026, 1, 2))
    assert len(list(source(server).search("rag", window, limit))) == limit


def test_too_many_results():
    server = Server(ok(feed(entry(), total=30_001)))
    with pytest.raises(SourceError) as raised:
        fetch(source(server))
    assert str(raised.value) == TOO_MANY
    assert len(server.requests) == 1


def test_search_stops_at_its_limit_however_large_the_total():
    server = Server(ok(feed(entry(1), entry(2), total=30_001)))
    window = (date(2026, 1, 1), date(2026, 1, 2))
    assert len(list(source(server).search("rag", window, 2))) == 2
    assert len(server.requests) == 1


def test_empty_page_then_a_good_one(caplog):
    server = Server(ok(feed(total=1)), ok(feed(entry())))
    limiter = SpyLimiter()
    assert len(fetch(source(server, limiter))) == 1
    assert limiter.slots == 2
    assert limiter.back_offs == [10]
    assert [r.getMessage() for r in caplog.records] == ["arXiv did not answer; retrying in 10 s"]


# --- one request ---

LIMITED = "arXiv is rate-limiting; retrying in {} s"
SILENT = "arXiv did not answer; retrying in {} s"


@pytest.mark.parametrize(
    ("answer", "warning", "message"),
    [
        (ok(b"<html>oops"), SILENT, UNREADABLE),
        (ok(feed(total=5)), SILENT, UNREADABLE),
        (httpx2.Response(429), LIMITED, RATE_LIMITED),
        (httpx2.Response(503), LIMITED, RATE_LIMITED),
        (httpx2.Response(500), SILENT, "arXiv returned HTTP 500. Try again later."),
        (httpx2.Response(502), SILENT, "arXiv returned HTTP 502. Try again later."),
        (httpx2.ConnectError("secret /path"), SILENT, UNREACHABLE),
        (httpx2.ReadTimeout("secret /path"), SILENT, UNREACHABLE),
        (httpx2.DecodingError("secret /path"), SILENT, UNREADABLE),
    ],
)
def test_retried_answers(answer, warning, message, caplog):
    caplog.set_level(logging.WARNING)
    server = Server(answer)
    limiter = SpyLimiter()
    with pytest.raises(SourceError) as raised:
        fetch(source(server, limiter))
    assert str(raised.value) == message
    assert raised.value.__context__ is None
    assert len(server.requests) == limiter.slots == 4
    assert limiter.back_offs == [10, 30, 60]
    assert [r.getMessage() for r in caplog.records] == [warning.format(s) for s in (10, 30, 60)]


@pytest.mark.parametrize(
    ("status", "content"),
    [(301, b""), (404, b""), (400, b""), (400, feed()), (403, recorded("error.xml"))],
)
def test_other_answers_stop_at_once(status, content):
    headers = {"Location": "https://example.org/"}
    server = Server(httpx2.Response(status, content=content, headers=headers))
    with pytest.raises(SourceError) as raised:
        fetch(source(server))
    assert str(raised.value) == f"arXiv returned HTTP {status}."
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("retry_after", "waits"),
    [
        ("45", [45, 45, 60, 45]),
        ("9999", [120, 120, 120, 120]),
        ("9" * 5000, [120, 120, 120, 120]),
        ("1", [10, 30, 60, 1]),
        ("Wed, 21 Oct 2026 07:28:00 GMT", [10, 30, 60]),
        ("-5", [10, 30, 60]),
    ],
)
def test_retry_after(retry_after, waits):
    server = Server(httpx2.Response(429, headers={"Retry-After": retry_after}))
    limiter = SpyLimiter()
    with pytest.raises(SourceError):
        fetch(source(server, limiter))
    assert limiter.back_offs == waits


# --- wiring ---


def test_it_is_a_source_and_built_in():
    assert isinstance(ArxivSource(), Source)
    assert isinstance(load_source("arxiv"), ArxivSource)


def test_defaults(monkeypatch, tmp_path):
    """One client per query, closed at the end, and the limiter file next to the database."""
    server = Server(ok(feed(entry(1), total=2)), ok(feed(entry(2), total=2)))
    clients: list[httpx2.Client] = []

    def make_client() -> httpx2.Client:
        clients.append(httpx2.Client(transport=httpx2.MockTransport(server)))
        return clients[-1]

    monkeypatch.setattr(base, "make_client", make_client)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    assert len(fetch(ArxivSource())) == 2
    assert len(clients) == 1
    assert clients[0].is_closed
    assert (tmp_path / ".cache/delta/arxiv-limit.db").is_file()


# --- size limit and the last Retry-After ---


def test_an_answer_over_the_size_limit_is_unreadable_and_not_retried(monkeypatch):
    body = feed(entry())
    monkeypatch.setattr(arxiv, "_MAX_BYTES", len(body) - 1)
    server, limiter = Server(ok(body)), SpyLimiter()

    with pytest.raises(SourceError) as raised:
        fetch(source(server, limiter))

    assert str(raised.value) == UNREADABLE
    assert raised.value.__context__ is None
    assert len(server.requests) == 1
    assert limiter.back_offs == []


def test_an_answer_of_exactly_the_size_limit_is_read(monkeypatch):
    body = feed(entry())
    monkeypatch.setattr(arxiv, "_MAX_BYTES", len(body))

    assert len(fetch(source(Server(ok(body))))) == 1


def test_the_last_retry_after_makes_the_next_command_wait(tmp_path):
    now = [1000.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    def limiter() -> RateLimiter:
        return RateLimiter(tmp_path / "limit.db", 3.0, clock=lambda: now[0], sleep=sleep)

    server = Server(httpx2.Response(429, headers={"Retry-After": "90"}))
    with pytest.raises(SourceError):
        fetch(source(server, limiter()))
    slept.clear()

    with limiter().slot():
        pass

    assert slept == [90]


# --- by_ids ---


def test_by_ids_query():
    server = Server(ok(recorded("ids.xml")))
    limiter = SpyLimiter()
    wanted = ["2106.09685", "hep-th/9901001", "1706.03762", "2106.09685"]

    papers = list(source(server, limiter).by_ids(wanted))

    assert {paper.id for paper in papers} == set(wanted)
    assert dict(server.requests[0].url.params) == {
        "id_list": "2106.09685,hep-th/9901001,1706.03762",
        "start": "0",
        "max_results": "3",
    }
    assert str(server.requests[0].url).startswith("https://export.arxiv.org/api/query?")
    assert limiter.slots == 1


def test_recorded_answer_leaves_out_an_id_that_does_not_exist():
    server = Server(ok(recorded("missing.xml")))
    papers = list(source(server).by_ids(["2106.09685", "2106.99999"]))
    assert [paper.id for paper in papers] == ["2106.09685"]
    assert len(server.requests) == 1


def test_101_ids_make_two_requests():
    server = Server(ok(feed()))
    assert list(source(server).by_ids([f"2612.{n:05d}" for n in range(101)])) == []
    assert [request.url.params["max_results"] for request in server.requests] == ["100", "1"]
    assert server.requests[1].url.params["id_list"] == "2612.00100"


def test_a_paper_that_was_not_asked_for_is_dropped():
    server = Server(ok(feed(entry(1), entry(2))))
    assert [p.id for p in source(server).by_ids(["2612.00002"])] == ["2612.00002"]


def test_no_ids_send_nothing():
    server = Server(ok(feed()))
    assert list(source(server).by_ids([])) == []
    assert not server.requests


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "2106.09685v2",
        "arXiv:2106.09685",
        "2113.09685",
        "2106.9685",
        "math.GT/0309136",
        "2106.09685,1706.03762",
        "x y",
    ],
)
def test_by_ids_refuses(bad):
    server = Server(ok(feed()))
    with pytest.raises(ValueError):  # noqa: PT011
        list(source(server).by_ids(["1706.03762", bad]))
    assert not server.requests


# --- full_text ---

PAGE = (FIXTURES / "paper.html").read_bytes()
NO_TEXT = "arXiv refused to give the full text (HTTP 403). Try again much later."


def page(server: Callable[[httpx2.Request], httpx2.Response], limiter: RateLimiter | None = None):
    return source(server, limiter).full_text("2612.47105", 1)


def test_full_text_of_a_good_page_takes_one_request():
    server, limiter = Server(ok(PAGE)), SpyLimiter()

    found = page(server, limiter)

    assert found == FullText(
        paper_id="2612.47105", version=1, kind="html", sections=parse_html(PAGE)
    )
    assert [str(r.url) for r in server.requests] == ["https://arxiv.org/html/2612.47105v1"]
    assert (limiter.slots, limiter.back_offs) == (1, [15])


def test_full_text_of_an_old_id_and_another_version():
    server = Server(ok(PAGE))
    found = source(server).full_text("hep-th/9901001", 3)
    assert found
    assert (found.paper_id, found.version) == ("hep-th/9901001", 3)
    assert str(server.requests[0].url) == "https://arxiv.org/html/hep-th/9901001v3"


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(404),
        httpx2.Response(410),
        httpx2.Response(301, headers={"Location": "https://arxiv.org/abs/2612.47105"}),
        httpx2.Response(302, headers={"Location": "https://example.org/"}),
        ok(b"<html><body>No HTML for this paper.</body></html>"),
    ],
)
def test_full_text_that_is_not_there(answer):
    server, limiter = Server(answer), SpyLimiter()
    assert page(server, limiter) is None
    assert len(server.requests) == 1
    assert limiter.back_offs == [15]


def test_a_full_text_page_over_the_size_limit_is_none(monkeypatch):
    monkeypatch.setattr(arxiv, "_MAX_PAGE_BYTES", len(PAGE) - 1)
    server, limiter = Server(ok(PAGE)), SpyLimiter()
    assert page(server, limiter) is None
    assert len(server.requests) == 1
    assert limiter.back_offs == [15]


@pytest.mark.parametrize("status", [403, 400])
def test_full_text_stops_at_once(status):
    server, limiter = Server(httpx2.Response(status, content=b"secret /path")), SpyLimiter()
    with pytest.raises(SourceError) as raised:
        page(server, limiter)
    expected = NO_TEXT if status == 403 else f"arXiv returned HTTP {status}."
    assert str(raised.value) == expected
    assert raised.value.__context__ is None
    assert len(server.requests) == 1
    assert limiter.back_offs == [15]


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx2.Response(429), RATE_LIMITED),
        (httpx2.Response(503), RATE_LIMITED),
        (httpx2.Response(500), "arXiv returned HTTP 500. Try again later."),
        (httpx2.ConnectError("secret /path"), UNREACHABLE),
        (httpx2.ReadTimeout("secret /path"), UNREACHABLE),
        (httpx2.DecodingError("secret /path"), UNREADABLE),
    ],
)
def test_full_text_tries_once_more(answer, message):
    server, limiter = Server(answer), SpyLimiter()
    with pytest.raises(SourceError) as raised:
        page(server, limiter)
    assert str(raised.value) == message
    assert raised.value.__context__ is None
    assert len(server.requests) == limiter.slots == 2
    assert limiter.back_offs == [15, 15]


def test_full_text_second_try_can_succeed():
    server = Server(httpx2.Response(502), ok(PAGE))
    assert page(server)
    assert len(server.requests) == 2


@pytest.mark.parametrize(("retry_after", "wait"), [("45", 45), ("9999", 120), ("1", 15)])
def test_full_text_keeps_retry_after(retry_after, wait):
    server = Server(httpx2.Response(429, headers={"Retry-After": retry_after}))
    limiter = SpyLimiter()
    with pytest.raises(SourceError):
        page(server, limiter)
    assert limiter.back_offs == [wait, wait]


def test_the_pause_is_15_s_after_full_text_and_3_s_after_the_api(tmp_path):
    now = [1000.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(tmp_path / "limit.db", 3.0, clock=lambda: now[0], sleep=sleep)
    server = Server(ok(PAGE), ok(feed()), ok(feed()))
    src = source(server, limiter)

    src.full_text("2612.47105", 1)
    fetch(src)
    fetch(src)

    assert slept == [0, 15, 3]


@pytest.mark.parametrize(
    ("paper_id", "version"),
    [
        ("2612.47105v1", 1),
        ("arXiv:2612.47105", 1),
        ("math.GT/0309136", 1),
        ("2612.47105/../../abs", 1),
        ("2612.47105?x=1", 1),
        ("", 1),
        ("2612.47105", 0),
        ("2612.47105", -1),
        ("2612.47105", 10_000),
    ],
)
def test_full_text_refuses(paper_id, version):
    server = Server(ok(PAGE))
    with pytest.raises(ValueError):  # noqa: PT011
        source(server).full_text(paper_id, version)
    assert not server.requests
