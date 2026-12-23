# delta-radar — Build plan

Workflow per phase: `/plan-phase <n>` (architect, Opus) → Shrey approves → `/build-task <n.k>` per task (builder → tester → reviewer → security-gate) → commit. The architect turns each phase below into `docs/plans/phase-<n>.md`.

Order: Phase 0 → Phase 1 → Phase 2 → Phase 3 → Phase 4 → **Gate A** (key mode) → Phase 5 → Phase 6 → **Gate A2** (agent mode) → **Release** v0.1.0 → **Beta** → **Gate B** (about 2 weeks after the beta). Run modes: key (own API key or Ollama), agent (inside Claude Code or Codex, no key), basic (no model); see PRD §5.0. This file names phases and gates only; dates are not tracked in the repo.

## Phase 0 — Foundations
- 0.1 Confirm the names: package `delta-radar` free on PyPI, and command `dradar` doesn't clash with a common tool (PyPI, Homebrew, apt, npm). If either clashes, propose 2 alternatives and stop for Shrey. (`delta` was rejected: it clashes with git-delta.)
- 0.2 `pyproject.toml` (uv, Python ≥ 3.11, src layout, `dradar` entry point), ruff, pyright, pytest + markers (`network`, `slow`, `injection`, `agent`; network tests skipped unless `DELTA_LIVE_TESTS=1`), pre-commit (ruff, gitleaks), `.gitleaks.toml` allowlisting fake canary values by their `DRADARCANARY` marker, wherever they are (not by folder).
- 0.3 CI: `ci.yml` (lint, types, tests on Linux/macOS, Python 3.11–3.13) and `security.yml` (gitleaks, semgrep, pip-audit, zizmor, CodeQL with `if: github.event.repository.private == false`) per SECURITY_PLAN.md. Pin every action to a commit SHA. Work on a branch and open the first PR to prove CI runs on `pull_request`.
- 0.4 `config.py` (incl. `mode = key | agent | basic`), `store.py` (schema v1 incl. the `runs` table and the `ranked_by`, `written_by`, `verified_by` columns, + migration runner), `llm.py` (providers incl. `gemini` via its OpenAI-compatible endpoint, JSON mode, retries, usage log, local Ollama probe), `dradar cost`, and the grep part of `tests/test_no_ai_creds.py`.
- 0.5 Prove the Claude Code guards: trigger each hook once (format, stop check, label guard) and show the output.
- Accept: CI green on a PR; `uv run dradar --version`; `llm.py` stubbed-provider tests; usage logged.

## Phase 1 — Papers in
- 1.1 `sources/base.py` protocol + registry (entry points).
- 1.2 `sources/arxiv.py`: fetch_new (API), search (API), polite rate limiter (3 s, one connection), version de-dup, retries.
- 1.3 `sources/hf_daily.py` (optional signal) + code-link detection.
- 1.4 `embed.py` (pinned model, downloaded once, cached); backfill command `dradar fetch --days 30`.
- Accept: 30-day backfill works; re-run is a no-op; tests use recorded fixtures, no live network.

## Phase 2 — Profiles
- 2.1 `taxonomy/techniques.yaml` (~250 terms incl. bio-ML basics) + IDF from the cache.
- 2.2 `profile/repo_scan.py` (Python deps/imports/configs/README; TS/JS imports) → signals → techniques. Skips AI-app folders (`.claude`, `.codex`, `.gemini`, `.agents`, `.cursor`).
- 2.3 `profile/notes.py`, `profile/seeds.py` (arXiv IDs, BibTeX), trusted authors/venues.
- 2.4 `dradar init` + `dradar profile` (show; you edit the file by hand); `.delta/profile.yaml`. `agent/modes.py` (mode detection: which key env var names are set, never their values; installed AI apps by `shutil.which` only) and the "How do you want to run it?" question (key / agent / basic) with the matching next step printed. Nothing is written into another app's config.
- 2.5 `redact.py` (property tests) + `tests/test_no_leak.py` with canaries in a sample project written by `tests/sample_repo.py`; the runtime part of `tests/test_no_ai_creds.py` (a `sys.addaudithook` test in a subprocess with a fake HOME: nothing is opened under AI-app folders during `init`; the same test is extended in 3.5 for key-mode and basic-mode radar runs, in 6.1 for the full agent-mode tool loop and `delta_ask(file)`, and in 6.7 for `doctor`). `repo_scan` (2.2) skips AI-app folders.
- Accept: on 5 real repos the technique lists look right to Shrey; no-leak test passes.

## Phase 3 — Radar
- 3.1 `match/candidates.py` (overlap·IDF, cosine, seed similarity, boosts; weights in config).
- 3.2 `match/rerank.py` (PROMPTS §3) + threshold + max 3.
- 3.3 `dradar radar` (terminal + Markdown), cadence (daily/weekly), `--days`.
- 3.4 `shown` + feedback (`useful`/`skip`), `dradar history` + `dradar find` (FTS5).
- 3.5 Basic-mode output: `dradar radar` with no model configured prints the top matches by local score (ranked abstracts plus the matched terms), headed "matched locally, not AI-ranked (basic mode)", with no cards and no claims. Max 3 and the empty state still apply.
- Accept: cached run ≤ 60 s; quiet run prints the empty state; history finds a paper by a word in its why-line.

## Phase 4 — Verified cards
- 4.1 `sources/arxiv.py` `full_text` (arXiv HTML → sections; PDF fallback) into the local cache only.
- 4.2 `cards/sentences.py` stable IDs (property tests: same input → same IDs).
- 4.3 `cards/generate.py` (PROMPTS §1) for shown papers only.
- 4.4 `cards/verify.py` (quote match + entailment, PROMPTS §2); fallback when < 2 claims.
- 4.5 `dradar paper <id>`.
- Accept: 30 hand-checked claims, 0 unsupported shown; cost per run logged.

## Gate A — Evaluation (EVAL.md)
Runs in key mode, with basic mode as an extra list. Baselines, blind labelling (`dradar eval label`), report. Stop and show Shrey the numbers. Do not start Phase 5 until it passes or Shrey decides after the fixes list.

## Phase 5 — Search mode + reading view
- 5.1 `search/expand.py`, `search/collect.py`, `search/themes.py`; `dradar search`, `dradar sets`, `dradar set show`. Basic-mode search: queries built locally from the idea words, a ranked list, no themes.
- 5.2 `deliver/html.py` + templates (DESIGN.md): radar, set, history; `dradar open`; screenshot checks at 375 px and 1280 px, light/dark.
- 5.3 Exports: Markdown, BibTeX, HTML.
- 5.4 Weekly briefing in key mode (PROMPTS §5; the agent-mode briefing arrives with 6.1) + `deliver/email.py` (SMTP/Resend, user credentials; key and basic modes only, no `dradar send` in v1).
- Accept: a search set for 3 test ideas in ≤ 3 min each; HTML passes the DESIGN.md checks.

## Phase 6 — Where people already work
- 6.1 `mcp_server.py` with both tool sets, 16 tools in total: the 7 key-mode tools and the 9 agent-mode tools (ARCHITECTURE §6), registered by mode; `dradar mcp --eval` (serves Gate A's frozen window for Gate A2). The `agent/` package gets `session.py`, `validate.py` and `apps.py`. Property tests (`-m agent`) for `validate.py`: malformed input, IDs outside the run, oversized fields, injected HTML and markdown, quotes that don't match. Result caps (≤ 32,000 chars per tool result), `tests/test_no_leak.py` extended to MCP tool results. Setup lines for Claude Code and Codex; the key-mode tools also work in any stdio MCP app (e.g. Cursor). The Phase 6 plan splits this item into several tasks.
- 6.1 decision (before the submit tools are built): Decide whether to merge the submit tools into one `delta_submit` tool with a `kind` field, to cut the tool count. Measure the tool-description size in Claude Code and Codex first. (If merged, the 16-tool count in PRD §5.7 and ARCHITECTURE §6 changes with it.)
- 6.1 open items for the Phase 6 plan: (a) how the host gets candidates beyond the first batch of 20 (a next-batch return from `delta_submit_ranking`, or a cap on `k` and on the search shortlist); (b) what an agent tool returns when fetching or embedding would exceed the 45 s budget (for example a "preparing, call again" status, or requiring `dradar fetch` first); (c) which command mixes the Gate A2 lists with the stored ones (`eval-gate`, step 2).
- 6.2 `skill/SKILL.md` written with `skill-creator` (instructions only, no scripts): when to use delta-radar, then the agent-mode loop step by step, the prompt specs (generated from `src/delta_radar/prompts/`, `tests/test_skill_prompts.py`), the untrusted-text rule, "only claims from the given sentences", "if a tool returns an error, fix the submission, don't work around validation". `dradar skill` prints it. Trigger tests in Claude Code and Codex.
- 6.3 `dradar ask` with redaction.
- 6.4 `templates/github-action/radar.yml` (audited with `agentic-actions-auditor` and zizmor). Key mode or basic mode only; it never uses `CLAUDE_CODE_OAUTH_TOKEN` or any other AI-app login.
- 6.5 README (pitch; 60-s demo GIF; data statement; the "Which mode is for me?" table and the Gemini free-tier note from DESIGN.md; eval results incl. losses, Gate A and Gate A2; provider setup), CONTRIBUTING (how to add a source plugin), `open-sourcing` readiness check. The README makes no agent-mode promise beyond Claude Code and Codex.
- 6.6 `release.yml`: build on tag `v*`, publish with PyPI Trusted Publishing from the protected `release` environment (no tokens); SHA-pinned actions; audited with zizmor + `agentic-actions-auditor`.
- 6.7 `dradar doctor`: prints the run mode, the providers found (env var names only), AI apps found on PATH, and warnings (for example `ANTHROPIC_API_KEY` set while using Claude Code with a subscription; exact text in DESIGN.md). It prints setup lines and never writes into another app's config.
- Accept: fresh machine → install → first result < 5 min; MCP tools work in Claude Code and Codex.

## Gate A2 — Agent mode (EVAL.md part D)
Runs after Phase 6 and before the release. Shrey drives Claude Code with the skill and `dradar mcp --eval` on the same 10 profiles; the agent-mode lists are stored with host app, model and version, then labelled blind among the stored key-mode, basic-mode and baseline lists. Codex gets the reduced check (25 claims, trigger tests, one full loop on 3 profiles). Stop and show Shrey the numbers. If a claim fails, agent mode is turned off in v0.1.0; if only precision fails, it ships as "preview".

## Release — v0.1.0
Release v0.1.0 via `/release` (after Shrey sets up the PyPI pending publisher and the GitHub `release` environment, START_HERE §7, and after Gate A2). The beta follows the release; Gate B is about 2 weeks after the beta. Before tagging, `/release` reads the Gate A2 result in `eval/REPORT.md` and confirms agent mode ships as EVAL.md part D requires: on, labelled "preview", or off (the `release` skill gets this check in the release task).

## Later (each needs Shrey's go)
bioRxiv/medRxiv source (v1.1, with community help) · agent mode in more apps (Antigravity CLI, Cursor) once each is tested · a local entailment model · Obsidian/Notion export · prediction ledger · reading/quiz mode · lab mode · hosted index (metadata + verified claims only).
