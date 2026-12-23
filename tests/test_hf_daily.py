"""sources/hf_daily.py: recorded or hand-written answers only."""

import json
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx2
import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar.sources import base, hf_daily
from delta_radar.sources.base import PaperSignal, SourceError
from delta_radar.sources.hf_daily import HFDaily

FIXTURES = Path(__file__).parent / "fixtures" / "hf"
DAY = date(2026, 12, 15)
NO_ANSWER = "Hugging Face Daily Papers did not answer."


def signals(handler: Callable[[httpx2.Request], httpx2.Response]) -> list[PaperSignal]:
    client = httpx2.Client(transport=httpx2.MockTransport(handler), follow_redirects=True)
    return HFDaily(http_client=client).signals(DAY)


def answer(content: bytes, status: int = 200) -> list[PaperSignal]:
    return signals(lambda request: httpx2.Response(status, content=content))


def items(*papers: object) -> bytes:
    return json.dumps([{"paper": paper} for paper in papers]).encode()


def test_recorded_day():
    found = answer((FIXTURES / "daily.json").read_bytes())
    assert len(found) == 5
    assert found[0] == PaperSignal(
        paper_id="2612.18501",
        upvotes=158,
        code_url="https://github.com/OpenRSI-Foundation/openphysics-bench",
    )
    assert found[1] == PaperSignal(paper_id="2612.20313", upvotes=109)


def test_recorded_empty_day():
    assert answer((FIXTURES / "empty.json").read_bytes()) == []


def test_request(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "DRADARCANARY")
    monkeypatch.setenv("HUGGING_FACE_HUB_TOKEN", "DRADARCANARY")
    sent: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, content=b"[]")

    signals(record)
    [request] = sent
    assert request.method == "GET"
    assert str(request.url) == "https://huggingface.co/api/daily_papers?date=2026-12-15&limit=100"
    assert "Authorization" not in request.headers
    assert "DRADARCANARY" not in str(request.headers)


def test_default_client_is_made_and_closed(monkeypatch):
    clients: list[httpx2.Client] = []

    def make_client() -> httpx2.Client:
        transport = httpx2.MockTransport(lambda request: httpx2.Response(200, content=b"[]"))
        clients.append(httpx2.Client(transport=transport))
        return clients[-1]

    monkeypatch.setattr(base, "make_client", make_client)
    assert HFDaily().signals(DAY) == []
    assert [client.is_closed for client in clients] == [True]


def fails(handler: Callable[[httpx2.Request], httpx2.Response]) -> None:
    calls: list[httpx2.Request] = []

    def counted(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return handler(request)

    with pytest.raises(SourceError) as raised:
        signals(counted)
    assert str(raised.value) == NO_ANSWER
    assert raised.value.__context__ is None
    assert len(calls) == 1  # optional, so never retried


@pytest.mark.parametrize("error", [httpx2.ConnectError, httpx2.ReadTimeout, httpx2.DecodingError])
def test_transport_failure(error):
    def raise_it(request: httpx2.Request) -> httpx2.Response:
        raise error("secret /path")

    fails(raise_it)


@pytest.mark.parametrize("status", [201, 301, 404, 429, 500])
def test_other_status(status):
    headers = {"Location": "https://example.org/"}
    fails(lambda request: httpx2.Response(status, content=b"[]", headers=headers))


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html>oops</html>",
        b"[",
        b"\xff\xfe\x00",
        b"{}",
        b'"a string"',
        b"null",
        b"[" * 200_000,
        b"[" + b"9" * 5000 + b"]",
    ],
    ids=["empty", "html", "cut", "bytes", "object", "string", "null", "nested", "huge-int"],
)
def test_unreadable_body(content):
    fails(lambda request: httpx2.Response(200, content=content))


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "2612.00002",
        {},
        {"id": 5},
        {"id": "not-an-id"},
        {"id": "-/1234567"},
        {"id": "2612.00002", "upvotes": -1},
        {"id": "2612.00002", "upvotes": "3"},
        {"id": "2612.00002", "upvotes": 1.5},
        {"id": "2612.00002", "upvotes": None},
        {"id": "2612.00002", "upvotes": 2**63},
        {"id": "2612.00002", "githubRepo": 7},
    ],
)
def test_a_bad_item_is_skipped_and_the_rest_kept(bad):
    found = answer(items({"id": "2612.00001"}, bad, {"id": "hep-th/9901001v2"}))
    assert [signal.paper_id for signal in found] == ["2612.00001", "hep-th/9901001"]
    assert found[0].upvotes == 0


def test_bad_outer_items_are_skipped():
    content = b'[1, null, [], {}, {"paper": null}, {"paper": {"id": "2612.00001"}}]'
    assert [signal.paper_id for signal in answer(content)] == ["2612.00001"]


@pytest.mark.parametrize("repo", ["https://example.org/a/b", "", "https://github.com/a/.."])
def test_a_repo_that_is_not_a_code_link_is_dropped(repo):
    assert answer(items({"id": "2612.00001", "githubRepo": repo}))[0].code_url is None


json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(),
    lambda inner: st.lists(inner) | st.dictionaries(st.text(), inner),
    max_leaves=10,
)
papers = st.fixed_dictionaries(
    {}, optional={"id": json_values, "upvotes": json_values, "githubRepo": json_values}
)


@given(json_values | st.lists(st.fixed_dictionaries({"paper": papers | json_values})))
def test_any_json_gives_signals_or_a_source_error(value):
    try:
        found = answer(json.dumps(value).encode())
    except SourceError:
        return
    assert all(isinstance(signal, PaperSignal) for signal in found)


def test_an_answer_over_the_size_limit_is_the_usual_error(monkeypatch):
    body = b'[{"paper": {"id": "2611.00001"}}]'
    monkeypatch.setattr(hf_daily, "_MAX_BYTES", len(body) - 1)

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=body)

    client = httpx2.Client(transport=httpx2.MockTransport(answer))
    with pytest.raises(SourceError, match=r"Hugging Face Daily Papers did not answer\."):
        HFDaily(http_client=client).signals(date(2026, 12, 1))
