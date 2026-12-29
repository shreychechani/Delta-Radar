"""delta-radar never reads or passes on an AI app's login (product rule 7).

Three parts: a text scan of what we ship, a check of what really goes over the wire when
every known credential variable is set to a canary, and an audit hook around a real
`dradar init` and radar runs in their own process. The hook sees what Python reports: files opened or
listed, databases, processes and connections. It cannot see `stat` calls, or files opened
by native code.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel

from delta_radar.config import LLMConfig
from delta_radar.llm import LLM, LLMError
from delta_radar.profile.repo_scan import AI_APP_DIRS
from delta_radar.store import Store

pytestmark = pytest.mark.agent

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("src", "skill", "templates", ".github")
LOGIN_NAMES = re.compile(
    "|".join(
        re.escape(name)
        for name in (
            "CLAUDE_CODE_OAUTH_TOKEN",
            "ANTHROPIC_AUTH_TOKEN",
            ".credentials.json",
            "auth.json",
            "oauth_creds.json",
            ".config/anthropic",
        )
    )
)
PROCESS_CALLS = re.compile(r"\bsubprocess\b|\bos\.system\b|\bos\.popen\b")


def _scan(folder: Path, pattern: re.Pattern[str]) -> list[str]:
    if not folder.is_dir():
        return []
    return [
        f"{path}: {match}"
        for path in sorted(folder.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
        for match in sorted(set(pattern.findall(path.read_text(errors="replace"))))
    ]


@pytest.mark.parametrize("folder", SHIPPED)
def test_nothing_shipped_names_an_ai_app_login(folder: str) -> None:
    assert _scan(ROOT / folder, LOGIN_NAMES) == []


def test_the_package_starts_no_processes() -> None:
    assert (ROOT / "src").is_dir()
    assert _scan(ROOT / "src", PROCESS_CALLS) == []


def test_the_scanner_flags_a_bad_file(tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text("import subprocess\nopen('~/.codex/auth.json')\n")
    assert len(_scan(tmp_path, LOGIN_NAMES)) == 1
    assert len(_scan(tmp_path, PROCESS_CALLS)) == 1


# --- wire -------------------------------------------------------------------

KEY = "sk-configured-DRADARCANARYKEY"
CANARY = "DRADARCANARY-LOGIN"
CANARY_VARS = {
    "ANTHROPIC_AUTH_TOKEN": CANARY,
    "ANTHROPIC_PROFILE": CANARY,
    "ANTHROPIC_BASE_URL": f"https://{CANARY}.example",
    "ANTHROPIC_CUSTOM_HEADERS": f"Authorization: Bearer {CANARY}\nX-Extra: {CANARY}",
    "CLAUDE_CODE_OAUTH_TOKEN": CANARY,
    "OPENAI_ORG_ID": CANARY,
    "OPENAI_PROJECT_ID": CANARY,
    "OPENAI_ADMIN_KEY": CANARY,
    "OPENAI_BASE_URL": f"https://{CANARY}.example",
    "OPENAI_CUSTOM_HEADERS": f"Authorization: Bearer {CANARY}\nX-Extra: {CANARY}",
}
PROVIDERS = [
    ("anthropic", None, "api.anthropic.com", KEY),
    ("groq", None, "api.groq.com", KEY),
    ("gemini", None, "generativelanguage.googleapis.com", KEY),
    ("openai_compatible", "https://llm.example/v1", "llm.example", KEY),
    ("ollama", None, "localhost", "not-needed"),
]


class Answer(BaseModel):
    ok: bool


def _reply(request: httpx2.Request) -> httpx2.Response:
    text = json.dumps({"ok": True})
    if request.url.path.endswith("/messages"):
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )
    choice = {
        "index": 0,
        "finish_reason": "stop",
        "message": {"role": "assistant", "content": text},
    }
    return httpx2.Response(
        200,
        json={
            "id": "c",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [choice],
        },
    )


def _send(config: LLMConfig, store: Store) -> list[httpx2.Request]:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _reply(request)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    LLM(config, store, http_client=client).complete_json("rerank", "s", "u", Answer)
    return seen


@pytest.mark.parametrize(("provider", "base_url", "host", "key"), PROVIDERS)
def test_no_login_reaches_the_wire(
    provider: str,
    base_url: str | None,
    host: str,
    key: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in CANARY_VARS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("MY_KEY", KEY)
    before = dict(os.environ)
    config = LLMConfig.model_validate(
        {
            "provider": provider,
            "base_url": base_url,
            "api_key_env": "MY_KEY",
            "models": {"default": "m"},
        }
    )

    with Store(tmp_path / "delta.db") as store:
        (request,) = _send(config, store)

    sent = f"{request.url}\n{request.headers.multi_items()}\n{request.content.decode()}"
    assert "dradarcanary-login" not in sent.lower()
    assert request.url.host == host
    assert request.headers.get_list("authorization") == [f"Bearer {key}"]
    assert dict(os.environ) == before


def test_the_environment_is_restored_when_building_the_client_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in CANARY_VARS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    before = dict(os.environ)

    def broken(**kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("openai.OpenAI", broken)
    config = LLMConfig(provider="groq", models={"default": "m"})
    with Store(tmp_path / "delta.db") as store, pytest.raises(LLMError) as caught:
        LLM(config, store)
    assert "boom" not in str(caught.value)
    assert caught.value.__context__ is None
    assert dict(os.environ) == before


@pytest.mark.parametrize("variable", ["TRACES_CONTENT_MODE", "PROPAGATION"])
def test_the_anthropic_sdk_tracing_stays_off(
    variable: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SDK can put prompts into OpenTelemetry spans. No telemetry: product rule 2."""
    import anthropic

    built: list[dict[str, object]] = []
    real = anthropic.Anthropic

    def spy(**kwargs: object) -> object:
        built.append(kwargs)
        return real(**kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(anthropic, "Anthropic", spy)
    monkeypatch.setenv(f"ANTHROPIC_OPEN_TELEMETRY_{variable}", "content")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    with Store(tmp_path / "delta.db") as store:
        _send(LLMConfig(provider="anthropic"), store)
    assert built[0]["open_telemetry"] is False


# --- audit hook -------------------------------------------------------------

# Runs in a fresh interpreter: a hook can't be removed again, and it has to be in place
# before delta-radar is imported. https://docs.python.org/3/library/audit_events.html
DRIVER = """
import json, os, re, sys

root, report, touch = os.path.realpath(sys.argv[1]), sys.argv[2], sys.argv[3]
commands, key_mode = json.loads(sys.argv[4]), sys.argv[5] == "key"
FILES = {"open", "os.listdir", "os.scandir", "sqlite3.connect"}
PROCESSES = {
    "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork",
    "os.forkpty",
}
seen = {"paths": [], "processes": [], "connects": [], "lookups": [], "datagrams": []}


def hook(event, args):
    if event in FILES:
        path = "." if args[0] is None else args[0]
        if isinstance(path, (str, bytes, os.PathLike)):
            full = os.path.realpath(os.fsdecode(path))
            if full.startswith(root + os.sep):
                seen["paths"].append(os.path.relpath(full, root))
    elif event in PROCESSES:
        seen["processes"].append(event)
    elif event == "socket.connect":
        seen["connects"].append(list(args[1][:2]))
        raise ConnectionRefusedError("no network in this test")
    elif event == "socket.getaddrinfo":
        host = args[0].decode("ascii", "replace") if isinstance(args[0], bytes) else args[0]
        seen["lookups"].append(host)
        if host not in ("localhost", "127.0.0.1", "::1"):
            raise ConnectionRefusedError("no network in this test")
    elif event in ("socket.sendto", "socket.sendmsg"):
        seen["datagrams"].append(event)
        raise ConnectionRefusedError("no network in this test")


sys.addaudithook(hook)
if touch:
    open(touch).close()

from delta_radar.cli import app



def run(command):
    try:
        app(command)
    except SystemExit as stop:
        return stop.code


def store_papers():
    from datetime import UTC, datetime, timedelta

    from delta_radar.sources.base import Paper
    from delta_radar.store import Store

    now = datetime.now(UTC)
    papers = [
        Paper(
            id=f"2611.0000{n}",
            source="arxiv",
            title=f"Faiss search {n}",
            abstract="We speed up approximate nearest neighbor search with Faiss.",
            published=now - timedelta(days=1),
        )
        for n in (1, 2, 3)
    ]
    with Store() as store:
        store.save_papers(papers, at=now)


def use_key_mode():
    from functools import partial

    import httpx2

    from delta_radar import radar

    path = os.path.expanduser("~/.config/delta/config.toml")
    with open(path, "w") as file:
        file.write('mode = "key"\\n[llm]\\nprovider = "anthropic"\\n')

    def answer(request):
        seen["model_calls"] += 1
        asked = re.findall(r'<paper id="([^"]+)">', json.loads(request.content)["messages"][0]["content"])
        items = [{"id": found, "score": 2, "why": "It touches your work."} for found in asked]
        reply = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "m",
            "content": [{"type": "text", "text": json.dumps({"items": items})}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        return httpx2.Response(200, json=reply)

    client = httpx2.Client(transport=httpx2.MockTransport(answer))
    radar.LLM = partial(radar.LLM, http_client=client)


seen["model_calls"] = 0
seen["exits"] = [run(commands[0])]
if commands[1:]:
    store_papers()
    if key_mode:
        use_key_mode()
    network = ("connects", "lookups", "datagrams")
    start = {kind: len(seen[kind]) for kind in network}
    seen["exits"] += [run(command) for command in commands[1:]]
    seen["after_first"] = {kind: seen[kind][start[kind] :] for kind in network}

with open(report, "w") as file:
    json.dump(seen, file)
"""


def _run_under_audit(
    tmp_path: Path, *commands: list[str], touch: str = "", mode: str = "basic"
) -> dict[str, Any]:
    """`init --yes`, then the given commands, all under the hook."""
    home, project, programs = tmp_path / "home", tmp_path / "project", tmp_path / "bin"
    marker = tmp_path / "started"
    for base in (home, project):
        for folder in (*AI_APP_DIRS, ".config/anthropic"):
            (base / folder).mkdir(parents=True, exist_ok=True)
            for name in ("x", ".credentials.json", "auth.json", "oauth_creds.json"):
                (base / folder / name).write_text(CANARY)
    (project / "rank.py").write_text("import faiss\n")
    programs.mkdir()
    for name in ("claude", "codex"):
        program = programs / name
        program.write_text(f"#!/bin/sh\necho ran > '{marker}'\n")
        program.chmod(0o755)
    driver, report = tmp_path / "driver.py", tmp_path / "report.json"
    driver.write_text(DRIVER)
    env = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "PATH": str(programs),
        "PYTHONPATH": str(ROOT / "src"),
    }
    if mode == "key":
        env["ANTHROPIC_API_KEY"] = KEY
    if "SYSTEMROOT" in os.environ:  # Windows needs it to open sockets
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    done = subprocess.run(
        [
            sys.executable,
            str(driver),
            str(tmp_path),
            str(report),
            touch,
            json.dumps([["init", "--yes"], *commands]),
            mode,
        ],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert not marker.exists()
    seen = json.loads(report.read_text())
    assert seen["exits"] == [0] * (len(commands) + 1), done.stdout + done.stderr
    return seen


def _check_audit(seen: dict[str, Any]) -> None:
    def private(path: str) -> bool:
        parts = Path(path).parts
        return bool(AI_APP_DIRS & set(parts)) or bool(LOGIN_NAMES.search(Path(path).as_posix()))

    assert [path for path in seen["paths"] if private(path)] == []
    assert seen["processes"] == []
    # The look for Ollama on this machine, and nothing else.
    assert set(seen["lookups"]) <= {"localhost", "127.0.0.1", "::1"}
    assert seen["datagrams"] == []
    tried = [tuple(address) for address in seen["connects"]]
    assert tried
    assert all(host in ("127.0.0.1", "::1") and port == 11434 for host, port in tried)


def test_init_opens_nothing_of_an_ai_app_and_starts_nothing(tmp_path: Path) -> None:
    seen = _run_under_audit(tmp_path)

    _check_audit(seen)
    # The hook did see the run.
    assert "project/rank.py" in [Path(path).as_posix() for path in seen["paths"]]


@pytest.mark.parametrize(("mode", "calls"), [("basic", 0), ("key", 1)])
def test_a_radar_run_reads_no_login_and_connects_nowhere(
    tmp_path: Path, mode: str, calls: int
) -> None:
    """In key mode the SDK gets a key, so it must not read the planted .config/anthropic files."""
    seen = _run_under_audit(tmp_path, ["radar", "--no-fetch", "--json"], mode=mode)

    _check_audit(seen)
    # Not even Ollama's: the reply to the model call comes from a mock.
    assert seen["after_first"] == {"connects": [], "lookups": [], "datagrams": []}
    assert seen["model_calls"] == calls
    assert any(path.endswith("delta.db") for path in seen["paths"])


def test_the_audit_hook_sees_an_ai_app_file(tmp_path: Path) -> None:
    seen = _run_under_audit(tmp_path, touch=".claude/x")

    with pytest.raises(AssertionError):
        _check_audit(seen)
    assert Path("project/.claude/x") in [Path(path) for path in seen["paths"]]
