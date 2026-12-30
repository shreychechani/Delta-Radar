"""A fake arXiv, Hugging Face and matching model for the fetch tests."""

import json
import re
from collections.abc import Sequence
from datetime import date, datetime
from functools import partial
from typing import Any, ClassVar

import httpx2
import numpy as np
import pytest

from delta_radar import ingest, radar
from delta_radar.sources import base, limiter


def paper_id(day: date) -> str:
    return f"2611.{day.toordinal() % 100_000:05d}"


def _entry(found: str, title: str, day: date, category: str) -> str:
    return (
        f"<entry><id>http://arxiv.org/abs/{found}v1</id><title>{title}</title>"
        f"<summary>An abstract.</summary><published>{day}T10:00:00Z</published>"
        f'<category term="{category}"/><arxiv:primary_category term="{category}"/>'
        "<author><name>Ada Lovelace</name></author></entry>"
    )


def _feed(*entries: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">'
        f"<opensearch:totalResults>{len(entries)}</opensearch:totalResults>"
        f"{''.join(entries)}</feed>"
    ).encode()


class FakeNet:
    """One paper for every day asked for. Records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.arxiv_down: set[date] = set()
        self.hf_down = False
        self.ids_down = False
        self.unknown: set[str] = set()  # IDs arXiv has no paper for
        self.files: dict[str, bytes] = {}  # model files served by name
        self.ollama: list[str] = []  # models of this machine's Ollama
        self.pages: dict[str, bytes] = {}  # arxiv.org full text by path; any other is a 404

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        params = request.url.params
        if request.url.host == "localhost":
            return httpx2.Response(200, json={"models": [{"name": n} for n in self.ollama]})
        if request.url.host == "export.arxiv.org" and "id_list" in params:
            if self.ids_down:
                return httpx2.Response(403)
            entries = [
                _entry(found, f"Seed {found}", date(2021, 6, 17), "cs.CL")
                for found in params["id_list"].split(",")
                if found not in self.unknown
            ]
            return httpx2.Response(200, content=_feed(*entries))
        if request.url.host == "export.arxiv.org":
            query = params["search_query"]
            found = re.search(r"submittedDate:\[(\d{8})", query)
            assert found
            day = datetime.strptime(found[1], "%Y%m%d").date()
            if day in self.arxiv_down:
                return httpx2.Response(403)  # no retries
            category = re.findall(r"cat:([\w.-]+)", query)
            listed = category[0] if category else "cs.LG"
            entry = _entry(paper_id(day), f"Paper of {day}", day, listed)
            return httpx2.Response(200, content=_feed(entry))
        if request.url.host == "arxiv.org":
            body = self.pages.get(request.url.path)
            return httpx2.Response(404) if body is None else httpx2.Response(200, content=body)
        if request.url.path == "/api/daily_papers":
            if self.hf_down:
                return httpx2.Response(500)
            day = date.fromisoformat(params["date"])
            item = {"paper": {"id": paper_id(day), "upvotes": 7}}
            return httpx2.Response(200, content=json.dumps([item]).encode())
        return httpx2.Response(200, content=self.files[request.url.path.split("/")[-1]])

    def asked(self, host: str = "export.arxiv.org") -> list[str]:
        """The days asked for at a host, in order."""
        days = []
        for request in self.requests:
            if request.url.host != host:
                continue
            if host == "huggingface.co":
                days.append(request.url.params["date"])
            else:
                found = re.search(r"\[(\d{4})(\d\d)(\d\d)", request.url.params["search_query"])
                assert found
                days.append("-".join(found.groups()))
        return days


class FakeEmbedder:
    batches: ClassVar[list[int]] = []

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        FakeEmbedder.batches.append(len(texts))
        return np.ones((len(texts), 384), np.float32)


def install(monkeypatch: pytest.MonkeyPatch, *, fake_model: bool = True) -> FakeNet:
    """Put the fakes in place. base.make_client stays real; only its transport changes."""
    net = FakeNet()

    # A class, not a function: the model SDKs check their client with isinstance.
    class Client(httpx2.Client):
        def __init__(self, **settings: Any) -> None:
            settings.setdefault("transport", httpx2.MockTransport(net))
            super().__init__(**settings)

    monkeypatch.setattr(base.httpx2, "Client", Client)
    monkeypatch.setattr(limiter.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(ingest, "Embedder", FakeEmbedder)
    if fake_model:
        monkeypatch.setattr(ingest, "model_ready", lambda: True)
        monkeypatch.setattr(ingest, "download_model", lambda: None)
    FakeEmbedder.batches.clear()
    return net


def install_model(
    monkeypatch: pytest.MonkeyPatch, scores: dict[str, int] | int = 2
) -> list[httpx2.Request]:
    """Answer the ranking calls of a radar run. Returns the requests as they are made.

    A dict gives each ID's score; an ID it does not name gets 0.
    """
    requests: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        body = json.loads(request.content)
        asked = re.findall(r'<paper id="([^"]+)">', body["messages"][0]["content"])
        items = [
            {
                "id": found,
                "score": scores if isinstance(scores, int) else scores.get(found, 0),
                "why": "It touches your work.",
            }
            for found in asked
        ]
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": [{"type": "text", "text": json.dumps({"items": items})}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        )

    client = httpx2.Client(transport=httpx2.MockTransport(answer))
    monkeypatch.setattr(radar, "LLM", partial(radar.LLM, http_client=client))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    return requests
