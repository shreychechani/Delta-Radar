"""sources/base.py: paper model, plugin protocol, registry."""

import gzip
import sys
import types
import unicodedata
from datetime import UTC, datetime
from importlib.metadata import EntryPoint
from typing import Any

import httpx2
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import TypeAdapter, ValidationError

from delta_radar import __version__
from delta_radar.sources import base
from delta_radar.sources.base import (
    Paper,
    PaperSignal,
    Source,
    SourceError,
    TooLarge,
    clean_text,
    find_code_url,
    get_capped,
    load_source,
    make_client,
)

# Every code point, surrogates included, with the troublesome ones drawn often.
any_text = st.text(
    st.one_of(
        st.characters(exclude_categories=()),
        st.sampled_from(" \t\n\r\x00\x1b\x1c\x85\xa0\u200b\u202e\ufeff\ud800a"),
    )
)


@given(any_text)
def test_clean_text_leaves_nothing_to_clean(text):
    cleaned = clean_text(text)
    assert clean_text(cleaned) == cleaned
    assert not any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in cleaned)
    assert "  " not in cleaned
    assert cleaned == cleaned.strip()


@given(
    st.lists(st.text("abc<>.", min_size=1), min_size=1), st.sampled_from([" ", "\n", " \t\r\n "])
)
def test_clean_text_keeps_the_words(words, gap):
    assert clean_text(gap + gap.join(words) + gap) == " ".join(words)


def test_clean_text_leaves_one_space_around_a_dropped_character():
    assert clean_text("a \u200b b") == "a b"


def test_clean_text_removes_escape_codes_and_direction_marks():
    assert clean_text("a\x1b[31mred\u202e b\u200b\nc") == "a[31mred b c"


def paper(**changes: object) -> Paper:
    fields: dict[str, object] = {
        "id": "2106.09685",
        "source": "arxiv",
        "title": "A title",
        "abstract": "An abstract",
        "published": datetime(2026, 1, 2, tzinfo=UTC),
    }
    return Paper.model_validate(fields | changes)


def test_paper_defaults():
    made = paper()
    assert (made.version, made.authors, made.categories, made.code_url) == (1, (), (), None)


@pytest.mark.parametrize("field", ["comment", "journal_ref"])
def test_a_long_note_is_cleaned_then_cut_and_never_rejects_the_paper(field):
    fields: dict[str, Any] = {"id": "2603.00001", "source": "arxiv", "title": "T", "abstract": "A"}
    fields["published"] = datetime(2026, 3, 9, tzinfo=UTC)
    assert getattr(Paper(**fields), field) == ""
    note = "  Accepted\n at\x07 NeurIPS " + "x" * 5_000

    paper = Paper.model_validate(fields | {field: note})

    assert getattr(paper, field) == ("Accepted at NeurIPS " + "x" * 5_000)[:500]


def test_paper_text_is_cleaned_and_empty_authors_dropped():
    made = paper(title=" A\n title ", abstract="x\x00 y", authors=["  Ada\tL ", " ", "\u200b"])
    assert (made.title, made.abstract, made.authors) == ("A title", "x y", ("Ada L",))


def test_paper_surrogates_are_removed():
    made = paper(title="a\ud800", authors=["b\udfff"])
    assert (made.title, made.authors) == ("a", ("b",))


def test_paper_source_and_categories_are_cleaned():
    made = paper(source=" ar\x1bxiv\n", categories=["cs.LG\x00", " ", "\u200b", " stat.ML "])
    assert (made.source, made.categories) == ("arxiv", ("cs.LG", "stat.ML"))


@pytest.mark.parametrize(
    "bad",
    [{"id": "DRADARCANARY x"}, {"title": "DRADARCANARY" * 100}, {"DRADARCANARY_field": 1}],
)
def test_paper_errors_hide_the_input(bad):
    with pytest.raises(ValidationError) as info:
        paper(**bad)
    assert "input_value" not in str(info.value)


def test_paper_signal_errors_hide_the_input():
    with pytest.raises(ValidationError) as info:
        PaperSignal.model_validate({"paper_id": "DRADARCANARY x", "upvotes": 1})
    assert "DRADARCANARY" not in str(info.value)


@pytest.mark.parametrize(("field", "limit"), [("title", 1_000), ("abstract", 20_000)])
def test_text_limits_apply_to_the_cleaned_text(field, limit):
    assert len(getattr(paper(**{field: "  " + "x" * limit + "\x00 "}), field)) == limit
    for bad in ["x" * (limit + 1), "", " \n\x1b", 5]:
        with pytest.raises(ValidationError):
            paper(**{field: bad})


@pytest.mark.parametrize("paper_id", ["2106.09685", "hep-th/9901001", "10.1101:x_y", "a" * 100])
def test_good_paper_ids(paper_id):
    assert paper(id=paper_id).id == paper_id


@pytest.mark.parametrize("paper_id", ["", "a" * 101, ".x", "/x", "a b", "a\n", "a?b"])
def test_bad_paper_ids(paper_id):
    with pytest.raises(ValidationError):
        paper(id=paper_id)


@pytest.mark.parametrize("host", ["github.com", "gitlab.com", "codeberg.org", "bitbucket.org"])
def test_good_code_urls(host):
    url = f"https://{host}/Owner_1/repo.name-2"
    assert paper(code_url=url).code_url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/a/b",
        "https://evil.com/a/b",
        "https://github.com.evil.com/a/b",
        "https://github.com/a",
        "https://github.com/a/b/c",
        "https://github.com/a/b?x=1",
        "https://github.com/a/b\n",
        "https://github.com/" + "a" * 101 + "/b",
    ],
)
def test_bad_code_urls(url):
    with pytest.raises(ValidationError):
        paper(code_url=url)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Code: https://github.com/microsoft/LoRA.", "https://github.com/microsoft/LoRA"),
        ("github.com/a/b.git", "https://github.com/a/b"),
        ("see github.com/a/b.git.", "https://github.com/a/b"),
        ("https://github.com/a/b/tree/main", "https://github.com/a/b"),
        ("http://www.gitlab.com/a/b?x=1", "https://gitlab.com/a/b"),
        ("(codeberg.org/a_1/b-2), and", "https://codeberg.org/a_1/b-2"),
        ("bitbucket.org/a/b#readme", "https://bitbucket.org/a/b"),
        ("github.com/a/.github", "https://github.com/a/.github"),
        ("github.com/orgs/x then github.com/a/b", "https://github.com/a/b"),
        ("github.com/../x then github.com/a/b", "https://github.com/a/b"),
        ("github.com/a/b and github.com/c/d", "https://github.com/a/b"),
    ],
)
def test_find_code_url(text, expected):
    assert find_code_url(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "no links",
        "evilgithub.com/a/b",
        "gist.github.com/a/b",
        "my-github.com/a/b",
        "x@github.com/a/b",
        "https://a.github.io/project/page",
        "https://github.com.evil.example/a/b",
        "https://github.com/only-owner",
        "github.com/./b",
        "github.com/../b",
        "github.com/a/.",
        "github.com/a/..",
        "github.com/a/...",
        "github.com/a/.git",
        "github.com/a/..git",
        "github.com/" + "a" * 101 + "/b",
        "github.com/a/" + "b" * 101,
    ]
    + [
        f"github.com/{owner}/x"
        for owner in ["orgs", "topics", "features", "sponsors", "about", "marketplace"]
    ],
)
def test_find_code_url_finds_nothing(text):
    assert find_code_url(text) is None


def test_find_code_url_reads_a_latex_escaped_underscore():
    assert find_code_url(r"\url{https://github.com/a/b\_c}") == "https://github.com/a/b_c"


def test_find_code_url_takes_texts_in_order():
    assert find_code_url(None, "", "github.com/c/d", "github.com/a/b") == ("https://github.com/c/d")
    assert find_code_url() is None


link_parts = st.sampled_from(
    ["github.com", "gitlab.com", "https://", "www.", "/", ".", "..", ".git", "orgs", "a", " ", "@"]
)


@given(st.text() | st.lists(link_parts).map("".join))
def test_find_code_url_gives_none_or_a_code_url(text):
    found = find_code_url(text)
    if found is not None:
        TypeAdapter(base.CodeUrl).validate_python(found)
        assert not {".", ".."} & set(found.split("/")[3:])


def test_naive_published_is_refused():
    with pytest.raises(ValidationError):
        paper(published=datetime(2026, 1, 2))


def test_paper_is_frozen_and_closed():
    with pytest.raises(ValidationError):
        paper(extra="x")
    with pytest.raises(ValidationError):
        paper(version=0)
    with pytest.raises(ValidationError):
        paper().version = 2  # type: ignore[misc]


def test_paper_signal():
    signal = PaperSignal(paper_id="2106.09685", upvotes=0)
    assert signal.code_url is None
    for bad in [{"upvotes": -1}, {"upvotes": 1, "extra": 2}, {"upvotes": 1, "paper_id": "a b"}]:
        with pytest.raises(ValidationError):
            PaperSignal.model_validate({"paper_id": "x"} | bad)
    with pytest.raises(ValidationError):
        signal.upvotes = 2  # type: ignore[misc]


def test_make_client_sends_the_user_agent(monkeypatch):
    sent: list[httpx2.Request] = []

    def record(self: object, request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200)

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", record)
    with make_client() as client:
        client.get("https://export.arxiv.org/api/query")
    expected = f"delta-radar/{__version__} (+https://github.com/shreychechani/Delta-Radar)"
    assert [request.headers.get_list("User-Agent") for request in sent] == [[expected]]


def test_make_client_settings():
    with make_client() as client:
        assert client.follow_redirects is False
        assert client.timeout == httpx2.Timeout(60, connect=10)
    with make_client(follow_redirects=True) as client:
        assert client.follow_redirects is True


class FakeSource:
    name = "fake"
    rate_limit_seconds = 1.0

    def fetch_new(self, since, until, categories):
        yield from ()

    def search(self, query, window, limit):
        yield from ()

    def full_text(self, paper_id, version):
        return None


class BuiltIn(FakeSource):
    name = "arxiv"


class NoFullText:
    name = "old"
    rate_limit_seconds = 1.0

    def fetch_new(self, since, until, categories):
        yield from ()

    def search(self, query, window, limit):
        yield from ()


def test_a_source_must_offer_full_text():
    assert not isinstance(NoFullText(), Source)


class NotASource:
    name = "half"


class RaisingName(FakeSource):
    @property
    def name(self) -> str:  # pyright: ignore[reportIncompatibleVariableOverride]
        raise RuntimeError("DRADARCANARY /secret/path")


def _explodes() -> None:
    raise RuntimeError("DRADARCANARY /secret/path https://x.example")


@pytest.fixture
def plugins(monkeypatch):
    """Register fake entry points; returns the list to append to."""
    module = types.ModuleType("fake_plugin")
    module.__dict__.update(
        FakeSource=FakeSource, BuiltIn=BuiltIn, NotASource=NotASource, explodes=_explodes
    )
    module.__dict__.update(RaisingName=RaisingName)
    monkeypatch.setitem(sys.modules, "fake_plugin", module)
    registered: list[EntryPoint] = []

    def fake_entry_points(*, group: str, name: str) -> list[EntryPoint]:
        return [ep for ep in registered if ep.group == group and ep.name == name]

    monkeypatch.setattr(base, "entry_points", fake_entry_points)

    def add(name: str, attr: str) -> None:
        registered.append(EntryPoint(name, f"fake_plugin:{attr}", "delta_radar.sources"))

    return add


def test_good_plugin_loads(plugins):
    plugins("fake", "FakeSource")
    loaded = load_source("fake")
    assert isinstance(loaded, FakeSource)
    assert isinstance(loaded, Source)


def test_built_in_wins_over_a_plugin(plugins, monkeypatch):
    plugins("arxiv", "FakeSource")
    plugins("arxiv", "FakeSource")
    monkeypatch.setitem(base._BUILT_IN, "arxiv", "fake_plugin:BuiltIn")
    assert type(load_source("arxiv")) is BuiltIn


def message_for(name: str) -> str:
    with pytest.raises(SourceError) as info:
        load_source(name)
    assert info.value.__context__ is None
    return str(info.value)


def test_unknown_source(plugins):
    assert message_for("nope") == 'There is no source called "nope". Check sources in config.toml.'


def test_source_offered_twice(plugins):
    plugins("fake", "FakeSource")
    plugins("fake", "FakeSource")
    assert message_for("fake") == 'Two installed packages provide a source called "fake".'


@pytest.mark.parametrize(
    ("attr", "error"), [("missing", "AttributeError"), ("explodes", "RuntimeError")]
)
def test_source_that_fails_to_load(plugins, attr, error):
    plugins("bad", attr)
    assert message_for("bad") == f'The source "bad" could not be loaded ({error}).'


def test_source_with_the_wrong_shape(plugins):
    plugins("half", "NotASource")
    assert message_for("half") == (
        'The source "half" does not follow the delta-radar source interface.'
    )


def test_source_whose_name_raises(plugins):
    plugins("bad", "RaisingName")
    assert message_for("bad") == 'The source "bad" could not be loaded (RuntimeError).'


def test_source_with_another_name(plugins):
    plugins("other", "FakeSource")
    assert message_for("other") == (
        'The source "other" does not follow the delta-radar source interface.'
    )


def test_version_and_upvotes_are_bounded_so_they_fit_the_database():
    fields: dict[str, Any] = {
        "id": "2603.00001",
        "source": "arxiv",
        "title": "T",
        "abstract": "A",
        "published": datetime(2026, 1, 1, tzinfo=UTC),
    }
    assert Paper(**fields, version=2**31).version == 2**31
    assert PaperSignal(paper_id="2603.00001", upvotes=2**31).upvotes == 2**31
    with pytest.raises(ValidationError):
        Paper(**fields, version=2**31 + 1)
    with pytest.raises(ValidationError):
        PaperSignal(paper_id="2603.00001", upvotes=2**31 + 1)


# --- get_capped ---


class Chunks(httpx2.SyncByteStream):
    """Gives the chunks one by one and counts how many were read."""

    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.read_count = 0

    def __iter__(self):
        for chunk in self.chunks:
            self.read_count += 1
            yield chunk


def capped(response: httpx2.Response, max_bytes: int):
    client = httpx2.Client(transport=httpx2.MockTransport(lambda request: response))
    with client:
        return get_capped(client, "https://example.org/x", {"a": "b"}, max_bytes)


def test_get_capped_returns_status_headers_and_a_body_of_exactly_the_limit():
    body = b"x" * 200_000
    response = httpx2.Response(503, headers={"Retry-After": "7"}, stream=Chunks(body))

    answer = capped(response, len(body))

    assert (answer.status, answer.headers["retry-after"], answer.body) == (503, "7", body)


def test_get_capped_refuses_one_byte_more_and_stops_reading():
    stream = Chunks(*[b"x" * 65_536] * 10)

    with pytest.raises(TooLarge):
        capped(httpx2.Response(200, stream=stream), 65_535)

    assert stream.read_count == 1


def test_get_capped_counts_unpacked_bytes():
    packed = gzip.compress(b"x" * 1_000_000)
    assert len(packed) < 10_000
    response = httpx2.Response(200, headers={"Content-Encoding": "gzip"}, stream=Chunks(packed))

    with pytest.raises(TooLarge):
        capped(response, 10_000)


def test_get_capped_does_not_follow_redirects():
    sent: list[str] = []

    def moved(request: httpx2.Request) -> httpx2.Response:
        sent.append(str(request.url))
        return httpx2.Response(302, headers={"Location": "https://elsewhere.example/"})

    with httpx2.Client(transport=httpx2.MockTransport(moved), follow_redirects=True) as client:
        answer = get_capped(client, "https://example.org/x", {"a": "b"}, 100)

    assert answer.status == 302
    assert sent == ["https://example.org/x?a=b"]
