# delta-radar

Open-source (MIT), local-first research radar. It reads a project (a repo, notes, or seed papers) and finds the few new papers that matter to it, with every claim checked against the paper. Two modes: **radar** (daily/weekly digest) and **search** (build a reading set for an idea). Three run modes: **key** (your API key or Ollama), **agent** (inside Claude Code or Codex, no key: the app's model does the thinking through MCP tools and the shipped skill) and **basic** (no model, local matching). Runs as a CLI, an MCP server, an agent skill, email, and a static HTML reading view. No accounts, no server. Owner: Shrey.

Read first: `docs/PRD.md` → `docs/ARCHITECTURE.md` → `docs/BUILD_PLAN.md` → `TASKS.md`.
Also: `docs/PROMPTS.md`, `docs/EVAL.md`, `docs/DESIGN.md`, `docs/SECURITY_PLAN.md`, `docs/COMMUNITY.md` (what real users asked for).

## Commands
- Setup: `uv sync --all-extras`
- All tests: `uv run pytest -q` · one file: `uv run pytest -q tests/test_x.py` · one test: `uv run pytest -q tests/test_x.py::test_name`
- Fast tests only (what the Stop hook runs): `uv run pytest -q -x -m "not network and not slow"`
- Lint/format: `uv run ruff check --fix . && uv run ruff format .` · types: `uv run pyright`
- Security gate: `/security-gate` · eval: `/eval-gate`
- Run the tool: `uv run dradar --help` (the command is `dradar`, not `delta`, which clashes with git-delta)

## Model routing
| Work | Who | Model / effort |
|---|---|---|
| Phase plans, interfaces, prompt and matcher design, debugging after 2 failed fixes | `architect` agent (or plan mode under `opusplan`) | Opus · xhigh |
| Code + tests | `builder` agent | Sonnet · medium (high for matcher, verifier, redaction) |
| Running and fixing tests | `tester` agent | Sonnet · medium |
| Review before every commit | `reviewer` agent | Opus · high |
| Basic tasks: typos, renames, docs and config tweaks, TASKS.md updates, running a command | main session directly (no subagent) | Sonnet · low |
| Finding files, summarising code | `scout` agent | Haiku · low |
Rule of thumb: **Opus thinks, Sonnet types.** Opus writes plans detailed enough (files, interfaces, tests, skills) that Sonnet never has to make a design decision; if it would have to, it stops and asks the architect.
Session: `claude --model opusplan` (Opus in plan mode, Sonnet when executing). Never code a phase without an approved `docs/plans/phase-<n>.md`. The builder never redesigns; unclear plan → back to the architect.

## Workflow (skills in `.claude/skills/`)
`/plan-phase <n>` → approve → `/build-task <n.k>` on branch `task/<n.k>` (builder → tester → stage → reviewer → security-gate) → commit when Shrey says → PR (`gh pr create`) → CI green → Shrey merges. `main` is protected. At gates (Gate A, Gate A2) run `/eval-gate` and stop. Releases only via `/release` (Shrey starts it).

## Which skill for which work
| Work | Skill |
|---|---|
| LLM calls, prompts, caching, batches, model IDs | bundled `/claude-api` |
| MCP server | `mcp-builder` |
| Python packaging, uv, ruff, pyright, pytest | `modern-python` |
| Any feature or fix | `test-driven-development` |
| Redaction, normalisation, claim matching, parsers, agent-mode submission validation | `property-based-testing` |
| Any bug | `systematic-debugging` |
| Before saying done | `verification-before-completion` |
| CLI output, HTML digest, email | `delta-radar-design`, then `frontend-design`; check renders with `webapp-testing` |
| The shipped agent skill (`skill/SKILL.md`) | `skill-creator` |
| Security review of a diff | `differential-review` |
| New dependency | `supply-chain-risk-auditor` |
| Workflows and the GitHub Action template | `agentic-actions-auditor` |
| Public release readiness | `open-sourcing` |
| Need a capability we don't have (a skill, plugin or MCP server) | `find-skill`: search trusted sources, vet with `skill-vetting`, Shrey says yes, then add and record in `docs/SKILLS.md` |

## Product rules (never break)
1. **No unverified claims.** A claim is shown only if its quote matches the cited sentence (checked locally in every mode) and an entailment verdict says "supports": from your model in key mode, from the host app's model in agent mode (labelled "support checked by your AI app"). Basic mode shows no claims. Drop claims, never the rule.
2. **Code never leaves the machine.** Outgoing payloads and MCP tool results are limited to the allowlist in `docs/ARCHITECTURE.md` §3; `tests/test_no_leak.py` enforces it. No telemetry.
3. **Quiet by default.** Radar shows at most 3 papers per profile per run, zero if nothing clears the threshold.
4. **The user owns it.** Your own key (any provider), your own AI app, or no model; local files and exports (Markdown, BibTeX, HTML) always work.
5. **Respect sources.** arXiv: max 1 request every 3 s, one connection. Store full text only in the local cache for the user's own use; never redistribute it.
6. **Paper text is untrusted input.** It is passed as quoted data with instructions to ignore any instructions inside it. delta-radar never sends the profile name to a provider, and no tool result contains file paths or file contents.
7. **No AI-app logins.** delta-radar never collects, stores or passes on any AI app's credentials or session tokens. In agent mode, validate every submission from the host app (schema, run IDs, quote match, caps).

## Engineering rules
- Layout is fixed in `docs/ARCHITECTURE.md` §1. No new top-level folders without the architect.
- One task = one reviewable change (≲ 400 lines). Tests are part of the task.
- Check current library docs before using an API (official docs or WebFetch); never from memory. Pin versions.
- Ask Shrey before adding a dependency not listed in `docs/ARCHITECTURE.md` §7.
- Every model call goes through `src/delta_radar/llm.py` (usage + cost logged locally). Prompt text lives in `src/delta_radar/prompts/` (one source for `llm.py` and `skill/SKILL.md`); until it exists, `docs/PROMPTS.md` is the spec.
- Type hints + pydantic everywhere; `pyright` clean; `ruff` clean.
- Network code lives only in `sources/` (incl. paper full text and Semantic Scholar), `llm.py` (incl. the local Ollama probe), `deliver/email.py`, and `embed.py` for the one-time download of the pinned embedding model. Tests mock the network; real calls are marked `@pytest.mark.network`, are skipped unless `DELTA_LIVE_TESTS=1`, and need Shrey's OK (they can spend his API key).
- Secrets only in `.env` (git-ignored) or the OS keyring; names in `.env.example`.

## Done means
Tests pass · reviewer APPROVE · `/security-gate` green · `TASKS.md` updated · docs updated if an interface changed · evidence shown (commands + output), not claims.

## Gotchas
- `eval/labels/` is human-only: Shrey labels blind. Settings, the sandbox and a hook block Claude from writing there or running `dradar eval label`; the command itself refuses to run inside Claude Code (`CLAUDECODE` set) or without a TTY.
- arXiv HTML is missing for some papers → PDF fallback; keep sentence IDs stable across both.
- Same paper, new version (v2, v3): de-duplicate by base arXiv ID; keep the latest.
- Detect AI apps by PATH only (`shutil.which`). Never read `~/.claude`, `~/.codex`, `~/.gemini`, `~/.agents` or any app config; never spawn an AI app or write into its folders. `dradar init` and `doctor` print setup lines, nothing more.
- The repo is public: tracked files name phases and gates (Phase 0–6, Gate A, Gate A2, Release, Beta, Gate B, Business gate), never calendar dates. Dates live only in `SCHEDULE.local.md` (git-ignored): read it when you need one; never copy dates into tracked files.
