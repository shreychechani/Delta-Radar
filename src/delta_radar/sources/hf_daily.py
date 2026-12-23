"""Hugging Face Daily Papers: votes and code links for papers we already have.

The endpoint is in https://huggingface.co/.well-known/openapi.md. No token is read or
sent. Everything in an answer is untrusted.
"""

import json
from contextlib import nullcontext
from datetime import date
from typing import Any

import httpx2
from pydantic import BaseModel, ConfigDict, Field

from delta_radar.sources import base
from delta_radar.sources.arxiv import split_id
from delta_radar.sources.base import PaperSignal, SourceError, find_code_url

API_URL = "https://huggingface.co/api/daily_papers"

_LIMIT = 100
_MAX_BYTES = 20_000_000  # of the unpacked answer
_NO_ANSWER = "Hugging Face Daily Papers did not answer."


class _Paper(BaseModel):
    """The three fields we read. Strict, so a wrong type drops the item."""

    model_config = ConfigDict(strict=True)

    id: str
    upvotes: int = Field(default=0, ge=0, lt=2**63)  # must fit the database
    githubRepo: str | None = None


class _Item(BaseModel):
    paper: _Paper


def _signal(item: object) -> PaperSignal | None:
    try:
        paper = _Item.model_validate(item).paper
        found = split_id(paper.id)
        if found is None:
            return None
        return PaperSignal(
            paper_id=found[0], upvotes=paper.upvotes, code_url=find_code_url(paper.githubRepo)
        )
    except ValueError:  # pydantic's is a ValueError
        return None


class HFDaily:
    """A signal, not a Source: it finds no papers of its own."""

    name: str = "hf_daily"

    def __init__(self, *, http_client: httpx2.Client | None = None) -> None:
        self._client = http_client

    def signals(self, day: date) -> list[PaperSignal]:
        """One day's papers. One request and no retries: the fetch works without it."""
        # Raise outside the except block: a library error must not stay attached.
        try:
            items = self._get(day)
        except Exception:  # transport errors, and whatever a bad body makes json raise
            items = None
        if not isinstance(items, list):
            raise SourceError(_NO_ANSWER)
        return [signal for item in items if (signal := _signal(item)) is not None]

    def _get(self, day: date) -> Any:
        """The decoded body, or None for any status but 200."""
        opened = base.make_client() if self._client is None else nullcontext(self._client)
        with opened as client:
            params = {"date": day.isoformat(), "limit": str(_LIMIT)}
            answer = base.get_capped(client, API_URL, params, _MAX_BYTES)
            return json.loads(answer.body) if answer.status == 200 else None
