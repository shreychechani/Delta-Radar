# delta-radar — Architecture

Principles: local-first; no server, no accounts; cheap filtering before any model call; the model sees only allowlisted fields; boring, pinned dependencies. Check the current docs of each library before use and pin exact versions.

## 1. Repository layout (fixed)
```
delta-radar/
├─ CLAUDE.md  README.md  TASKS.md  LICENSE  CONTRIBUTING.md  SECURITY.md  CODE_OF_CONDUCT.md
├─ pyproject.toml  uv.lock  .env.example  .gitignore  .editorconfig  .worktreeinclude
├─ .claude/            agents, skills, rules, hooks, settings.json
├─ .github/            workflows (ci, security, release), ISSUE_TEMPLATE, dependabot.yml
├─ docs/               PRD, DECISION, ARCHITECTURE, BUILD_PLAN, EVAL, PROMPTS, DESIGN, SECURITY_PLAN, COMMUNITY, SKILLS, plans/
├─ src/delta_radar/
│   ├─ cli.py             typer app `dradar`: init, profile, fetch, radar, search, sets, set, history, find, paper, open, ask, useful, skip, cost, mcp, eval (run | label | report)
│   ├─ config.py          ~/.config/delta/config.toml + .delta/profile.yaml (pydantic models)
│   ├─ store.py           SQLite at ~/.cache/delta/delta.db (schema §5), migrations by version number
│   ├─ llm.py             the ONLY model client: providers, per-task models, retries, JSON mode, usage log
│   ├─ embed.py           fastembed bge-small-en-v1.5 (384-d), CPU, cached by content hash
│   ├─ taxonomy/          techniques.yaml, loader, IDF
│   ├─ profile/           repo_scan.py (deps/imports/configs/README), notes.py, seeds.py (arXiv IDs, BibTeX), build.py
│   ├─ sources/           base.py (plugin protocol §8), arxiv.py (metadata, search, full_text: HTML→PDF fallback), hf_daily.py, semantic_scholar.py (search + eval baseline)
│   ├─ match/             candidates.py (no-LLM score), rerank.py, threshold.py
│   ├─ search/            expand.py (query expansion), collect.py, themes.py
│   ├─ cards/             sentences.py, generate.py, verify.py   (full text comes from Source.full_text)
│   ├─ briefing.py        weekly BYOK briefing from verified claims only
│   ├─ redact.py          strips code blocks, paths, identifiers, secret patterns
│   ├─ deliver/           terminal.py, markdown.py, html.py (+ templates/), email.py
│   ├─ mcp_server.py      MCP tools (stdio), official Python SDK
│   └─ eval/              baselines.py (bm25, semantic scholar), label.py, report.py
├─ skill/SKILL.md         the agent skill we ship (instructions only)
├─ templates/github-action/radar.yml
├─ eval/                  repos.yaml, ideas.yaml, labels/ (human-only), REPORT.md
└─ tests/                 unit, property (hypothesis), test_no_leak.py, fixtures/ (fixture repo + cached papers)
```

## 2. Flows
**Radar:** sources.fetch_new(since last run) → store → embed new abstracts → match.candidates (overlap·IDF + cosine(profile, abstract) + max cosine(seed papers) + boosts) → top ~20 → match.rerank (LLM, JSON {score 0–2, why}) → threshold, max 3 → cards for picks (full text via `source.full_text`) → history → deliver (terminal, Markdown, HTML, optional email + weekly briefing).

**Search:** idea text → search.expand (LLM → 3–6 queries; from the idea text only) → sources.search(query, window) (arXiv API; Semantic Scholar optional) → de-dupe → candidates → rerank (top ~60 → keep N) → search.themes (LLM groups into 3–5 themes) → cards (lazy: generated when opened, or `--cards`) → saved set → deliver.

**Ask:** question → redact → profile terms for `--file` (local scan only) → search recent cache (+ arXiv search) → rerank → cards.

**Eval labelling:** `dradar eval label` refuses to run when the `CLAUDECODE` environment variable is set or stdin is not a TTY, so only a human at a terminal can write `eval/labels/`.

## 3. What leaves the machine (allowlist, enforced by `tests/test_no_leak.py`)
| Destination | Allowed fields |
|---|---|
| arXiv, Hugging Face, Semantic Scholar | category names, search queries generated from the user's idea text or profile terms, paper IDs |
| The user's chosen LLM provider | profile technique terms, the user's own notes/focus text, seed paper titles, trusted author/venue names the user chose, the idea text, the redacted question, paper text |
| User's email provider (optional) | the rendered digest |
Never: file contents, file paths or names, function/class names, repo name, the profile name (it may be a repo name), git remote, environment variables.
The embedding model is downloaded once from its pinned source (`embed.py`) and cached; no user data is sent. The test runs the full pipeline on `tests/fixtures/sample_repo` with a recording transport and asserts every outgoing request body matches the allowlist (and contains none of a list of canary strings planted in the fixture code).

## 4. Configuration
- `~/.config/delta/config.toml`: provider (`anthropic` | `openai_compatible` | `groq` | `ollama`), base URL, API-key **env var name** (never the key), models per task (`rerank`, `verify`, `card`, `expand`, `briefing`), arXiv categories, cadence (`daily` | `weekly` + weekday), email settings (env var names), registered profiles.
- `.delta/profile.yaml` per project: name, techniques + weights, notes, notes_files, seeds (arXiv IDs or BibTeX path), trusted authors/venues, threshold override, max picks.
- Defaults: small model for rerank/verify/expand (e.g. Claude Haiku), stronger model only for card text and the briefing; a documented `ollama` preset.

## 5. Storage (SQLite)
`papers(id PK base arXiv id, version, source, title, abstract, authors, categories, published, code_url, fetched_at)` · `embeddings(paper_id, model, vector BLOB)` · `sentences(paper_id, sid, section, text)` · `cards(paper_id, json, model, created_at)` · `claims(paper_id, idx, text, sid, quote, verified, reason)` · `shown(id, paper_id, profile, mode radar|search|ask, set_name, why, score, shown_at)` · `feedback(paper_id, profile, value useful|skip, at)` · `sets(name, idea, created_at, params_json)` · `usage(at, task, provider, model, in_tokens, out_tokens, cost_usd)` · FTS5 virtual table over papers + shown.why + notes.
Cache is personal; nothing in it is uploaded or shared.

## 6. MCP tools
`delta_radar(profile?)`, `delta_search(idea, window_years?, max_papers?)`, `delta_ask(question, file?)`, `delta_paper(arxiv_id)`, `delta_history(query?, since?)`, `delta_feedback(arxiv_id, value)`, `delta_profile(name?)`. Redaction runs before any network call. Tool descriptions say plainly what is sent where.

## 7. Dependencies (approved list; anything else → ask Shrey)
Runtime: `typer`, `rich`, `pydantic`, `pydantic-settings`, `httpx`, `feedparser`, `fastembed`, `numpy`, `rapidfuzz`, `pysbd`, `pymupdf`, `selectolax` (HTML parsing), `jinja2` (HTML/email templates, autoescape on), `rank-bm25` (baseline), `bibtexparser`, `keyring`, `mcp` (official SDK), `anthropic`, `openai` (for OpenAI-compatible providers incl. Groq/Ollama), `tenacity`.
Dev: `pytest`, `pytest-cov`, `hypothesis`, `respx` (mock httpx), `ruff`, `pyright`, `pre-commit`, `pip-audit`, `playwright` (HTML screenshot checks only).
Check each one's licence, maintenance and current version with `supply-chain-risk-auditor` before adding.

## 8. Source plugin protocol
```python
class Source(Protocol):
    name: str
    def fetch_new(self, since: datetime, categories: list[str]) -> Iterable[Paper]: ...
    def search(self, query: str, window: tuple[date, date], limit: int) -> Iterable[Paper]: ...
    def full_text(self, paper_id: str) -> FullText | None: ...   # cached locally, personal use only
    rate_limit_seconds: float                                    # arXiv: 3.0
```
Sources register via an entry point group `delta_radar.sources` so third parties can ship one as a separate package.
