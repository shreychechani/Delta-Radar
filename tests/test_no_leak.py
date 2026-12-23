"""Rule 2: code never leaves the machine. Only allowlisted fields go out (ARCHITECTURE §3).

Two runs: `dradar fetch` with an arXiv search, and a whole run on a sample project.
"""

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import unquote_plus

import httpx2
import pytest
from fake_net import install
from sample_repo import BIB_TITLE, NOTE_WORDS, make_sample_repo
from typer.testing import CliRunner

from delta_radar import embed
from delta_radar.cli import app
from delta_radar.config import Config
from delta_radar.ingest import refresh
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
