"""Rule 2: code never leaves the machine. Only allowlisted fields go out (ARCHITECTURE §3).

Three runs: `dradar fetch` with an arXiv search, a whole run on a sample project up to the
profile, and one through `dradar radar` in basic and key mode.
"""

import json
import re
import sqlite3
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import unquote_plus

import anthropic
import httpx2
import pytest
from fake_net import FakeNet, install, install_model
from sample_repo import BIB_TITLE, NOTE_WORDS, make_sample_repo
from typer.testing import CliRunner

from delta_radar import cli, embed, prompts
from delta_radar.cli import app
from delta_radar.config import Config
from delta_radar.ingest import refresh
from delta_radar.match.candidates import Candidate
from delta_radar.match.rerank import Ranking, user_prompt
from delta_radar.profile.build import facts, load_view
from delta_radar.profile.model import Profile, profile_path, scan_path
from delta_radar.profile.seeds import SeedList, read_seeds
from delta_radar.sources.arxiv import ArxivSource, seed_id
from delta_radar.sources.base import USER_AGENT
from delta_radar.store import Store
from delta_radar.taxonomy.loader import load_taxonomy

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
PARAMS = {
    "search_query",
    "id_list",
    "start",
    "max_results",
    "sortBy",
    "sortOrder",
    "date",
    "limit",
}
HEADERS = {"host", "user-agent", "accept", "accept-encoding", "connection"}
_CATEGORY = r"cat:[a-z-]+(\.[A-Za-z-]+)?"
LISTING_QUERY = re.compile(
    rf"\({_CATEGORY}( OR {_CATEGORY})*\) AND submittedDate:\[\d{{12}} TO \d{{12}}\]"
)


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
    list(ArxivSource().by_ids(["2106.09685", "hep-th/9901001"]))
    assert any("id_list" in request.url.params for request in net.requests)

    # A .bib file holds names, notes and local links. Only its arXiv IDs are looked up.
    (project / f"{CANARY}-refs.bib").write_text(
        f"@article{{{CANARY}-key,\n title = {{{CANARY}-title}},\n author = {{{CANARY}-author}},\n"
        f" note = {{{CANARY}-note}},\n url = {{https://example.com/{CANARY}-url}},\n"
        f" file = {{{project}/{CANARY}.pdf}},\n eprint = {{1706.03762}}\n}}\n"
        f"@misc{{{CANARY}-other,\n title = {{{CANARY}-untracked}},\n"
        f" url = {{file://{project}/{CANARY}}}\n}}\n"
    )
    profile = Profile(name=f"{CANARY}-profile", bibtex=f"{CANARY}-refs.bib")
    seeds = read_seeds(project, profile)
    assert seeds == SeedList(("1706.03762",), (f"{CANARY}-untracked",), ())
    with Store() as store:
        refresh(store, Config(), days=1, now=datetime.now(UTC), seeds=seeds.ids)
    assert "1706.03762" in [request.url.params.get("id_list") for request in net.requests]

    assert {request.url.host for request in net.requests} == HOSTS
    assert any("/resolve/" in request.url.path for request in net.requests)
    for request in net.requests:
        _check(request, tmp_path)


def _check(request: httpx2.Request, tmp_path: Path) -> None:
    """A request to arXiv or Hugging Face holds only what the allowlist names."""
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
        elif name == "id_list":
            assert all(seed_id(item) == item for item in value.split(","))
        elif name == "date":
            date.fromisoformat(value)
        elif name == "sortBy":
            assert value in ("submittedDate", "relevance")
        elif name == "sortOrder":
            assert value in ("ascending", "descending")
    _nothing_private(_sent(request), tmp_path)


def _sent(request: httpx2.Request) -> str:
    # Decoded too: a path in a query value travels as %2F.
    return f"{unquote_plus(str(request.url))} {request.url} {request.headers.multi_items()}"


def _nothing_private(text: str, tmp_path: Path) -> None:
    # Any case: package and host names are often lower-cased on the way.
    assert CANARY.lower() not in text.lower()
    assert str(tmp_path) not in text
    assert str(tmp_path.resolve()) not in text


def test_a_whole_run_on_a_sample_project_sends_nothing_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    project = tmp_path / f"{CANARY}-project"
    dradar, net = _sample_project(tmp_path, project, monkeypatch)
    shown = json.loads(dradar("profile", "--rescan", "--json"))

    ollama = [r for r in net.requests if r.url.host == "localhost"]
    others = [r for r in net.requests if r.url.host != "localhost"]
    assert ollama
    for request in ollama:
        assert (request.method, str(request.url)) == ("GET", "http://localhost:11434/api/tags")
        assert request.read() == b""
        assert {name.lower() for name in request.headers} <= HEADERS
        _nothing_private(_sent(request), tmp_path)
    for request in others:
        _check(request, tmp_path)
    # Nobody searched here, so a query names only categories and dates.
    queries = [r.url.params["search_query"] for r in others if "search_query" in r.url.params]
    assert queries
    assert all(LISTING_QUERY.fullmatch(query) for query in queries), queries
    asked = {
        item
        for request in others
        for item in request.url.params.get("id_list", "").split(",")
        if item
    }
    assert asked == {"2106.09685", "1706.03762"}

    taxonomy = load_taxonomy()
    with Store() as store:
        view, _ = load_view(project, taxonomy, store)
    leaving = facts(view)
    _nothing_private(leaving.model_dump_json(), tmp_path)
    _nothing_private(scan_path(project).read_text(), tmp_path)

    # Or the checks above would pass on empty output.
    names = {technique.name for technique in leaving.techniques}
    expected = {taxonomy.techniques[slug].name for slug in EXPECTED}
    assert expected <= names
    assert all(words in leaving.notes for words in NOTE_WORDS)
    assert BIB_TITLE in leaving.seed_titles
    assert len(leaving.seed_titles) == 3  # that one and the two looked up
    assert [t["name"] for t in shown["techniques"]] == [t.name for t in leaving.techniques]


EXPECTED = (
    "ann-search",
    "dense-retrieval",
    "llm-serving",
    "lora",
    "quantization",
    "reranking",
    "sparse-retrieval",
    "text-embeddings",
)


TRUSTED = "Zebediah Quillfeather"


class _Noon(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> "_Noon":
        return super().now(tz).replace(hour=12, minute=0, second=0, microsecond=0)


@pytest.fixture
def at_noon(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The fake arXiv dates its papers at 10:00 UTC, so the runs must not depend on the hour."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    monkeypatch.setattr(cli, "datetime", _Noon)
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("at_noon")
def test_whole_radar_runs_send_nothing_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    project = tmp_path / f"{CANARY}-project"
    dradar, net = _sample_project(tmp_path, project, monkeypatch)
    profile = profile_path(project)
    text = profile.read_text()
    assert "trusted_authors: []" in text
    profile.write_text(text.replace("trusted_authors: []", f'trusted_authors: ["{TRUSTED}"]'))

    # The sample's scores must not depend on where the default cut-off was last set.
    config = Path.home() / ".config/delta/config.toml"
    cut = "[radar]\nbasic_min_score = 0.5\n"
    config.write_text(config.read_text() + cut)

    # Basic mode: arXiv and Hugging Face only.
    before = len(net.requests)
    basic = json.loads(dradar("radar", "--basic", "--json"))["results"][0]
    assert basic["picks"]
    basic_requests = net.requests[before:]
    assert basic_requests
    for request in basic_requests:
        _check_radar(request, tmp_path)
    name = basic["name"]
    assert CANARY in name  # the profile is named after the folder
    _check_digest(project, name, tmp_path)
    dradar("useful", basic["picks"][0]["paper_id"])

    # Key mode: exactly one more host, the provider.
    config.write_text('mode = "key"\n[llm]\nprovider = "anthropic"\n' + cut)
    asked = install_model(monkeypatch)
    key = f"{CANARY}-ANTHROPIC_API_KEY"
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    before = len(net.requests)
    ranked = json.loads(dradar("radar", "--again", "--json"))["results"][0]
    assert ranked["ranked_by"].startswith("key:")
    assert ranked["picks"]
    for request in net.requests[before:]:
        _check_radar(request, tmp_path)
    (request,) = asked
    assert (request.method, str(request.url)) == ("POST", "https://api.anthropic.com/v1/messages")
    assert request.headers["authorization"] == f"Bearer {key}"  # the key header
    headers = [(n, v) for n, v in request.headers.multi_items() if n.lower() != "authorization"]
    body = json.loads(request.content)
    assert set(body) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert body["system"] == prompts.load("rerank")
    assert body["output_config"] == {
        "format": {"type": "json_schema", "schema": anthropic.transform_schema(Ranking)}
    }
    with Store() as store:
        view, _ = load_view(project, load_taxonomy(), store)
        (run,) = [r for r in _rows("runs") if r["run_id"] == ranked["run_id"]]
        shortlist = [entry["id"] for entry in json.loads(run["shortlist_json"])]
        papers = store.papers_by_id(shortlist)
    assert shortlist
    candidates = [
        cast(
            Candidate,
            SimpleNamespace(paper_id=i, title=papers[i].title, abstract=papers[i].abstract),
        )
        for i in shortlist
    ]
    said = user_prompt(facts(view), candidates)
    assert body["messages"] == [{"role": "user", "content": said}]
    _nothing_private(f"{request.url} {headers} {request.content.decode()}", tmp_path)
    _nothing_private(said, tmp_path)
    # Or all of this would pass on an empty prompt.
    assert facts(view).techniques
    taxonomy = load_taxonomy()
    assert all(taxonomy.techniques[slug].name in said for slug in EXPECTED)
    assert all(words in said for words in NOTE_WORDS)

    # A trusted name stays on this machine.
    assert TRUSTED in view.trusted_authors
    for sent in [*net.requests, *asked]:
        everything = f"{_sent(sent)} {sent.content.decode(errors='replace')}"
        assert "quillfeather" not in everything.lower()

    for table in ("runs", "shown", "feedback"):
        rows = _rows(table)
        assert rows, table
        _nothing_private(json.dumps(rows), tmp_path)
    _check_digest(project, name, tmp_path)


def _sample_project(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Callable[..., str], FakeNet]:
    """The sample project, set up and fetched, with canaries all around it."""
    make_sample_repo(project)
    home = tmp_path / "home"
    home.mkdir()
    netrc = "".join(f"machine {host} login {CANARY} password {CANARY}-pw\n" for host in HOSTS)
    (home / ".netrc").write_text(netrc)
    (home / ".netrc").chmod(0o600)
    monkeypatch.chdir(project)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))  # no AI app
    for name in TOKEN_VARS:
        monkeypatch.setenv(name, f"{CANARY}-{name}")
    net = install(monkeypatch)
    net.ollama = ["llama3:8b"]

    def dradar(*arguments: str) -> str:
        result = CliRunner().invoke(app, list(arguments))
        assert result.exit_code == 0, result.output
        return result.stdout

    dradar("init", "--yes", "--seed", "2106.09685")
    # The user lists their notes file by hand.
    profile = profile_path(project)
    text = profile.read_text()
    assert "notes_files: []" in text
    profile.write_text(text.replace("notes_files: []", 'notes_files: ["notes.md"]'))
    dradar("fetch", "--days", "2")
    return dradar, net


def _check_radar(request: httpx2.Request, tmp_path: Path) -> None:
    """_check, and a search names only categories and dates."""
    _check(request, tmp_path)
    if "search_query" in request.url.params:
        assert LISTING_QUERY.fullmatch(request.url.params["search_query"])


def _rows(table: str) -> list[dict[str, Any]]:
    database = sqlite3.connect(Path.home() / ".cache/delta/delta.db")
    database.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in database.execute(f"SELECT * FROM {table}")]  # noqa: S608
    finally:
        database.close()


def _check_digest(project: Path, name: str, tmp_path: Path) -> None:
    """No path, and no canary but the profile's name, which is meant to be there."""
    (digest,) = (project / ".delta/digests").iterdir()
    text = digest.read_text()
    assert name in text
    _nothing_private(text.replace(name, ""), tmp_path)
