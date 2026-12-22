# Phase 0 plan: Foundations

## 1. Goal
An installable `dradar` package with a locked-down CI, local config and storage, and one model client that logs its cost, so every later phase only adds features.

**Accept (from BUILD_PLAN):** CI green on a PR · `uv run dradar --version` · `llm.py` stubbed-provider tests · usage logged.

## 2. Tasks

| Task | What | Skill(s) | Needs |
|---|---|---|---|
| 0.1 | Ignore `graphify-out/`, record the name check | none (main session) | PR #1 merged |
| 0.2 | Package skeleton, tooling, pre-commit, test safety net | `modern-python`, `supply-chain-risk-auditor` | 0.1 |
| 0.3 | `ci.yml`, `security.yml` | `agentic-actions-auditor` | 0.2 |
| 0.4a | `config.py` | `test-driven-development` | 0.2 |
| 0.4b | `store.py`, `dradar cost` | `test-driven-development`, `delta-radar-design` | 0.2 |
| 0.4c | `llm.py`, AI-credential tests | `/claude-api`, `test-driven-development` | 0.4a, 0.4b |
| 0.5 | Prove the Claude Code guards | `verification-before-completion` | 0.2 |

0.1 is one commit on branch `task/0.2` and shares its PR. 0.4a, 0.4b and 0.5 are independent of each other. Every builder starts from `main` after the previous PR is merged.

**Once, by Shrey, before 0.2** (outside the sandbox): `gitleaks`, `semgrep`, `zizmor` on PATH; `uv python install 3.13`. After 0.2 is built: `uv run pyright --version` (first run fetches pyright from npm, which the sandbox blocks) and `uv run pre-commit install`.

### 0.1 Names and housekeeping
- `.gitignore`: add `graphify-out/` under "OS / editors". This must land before any builder runs: `builder.md` and `/build-task` use `git add -A`, and the folder holds absolute local paths. Do not delete the folder.
- `TASKS.md`: tick 0.1 and log the result below. Split 0.4 into 0.4a, 0.4b, 0.4c.

Name check result (done while planning; no alternatives needed):

| Registry | `delta-radar` | `dradar` |
|---|---|---|
| PyPI | free (404); `deltaradar` also free | free (404) |
| Homebrew | not checked | no formula (404) |
| Debian | not checked | no package |
| npm | not checked | exists ("Dependency Risk Radar"), but it installs the command `radar`, not `dradar`: no clash |

Proof: `git status --short` no longer lists `graphify-out/`; `git check-ignore graphify-out/graph.json` prints the path.

### 0.2 Package skeleton and tooling
Create `pyproject.toml`, `uv.lock`, `src/delta_radar/{__init__,cli}.py`, `src/delta_radar/py.typed`, `.pre-commit-config.yaml`, `.gitleaks.toml`, `.semgrepignore`, `tests/conftest.py`, `tests/test_cli.py`, `tests/test_safety_net.py`.

**`pyproject.toml`**
- `name = "delta-radar"`, `version = "0.1.0.dev0"`, `requires-python = ">=3.11"`, `license = "MIT"`, `license-files = ["LICENSE"]`, `readme = "README.md"`, author name only (no email), classifiers for 3.11, 3.12, 3.13, repository URL.
- `[project.scripts] dradar = "delta_radar.cli:app"`.
- Build: `requires = ["uv_build>=0.14,<0.15"]`, `build-backend = "uv_build"` (https://pypi.org/project/uv-build/).
- Runtime via `uv add`: `typer`, `rich`, `pydantic`. Dev group via `uv add --dev`: `ruff`, `pyright[nodejs]`, `pytest`, `hypothesis`, `pre-commit`, `pip-audit`. Ranges in `pyproject.toml` (`>=current,<next breaking`), exact versions in the committed `uv.lock`. Nothing else is added until a task needs it.
- `[tool.ruff]`: `line-length = 100`, `target-version = "py311"`, `extend-exclude = [".claude", "graphify-out", "*.md"]` (`*.md` because `ruff format` also rewrites the Python blocks in Markdown, which would change the docs and fail the format check, https://docs.astral.sh/ruff/formatter/). Lint `select = ["E","F","W","I","UP","B","S","SIM","RUF","PT"]`, `ignore = ["E501"]`; `tests/**` also ignores `S101, S105, S106, S603, S607`.
- `[tool.pyright]`: `include = ["src", "tests"]`, `pythonVersion = "3.11"`, `typeCheckingMode = "standard"`.
- `[tool.pytest.ini_options]`: `testpaths = ["tests"]`, `addopts = "--strict-markers"`, markers `network`, `slow`, `injection`, `agent` with the descriptions in `.claude/rules/tests.md`.

The `.claude` exclude matters: the vendored skills contain Python that would otherwise turn `ruff check .`, the Stop hook and the security gate red.

**`cli.py`**: `app = typer.Typer(no_args_is_help=True)`; a callback with an eager `--version` that prints `delta-radar <version>` and exits 0. `__version__` comes from `importlib.metadata.version("delta-radar")`.

**`.pre-commit-config.yaml`**: `minimum_pre_commit_version: "4.4.0"`, one `repo: local` with three hooks, all `language: unsupported` (the current name for `system`, https://pre-commit.com/):

| id | entry | options |
|---|---|---|
| `ruff-check` | `uv run --quiet ruff check --force-exclude` | `types_or: [python, pyi]` |
| `ruff-format` | `uv run --quiet ruff format --force-exclude` | `types_or: [python, pyi]` |
| `gitleaks` | `gitleaks git --staged --no-banner --redact` | `pass_filenames: false`, `always_run: true` |

**`.gitleaks.toml`** (https://github.com/gitleaks/gitleaks/blob/v8.30.1/README.md)
```toml
[extend]
useDefault = true

[[allowlists]]
description = "Fake canary values planted in tests. A real key never contains this marker."
regexes = ['''DRADARCANARY''']
```

**`.semgrepignore`**: `:include .gitignore`, `.claude/skills/`, `tests/`, `uv.lock` (one per line).

**`tests/conftest.py`**, two autouse fixtures and one hook:
- `_isolated_env`: `HOME` and `USERPROFILE` → `tmp_path`; delete `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`.
- `_no_network`: unless the test is marked `network`, patch `socket.socket.connect`, `connect_ex` and `sendto` to raise `RuntimeError("network is blocked in tests")`, and `socket.getaddrinfo` (DNS) to raise it for every host except loopback.
- `pytest_collection_modifyitems`: skip `network` tests unless `DELTA_LIVE_TESTS == "1"`.

**Tests:** `--version` exits 0 and prints the version; no arguments shows help; a socket connect raises inside a normal test; a `network` test is skipped by default (use `pytester` or assert on the hook directly).

**Prove `.gitleaks.toml` once and paste the output:** stage a scratch file with a fake GitHub token → exit 1; the same token shape containing `DRADARCANARY` → exit 0; unstage and delete the file.

### 0.3 CI and security workflows
Create `.github/workflows/ci.yml` and `security.yml`. Change `.github/dependabot.yml`: add `cooldown: {default-days: 7}` to the `github-actions` entry.

**Pins.** Re-check each with `gh api repos/<owner>/<repo>/commits/<tag> --jq .sha`; if one differs, stop and report.

| Tool | Version | Pin |
|---|---|---|
| `actions/checkout` | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `astral-sh/setup-uv` | v10.4.2 | `36300bab3f61b84e19f32b6bd26b7897f3c7e951` |
| `github/codeql-action/{init,analyze}` | v4.39.7 | `536ab0cf61cdc964bbc218ac93b5274e7c297b2c` |
| uv | 0.14.0 | `version:` input of setup-uv |
| gitleaks | 8.30.1 linux x64 | sha256 `551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb` |
| semgrep / zizmor | 1.190.0 / 1.33.1 | `uvx semgrep==…`, `uvx zizmor==…` |

**Both files:** top-level `permissions: {}`; each job `contents: read`; `persist-credentials: false` on checkout; `concurrency` per ref with `cancel-in-progress: true`; triggers `pull_request` and `push` to `main`. `security.yml` also runs weekly on a cron. No `pull_request_target`. No `${{ }}` inside a `run:` line; pass values through `env:`.

**`ci.yml`**
- `lint` (ubuntu, 3.13): `uv sync --locked`, then `uv run --no-sync` for `ruff check .`, `ruff format --check .`, `pyright`.
- `test`: ubuntu × 3.11, 3.12, 3.13 and macos × 3.13, `fail-fast: false`: `uv sync --locked`, `uv run --no-sync pytest -q`.
- `ci-ok`: `needs: [lint, test]`, `if: always()`, `permissions: {}`; fails unless both results are `success`.

**`security.yml`**
- `secrets`: checkout with `fetch-depth: 0`; download the gitleaks tarball into `$RUNNER_TEMP`, check it with `sha256sum -c`, unpack. On `pull_request`: `gitleaks git --log-opts="origin/main..HEAD" --no-banner --redact`; otherwise `--log-opts="--all"`.
- `semgrep`: `uvx semgrep==1.190.0 scan --error --metrics off --config p/python --config p/owasp-top-ten --config p/secrets .`
- `dependencies`: `uv sync --locked`, `uv run --no-sync pip-audit`.
- `workflows`: `uvx zizmor==1.33.1 .github/workflows/` with `GH_TOKEN: ${{ github.token }}` in `env`.
- `codeql`: `if: github.event.repository.private == false`; extra permission `security-events: write`; matrix `language: [python, actions]`; `build-mode: none`; inline `config` with `paths-ignore: [.claude/skills]`.
- `security-ok`: like `ci-ok` over all five; `codeql` may also be `skipped`.

**Proof:** `zizmor .github/workflows/` and `agentic-actions-auditor` clean locally; the PR shows both workflows running on `pull_request`; paste the run URLs. Before opening the PR run `gitleaks git --log-opts="--all" --no-banner --redact`; if it flags anything in history, stop and show Shrey. Shrey then protects `main` with required checks `ci-ok` and `security-ok`.

### 0.4a `config.py`
Create `src/delta_radar/config.py`, `tests/test_config.py`. Standard library `tomllib` plus pydantic.

```python
class Mode(StrEnum): KEY = "key"; AGENT = "agent"; BASIC = "basic"
Provider = Literal["anthropic", "openai_compatible", "groq", "ollama", "gemini"]
TaskName = Literal["rerank", "verify", "card", "expand", "briefing"]
JsonMode = Literal["json_object", "json_schema"]

class ConfigError(Exception): ...            # message is safe to print

class Price(BaseModel):                      # USD per million tokens
    input: float = Field(ge=0)
    output: float = Field(ge=0)

class LLMConfig(BaseModel):
    provider: Provider
    base_url: str | None = None
    api_key_env: str | None = None
    models: dict[TaskName | Literal["default"], str] = {}
    prices: dict[str, Price] = {}
    @property
    def url(self) -> str: ...                # base_url or the preset
    @property
    def key_env(self) -> str | None: ...     # api_key_env or the preset
    @property
    def json_mode(self) -> JsonMode: ...
    def model_for(self, task: TaskName) -> str: ...   # models[task] → models["default"] → preset

class Config(BaseModel):
    mode: Mode = Mode.BASIC
    llm: LLMConfig | None = None             # required when mode is key

def config_path() -> Path: ...               # Path.home() / ".config/delta/config.toml"
def load_config(path: Path | None = None) -> Config: ...   # missing file → Config()
```
All models: `ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)`.

| Preset | URL | Key env var | `json_mode` | Default models |
|---|---|---|---|---|
| `anthropic` | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` | (unused) | `rerank`, `verify`, `expand`: `claude-haiku-5-5`; `card`, `briefing`: `claude-sonnet-5-6` |
| `groq` | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` | `json_object` | none |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai/` | `GEMINI_API_KEY` | `json_schema` | none |
| `ollama` | `http://localhost:11434/v1` | none | `json_object` | none |
| `openai_compatible` | must be set | `OPENAI_API_KEY`, only when the URL host is exactly `api.openai.com`; otherwise none | `json_object` | none |

Validation, each with a test:
- `mode = "key"` without `[llm]` → error. A provider without default models needs `models.default` or all five tasks.
- `api_key_env` must match `^[A-Z][A-Z0-9_]*$` (catches a pasted key) and must not contain `OAUTH` or match `(^|_)(AUTH|ACCESS|REFRESH|SESSION|IDENTITY)_TOKEN` (rule 7: those are login tokens, not API keys). Other `_TOKEN` names, such as `HF_TOKEN`, are allowed.
- `base_url` must be `https`, or `http` on a loopback host, or any `http` for `ollama`. A URL with a user name or password, whitespace, a control character, a query or a fragment is refused.
- Unknown key, bad TOML and bad value → `ConfigError` naming the file and field. A test pastes a fake key into `api_key_env` and asserts it appears nowhere in the message.

Later phases add their own fields when they use them: categories (1), profiles and `.delta/profile.yaml` (2), cadence (3), email (5).

### 0.4b `store.py` and `dradar cost`
Create `src/delta_radar/store.py`, `tests/test_store.py`, `tests/test_cost.py`. Change `cli.py` and ARCHITECTURE §5 (match the schema below).

```python
class StoreError(Exception): ...
class UsageRow(BaseModel):
    task: str; provider: str; model: str
    calls: int; in_tokens: int; out_tokens: int
    cost_usd: float        # sum of priced calls
    unpriced_calls: int

def default_db_path() -> Path: ...           # Path.home() / ".cache/delta/delta.db"

class Store:                                 # context manager
    def __init__(self, path: Path | None = None) -> None: ...   # makes the folder (0o700), migrates
    def log_usage(self, *, task: str, provider: str, model: str, in_tokens: int, out_tokens: int,
                  cost_usd: float | None, run_id: str | None = None) -> None: ...
    def usage_since(self, since: datetime) -> list[UsageRow]: ...
    def close(self) -> None: ...

MIGRATIONS: tuple[tuple[str, ...], ...]      # index 0 = version 1; one SQL statement per string
```
The database file is set to 0600 before SQLite opens it, so it stays private inside an existing folder with wider permissions. Connection: `isolation_level=None`, `timeout=5`, `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`. Migration runner: `BEGIN IMMEDIATE`, read `PRAGMA user_version`, run the pending statements, set `user_version`, `COMMIT`; any error → `ROLLBACK` and `StoreError`. A database newer than the code → `StoreError("This database was made by a newer delta-radar. Update delta-radar.")`. Times are UTC ISO 8601 text; lists are JSON text.

Schema version 1:
```sql
CREATE TABLE papers (id TEXT PRIMARY KEY, version INTEGER NOT NULL DEFAULT 1, source TEXT NOT NULL,
  title TEXT NOT NULL, abstract TEXT NOT NULL, authors TEXT NOT NULL DEFAULT '[]',
  categories TEXT NOT NULL DEFAULT '[]', published TEXT NOT NULL, code_url TEXT, fetched_at TEXT NOT NULL);
CREATE TABLE embeddings (paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
  model TEXT NOT NULL, vector BLOB NOT NULL, PRIMARY KEY (paper_id, model));
CREATE TABLE sentences (paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
  sid TEXT NOT NULL, section TEXT NOT NULL, text TEXT NOT NULL, PRIMARY KEY (paper_id, sid));
CREATE TABLE runs (run_id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('radar','search','ask')),
  run_mode TEXT NOT NULL CHECK (run_mode IN ('key','agent','basic')), profile TEXT, step TEXT NOT NULL,
  shortlist_json TEXT NOT NULL DEFAULT '[]', picks_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL, expires_at TEXT, host_app TEXT, host_version TEXT, host_model TEXT, eval_id TEXT);
CREATE TABLE cards (id INTEGER PRIMARY KEY, paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
  profile TEXT NOT NULL, json TEXT NOT NULL, model TEXT,
  written_by TEXT NOT NULL CHECK (written_by IN ('key','agent')), created_at TEXT NOT NULL,
  UNIQUE (paper_id, profile, written_by));
CREATE TABLE claims (card_id INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE, idx INTEGER NOT NULL,
  text TEXT NOT NULL, sid TEXT NOT NULL, quote TEXT NOT NULL,
  verified INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0,1)), reason TEXT,
  verified_by TEXT CHECK (verified_by IN ('key','agent')), PRIMARY KEY (card_id, idx),
  CHECK (verified = 0 OR verified_by IS NOT NULL));
CREATE TABLE sets (name TEXT PRIMARY KEY, idea TEXT NOT NULL, created_at TEXT NOT NULL,
  params_json TEXT NOT NULL DEFAULT '{}');
CREATE TABLE shown (id INTEGER PRIMARY KEY, paper_id TEXT NOT NULL REFERENCES papers(id), profile TEXT NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('radar','search','ask')), set_name TEXT REFERENCES sets(name),
  why TEXT, score REAL, shown_at TEXT NOT NULL, run_id TEXT REFERENCES runs(run_id), ranked_by TEXT NOT NULL);
CREATE INDEX shown_by_profile ON shown (profile, shown_at);
CREATE TABLE feedback (paper_id TEXT NOT NULL REFERENCES papers(id), profile TEXT NOT NULL,
  value TEXT NOT NULL CHECK (value IN ('useful','skip')), at TEXT NOT NULL, PRIMARY KEY (paper_id, profile));
CREATE TABLE usage (id INTEGER PRIMARY KEY, at TEXT NOT NULL, task TEXT NOT NULL, provider TEXT NOT NULL,
  model TEXT NOT NULL, in_tokens INTEGER NOT NULL, out_tokens INTEGER NOT NULL, cost_usd REAL, run_id TEXT);
CREATE INDEX usage_by_time ON usage (at);
```

**`dradar cost [--days N] [--json]`** (default 30, minimum 1): a rich table with Task, Model, Calls, Tokens in, Tokens out, Cost (4 decimals), then `Total $0.0123`. Copy:
- Empty: `No model calls in the last 30 days.`
- A row with only unpriced calls shows `not priced`; then a footnote: `2 calls used a model delta-radar has no price for. Add one under [llm.prices."<model>"] in config.toml.`
- `--json`: `{"days", "total_usd", "unpriced_calls", "rows"}`. `StoreError` prints its message and exits 1.

**Tests:** fresh database reaches version 1; reopening changes nothing; a failing migration rolls back fully; a newer database is refused; a claim with `verified = 1` and no `verified_by` is refused; deleting a card deletes its claims; two profiles can each hold a card for one paper; usage groups and filters by time; the three `cost` states and `--json`.

### 0.4c `llm.py` and the AI-credential tests
Create `src/delta_radar/llm.py`, `tests/test_llm.py`, `tests/test_no_ai_creds.py`. Add `anthropic`, `openai`, `httpx2` with `uv add`. Change ARCHITECTURE §7 (decision D1).

```python
class LLMError(Exception): ...               # message is safe to print: no key, no response body
class MissingKeyError(LLMError): ...
class ModelOutputError(LLMError): ...

class LLM:
    def __init__(self, config: LLMConfig, store: Store, *,
                 http_client: httpx2.Client | None = None) -> None: ...
    def complete_json(self, task: TaskName, system: str, user: str, schema: type[T], *,
                      run_id: str | None = None) -> T: ...      # T: TypeVar bound to BaseModel

def cost_usd(config: LLMConfig, model: str, in_tokens: int, out_tokens: int) -> float | None: ...
def ollama_models(http_client: httpx2.Client | None = None) -> list[str] | None: ...
```

**`complete_json`**
1. Call the provider. Log usage for every reply, including ones that are then rejected.
2. Parse with `schema.model_validate_json(text)`.
3. Invalid → one more call: the same system prompt, and the user text plus `\n\nYour previous answer was not valid: <field: message; …, max 500 chars>. Answer again with corrected JSON only.` Never replay the assistant turn. Invalid again → `ModelOutputError`.
4. Refused or cut off by the token limit → `ModelOutputError`, no retry.

**Client setup (both SDKs):** import the SDK inside the builder function, so `dradar --version` stays fast. Always pass `api_key` and `base_url`; `timeout=120.0`, `max_retries=3` (the SDK retries; write no retry loop). Never build a client without a key: a zero-argument `Anthropic()` would fall back to login tokens and saved profiles. A missing or empty key env var → `MissingKeyError("Set <NAME> in your shell. delta-radar reads it when it runs and never stores it.")`. For Ollama, and for a loopback `openai_compatible` server without `api_key_env`, pass `"not-needed"`. Any other `openai_compatible` host than `api.openai.com` needs `api_key_env` (`MissingKeyError` asks for it), so OpenAI's key is never sent elsewhere; a named variable is always used. A key starting with `sk-ant-oat` or `sk-ant-ort` is a Claude login token and is refused for every provider. The clients never follow redirects (`DefaultHttpxClient(follow_redirects=False)`): a redirect would send the prompt to another host.

Even with an explicit key, the SDKs still read some variables. While constructing the client, remove exactly these from `os.environ` and restore them in `finally`: `ANTHROPIC_CUSTOM_HEADERS`, `OPENAI_CUSTOM_HEADERS`, `OPENAI_ORG_ID`, `OPENAI_PROJECT_ID`, `OPENAI_ADMIN_KEY`. (Read from the current `_client.py` of anthropic-sdk-python and `lib/_client_auth.py` of openai-python.)

**Anthropic:** `client.messages.create(model=…, max_tokens=16000, system=…, messages=[…], output_config={"format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)}})`. No `temperature`, `thinking` or `effort`. Join the blocks with `type == "text"`; a reply can start with a thinking block. `end_turn` → parse · `refusal` → refused · `max_tokens` → cut off · anything else, including `schema_enforcement_failed` → invalid. Input tokens = `input_tokens` + cache creation + cache read. Docs: https://platform.claude.com/docs/en/build-with-claude/structured-outputs.

**OpenAI-compatible:** `client.chat.completions.create(model=…, messages=[system, user], response_format=…)`, no token limit (parameter names differ by provider). `json_object` mode also appends `\n\nAnswer with one JSON object that matches this JSON Schema:\n<schema>` to the system prompt; `json_schema` sends `{"type": "json_schema", "json_schema": {"name": schema.__name__, "schema": …}}`. `stop` → parse · `content_filter` → refused · `length` → cut off · else invalid. Missing usage → 0 tokens and cost `None`. Docs: https://console.groq.com/docs/structured-outputs, https://docs.ollama.com/api/openai-compatibility, https://aistudio.google.com/docs/openai.

**SDK errors → `LLMError`** (both SDKs use the same class names; most specific first):

| SDK error | Message |
|---|---|
| `AuthenticationError`, `PermissionDeniedError` | `<provider> refused the key in <NAME>.` |
| `NotFoundError` | `<provider> has no model called <model>.` |
| `RateLimitError` | `<provider> rate limit reached. Try again later.` |
| `APIConnectionError` (incl. timeout) | `Could not reach <provider>.` (Ollama: `Ollama isn't running on this machine.`) |
| `APIStatusError` | `<provider> returned HTTP <status>.` |

**Prices** (USD per million tokens, https://platform.claude.com/docs/en/about-claude/pricing): `claude-haiku-5-5` 0.10 / 0.50, and 0.50 / 2.50 when the prompt is over 100,000 tokens; `claude-haiku-4-5` 1 / 5; `claude-sonnet-5-6` and `claude-sonnet-5-5` 2 / 10; `claude-opus-5-6` and `claude-opus-5-5` 4 / 20. Order: `config.prices` → Ollama is 0.0 → this table when the provider is `anthropic` → `None`. Never show an unknown price as $0.

**`ollama_models`**: GET `http://localhost:11434/api/tags`, 0.5 s timeout, own client with `trust_env=False`; returns model names, or `None` on any connection error or unexpected body.

**`tests/test_llm.py`**: pass `httpx2.Client(transport=httpx2.MockTransport(handler))`. Do not use `respx`; it only patches `httpx`, so SDK traffic would go past it. Cover, for Anthropic and one `json_object` and one `json_schema` provider: valid reply; invalid then valid (2 calls, 2 usage rows); invalid twice; refusal; cut off; thinking block first; each row of the error table (use `max_retries=0` through a private constructor argument or patch); unknown price logged as `None`; the fake key never appears in any exception text.

**`tests/test_no_ai_creds.py`** (`pytestmark = pytest.mark.agent`)
- Grep part: no file under `src/`, `skill/`, `templates/`, `.github/` (those that exist) contains `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_AUTH_TOKEN`, `.credentials.json`, `auth.json`, `oauth_creds.json`, `.config/anthropic`; no file under `src/` uses `subprocess`, `os.system` or `os.popen`. One self-check runs the scanner on a temporary file that must be flagged.
- Wire part: set `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_PROFILE`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_CUSTOM_HEADERS` (with an `Authorization` line), `CLAUDE_CODE_OAUTH_TOKEN`, `OPENAI_ORG_ID`, `OPENAI_PROJECT_ID`, `OPENAI_ADMIN_KEY`, `OPENAI_BASE_URL` and `OPENAI_CUSTOM_HEADERS` to canary values. For every provider, record the request: no canary in the URL, headers or body; the host is the configured one; `Authorization` is exactly `Bearer <configured key>`. The environment is unchanged afterwards.

The runtime audit-hook part stays in 2.5, as BUILD_PLAN says.

### 0.5 Prove the Claude Code guards
Create `tests/test_hooks.py`: run each script with JSON on stdin through `subprocess`, with a fake `uv` executable first on PATH (so the Stop hook never starts pytest inside pytest).

| Hook | Case → exit code |
|---|---|
| `guard.sh`, Write/Edit | `eval/labels/a.json`, `.env`, `.env.local`, `.claude/settings.json`, `.claude/hooks/x.sh` → 2; `.env.example`, `src/a.py` → 0 |
| `guard.sh`, Bash | `uv run dradar eval label`, `echo x > eval/labels/a` → 2; `cat eval/labels/a` → 0; invalid JSON → 2 |
| `format.sh` | `.py` path → 0 and the fake `uv` received `ruff format`; `.md` path → 0 and `uv` not called |
| `stop-check.sh` (temporary git repo) | `stop_hook_active` true → 0; no changed `.py` → 0; failing ruff → 2; failing pytest → 2; pytest exit 5 → 0 |

Then trigger each once for real **from the main session** (the `Stop` event is for the main agent; subagents raise `SubagentStop`), and paste the output: write a badly formatted scratch `.py` and show it was reformatted; try to Write `eval/labels/probe.txt` and show the block; leave a lint error in the scratch file, end the turn, show the Stop hook's message; delete the scratch file.

**Two gaps found in `guard.sh` (only Shrey can edit it; decision D7):**
1. `ls eval/labels; touch eval/labels/x` passes, because the read-only list only checks how the command starts. Fix, line 34: add `*";"*|*"&"*|*"|"*|*'$('*|*'`'*` to the blocked patterns.
2. `NotebookEdit` sends `notebook_path`, which the script does not read. Fix, line 9: `ti.get("file_path") or ti.get("notebook_path") or ti.get("command") or ""` (confirm the field name in the Claude Code tools reference).

If applied, add both as test cases that expect 2. If not, leave them out and record the gap in `TASKS.md`.

## 3. Decisions
**D1 to D3 change the approved dependency list; Shrey approved them.**

- **D1. HTTP library: `httpx2` replaces `httpx`; drop `respx`.** Current `anthropic` (2.x) and `openai` (3.x) both run on `httpx2`, the Pydantic-maintained successor. `respx` patches only `httpx`, so tests would silently stop covering the SDKs, and the no-leak test depends on seeing every request. `httpx2.MockTransport` does the job with no extra package. It is already installed through both SDKs. Alternative: keep `httpx` for sources and run two HTTP stacks; rejected.
- **D2. Do not add `pydantic-settings`, `tenacity` or `keyring` yet.** `tomllib` plus pydantic covers config, and the SDKs retry. `keyring` waits for `dradar init` (2.4), the first place a user could store a key; its "service name is `delta-radar`" test moves with it. Until then keys come from environment variables. delta-radar never loads a project's `.env`.
- **D3. A YAML parser is missing from the approved list.** `.delta/profile.yaml` and `techniques.yaml` need one. Pick: `pyyaml`, `safe_load` only, added in Phase 2. Not needed in Phase 0.
- **D4. Cards belong to a paper and a profile.** ARCHITECTURE §5 keys cards by paper only, but "what to try" is written for one profile, so a second profile would see the first one's advice. `cards` gets `profile`; `claims` points to the card. `usage` gets `run_id`, which Phase 4's "cost per run logged" needs.
- **D5. No config file means basic mode.** Nothing goes to a model until the user chooses one.
- **D6. Few third-party actions.** Only checkout, setup-uv and CodeQL. The scanners run as pinned command-line tools, so CI and `/security-gate` run the same commands.
- **D7. Patch `guard.sh`?** Pick: yes, before 0.5. Claude Code's docs say the sandbox is not a security boundary, so the hook matters.
- **D8. Canaries are allowlisted by marker, not by folder.** A real key pasted into `tests/fixtures/` is still caught. Canary values from 2.5 on must contain `DRADARCANARY`.
- **D9. Full-text search tables arrive in 3.4** as migration 2, with the code that uses them.

No new skill, plugin or MCP server is needed.

## 4. Risks
| Risk | Caught by |
|---|---|
| A login token or gateway header reaches a provider through SDK environment variables | Wire test in 0.4c with canaries in every known variable |
| A test talks to the real network without anyone noticing | Socket block in `conftest.py` from 0.2 on |
| Vendored skills turn lint, SAST or CodeQL red | Excludes in 0.2 and 0.3; the first CI run shows it |
| The sandbox blocks tool downloads (npm for pyright, Python builds) | Shrey's one-time setup steps in §2 |
| An action SHA was copied wrong | `gh api` re-check in 0.3; zizmor online audit |
| Prices or model IDs change | Unknown price shows as "not priced"; users can override in config |

## 5. Out of scope
`dradar init`, `doctor`, profiles, keyring, sources, embeddings, prompts, prompt caching and batches, email settings, `release.yml`, coverage thresholds, the runtime audit-hook test, and any live API call.

**Note for Phase 3:** PROMPTS §3 asks for a top-level JSON array. JSON mode returns objects, so the rerank schema must be `{"items": [...]}`, which also matches the agent-mode tool.
