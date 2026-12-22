"""A fake arXiv, Hugging Face and matching model for the fetch tests."""

import json
import re
from collections.abc import Sequence
from datetime import date, datetime
from typing import ClassVar

import httpx2
import numpy as np
import pytest

from delta_radar import ingest
from delta_radar.sources import base, limiter


def paper_id(day: date) -> str:
    return f"2611.{day.toordinal() % 100_000:05d}"


def _feed(day: date, category: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">'
        "<opensearch:totalResults>1</opensearch:totalResults>"
        f"<entry><id>http://arxiv.org/abs/{paper_id(day)}v1</id><title>Paper of {day}</title>"
        f"<summary>An abstract.</summary><published>{day}T10:00:00Z</published>"
        f'<category term="{category}"/><arxiv:primary_category term="{category}"/>'
        "<author><name>Ada Lovelace</name></author></entry></feed>"
    ).encode()


class FakeNet:
    """One paper for every day asked for. Records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.arxiv_down: set[date] = set()
        self.hf_down = False
        self.files: dict[str, bytes] = {}  # model files served by name

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        params = request.url.params
        if request.url.host == "export.arxiv.org":
            query = params["search_query"]
            found = re.search(r"submittedDate:\[(\d{8})", query)
            assert found
            day = datetime.strptime(found[1], "%Y%m%d").date()
            if day in self.arxiv_down:
                return httpx2.Response(403)  # no retries
            category = re.findall(r"cat:([\w.-]+)", query)
            return httpx2.Response(200, content=_feed(day, category[0] if category else "cs.LG"))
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
    client = httpx2.Client
    monkeypatch.setattr(
        base.httpx2,
        "Client",
        lambda **settings: client(transport=httpx2.MockTransport(net), **settings),
    )
    monkeypatch.setattr(limiter.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(ingest, "Embedder", FakeEmbedder)
    if fake_model:
        monkeypatch.setattr(ingest, "model_ready", lambda: True)
        monkeypatch.setattr(ingest, "download_model", lambda: None)
    FakeEmbedder.batches.clear()
    return net
