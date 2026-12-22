"""Rule 2: code never leaves the machine. Only allowlisted fields go out (ARCHITECTURE §3).

First part: `dradar fetch` and an arXiv search. Task 2.5 extends this file.
"""

from datetime import date
from pathlib import Path
from urllib.parse import unquote_plus

import pytest
from fake_net import install
from typer.testing import CliRunner

from delta_radar import embed
from delta_radar.cli import app
from delta_radar.sources.arxiv import ArxivSource
from delta_radar.sources.base import USER_AGENT

CANARY = "DRADARCANARY"
TOKEN_VARS = (
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GROQ_API_KEY",
    "GEMINI_API_KEY",
)
HOSTS = {"export.arxiv.org", "huggingface.co"}
PARAMS = {"search_query", "start", "max_results", "sortBy", "sortOrder", "date", "limit"}
HEADERS = {"host", "user-agent", "accept", "accept-encoding", "connection"}


def test_fetch_and_search_send_only_allowed_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    project = tmp_path / f"{CANARY}-project"
    (project / ".git").mkdir(parents=True)
    (project / ".git/config").write_text(f"[remote]\nurl = https://example.com/{CANARY}-remote\n")
    netrc = "".join(f"machine {host} login {CANARY} password {CANARY}-pw\n" for host in HOSTS)
    (project / ".netrc").write_text(netrc)
    (project / ".netrc").chmod(0o600)
    (project / ".env").write_text(f"SECRET={CANARY}-env\n")
    monkeypatch.chdir(project)
    monkeypatch.setenv("HOME", str(project))
    monkeypatch.setenv("USERPROFILE", str(project))
    for name in TOKEN_VARS:
        monkeypatch.setenv(name, f"{CANARY}-{name}")

    # The real download, with tiny files, so its requests are checked too.
    net = install(monkeypatch, fake_model=False)
    net.files = {name: name.encode() for name, _, _ in embed.FILES}
    table = tuple(
        (name, len(data), embed.hashlib.sha256(data).hexdigest())
        for name, data in net.files.items()
    )
    monkeypatch.setattr(embed, "FILES", table)

    result = CliRunner().invoke(app, ["fetch", "--days", "2"])
    assert result.exit_code == 0, result.output
    list(ArxivSource().search("dense retrieval", (date(2026, 1, 1), date(2026, 2, 1)), 5))

    assert {request.url.host for request in net.requests} == HOSTS
    assert any("/resolve/" in request.url.path for request in net.requests)
    for request in net.requests:
        assert request.method == "GET"
        assert request.read() == b""
        assert request.url.scheme == "https"
        assert request.url.host in HOSTS
        assert set(request.url.params.keys()) <= PARAMS
        assert {name.lower() for name in request.headers} <= HEADERS
        assert request.headers["user-agent"] == USER_AGENT
        for name, value in request.url.params.multi_items():
            if name in ("start", "max_results", "limit"):
                assert value.isdigit()
            elif name == "date":
                date.fromisoformat(value)
            elif name == "sortBy":
                assert value in ("submittedDate", "relevance")
            elif name == "sortOrder":
                assert value in ("ascending", "descending")
        # Decoded too: a path in a query value travels as %2F.
        sent = f"{unquote_plus(str(request.url))} {request.url} {request.headers.multi_items()}"
        assert CANARY not in sent
        assert str(tmp_path) not in sent
