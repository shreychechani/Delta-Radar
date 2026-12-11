# delta-radar — Build plan

Workflow per phase: `/plan-phase <n>` (architect, Opus) → Shrey approves → `/build-task <n.k>` per task (builder → tester → reviewer → security-gate) → commit. The architect turns each phase below into `docs/plans/phase-<n>.md`.

Calendar (~3 h/day): P0 11–12 Dec · P1 13–14 · P2 15–17 · P3 18–20 · P4 21–23 · **Gate A** 24–27 · P5 28–31 · P6 1–7 Jan · public beta 8 Jan · **Gate B** ~25 Jan.

## Phase 0 — Foundations
- 0.1 Confirm the names: package `delta-radar` free on PyPI, and command `dradar` doesn't clash with a common tool (PyPI, Homebrew, apt, npm). If either clashes, propose 2 alternatives and stop for Shrey. (`delta` was rejected: it clashes with git-delta.)
- 0.2 `pyproject.toml` (uv, Python ≥ 3.11, src layout, `dradar` entry point), ruff, pyright, pytest + markers (`network`, `slow`, `injection`; network tests skipped unless `DELTA_LIVE_TESTS=1`), pre-commit (ruff, gitleaks), `.gitleaks.toml` allowlisting the fake canary values in `tests/fixtures/` only.
- 0.3 CI: `ci.yml` (lint, types, tests on Linux/macOS, Python 3.11–3.13) and `security.yml` (gitleaks, semgrep, pip-audit, zizmor, CodeQL with `if: github.event.repository.private == false`) per SECURITY_PLAN.md. Pin every action to a commit SHA. Work on a branch and open the first PR to prove CI runs on `pull_request`.
- 0.4 `config.py`, `store.py` (schema v1 + migration runner), `llm.py` (providers, JSON mode, retries, usage log), `dradar cost`.
- 0.5 Prove the Claude Code guards: trigger each hook once (format, stop check, label guard) and show the output.
- Accept: CI green on a PR; `uv run dradar --version`; `llm.py` stubbed-provider tests; usage logged.

## Phase 1 — Papers in
- 1.1 `sources/base.py` protocol + registry (entry points).
- 1.2 `sources/arxiv.py`: fetch_new (API/RSS), search (API), polite rate limiter (3 s, one connection), version de-dup, retries.
- 1.3 `sources/hf_daily.py` (optional signal) + code-link detection.
- 1.4 `embed.py` (pinned model, downloaded once, cached); backfill command `dradar fetch --days 30`.
- Accept: 30-day backfill works; re-run is a no-op; tests use recorded fixtures, no live network.

## Phase 2 — Profiles
- 2.1 `taxonomy/techniques.yaml` (~250 terms incl. bio-ML basics) + IDF from the cache.
- 2.2 `profile/repo_scan.py` (Python deps/imports/configs/README; TS/JS imports) → signals → techniques.
- 2.3 `profile/notes.py`, `profile/seeds.py` (arXiv IDs, BibTeX), trusted authors/venues.
- 2.4 `dradar init` + `dradar profile` (show/edit); `.delta/profile.yaml`.
- 2.5 `redact.py` (property tests) + `tests/test_no_leak.py` with canaries in `tests/fixtures/sample_repo`.
- Accept: on 5 real repos the technique lists look right to Shrey; no-leak test passes.

## Phase 3 — Radar
- 3.1 `match/candidates.py` (overlap·IDF, cosine, seed similarity, boosts; weights in config).
- 3.2 `match/rerank.py` (PROMPTS §3) + threshold + max 3.
- 3.3 `dradar radar` (terminal + Markdown), cadence (daily/weekly), `--days`.
- 3.4 `shown` + feedback (`useful`/`skip`), `dradar history` + `dradar find` (FTS5).
- Accept: cached run ≤ 60 s; quiet run prints the empty state; history finds a paper by a word in its why-line.

## Phase 4 — Verified cards
- 4.1 `sources/arxiv.py` `full_text` (arXiv HTML → sections; PDF fallback) into the local cache only.
- 4.2 `cards/sentences.py` stable IDs (property tests: same input → same IDs).
- 4.3 `cards/generate.py` (PROMPTS §1) for shown papers only.
- 4.4 `cards/verify.py` (quote match + entailment, PROMPTS §2); fallback when < 2 claims.
- 4.5 `dradar paper <id>`.
- Accept: 30 hand-checked claims, 0 unsupported shown; cost per run logged.

## Gate A — Evaluation (EVAL.md)
Baselines, blind labelling (`dradar eval label`), report. Stop and show Shrey the numbers. Do not start Phase 5 until it passes or Shrey decides after the fixes list.

## Phase 5 — Search mode + reading view
- 5.1 `search/expand.py`, `search/collect.py`, `search/themes.py`; `dradar search`, `dradar sets`, `dradar set show`.
- 5.2 `deliver/html.py` + templates (DESIGN.md): radar, set, history; `dradar open`; screenshot checks at 375 px and 1280 px, light/dark.
- 5.3 Exports: Markdown, BibTeX, HTML.
- 5.4 Weekly briefing (PROMPTS §5) + `deliver/email.py` (SMTP/Resend, user credentials).
- Accept: a search set for 3 test ideas in ≤ 3 min each; HTML passes the DESIGN.md checks.

## Phase 6 — Where people already work
- 6.1 `mcp_server.py` (6 tools); setup lines for Claude Code and Cursor.
- 6.2 `skill/SKILL.md` written with `skill-creator` (instructions only, no scripts).
- 6.3 `dradar ask` with redaction.
- 6.4 `templates/github-action/radar.yml` (audited with `agentic-actions-auditor` and zizmor).
- 6.5 README (pitch, 60-s demo GIF, data statement, eval results incl. losses, provider setup), CONTRIBUTING (how to add a source plugin), `open-sourcing` readiness check.
- 6.6 `release.yml`: build on tag `v*`, publish with PyPI Trusted Publishing from the protected `release` environment (no tokens); SHA-pinned actions; audited with zizmor + `agentic-actions-auditor`.
- 6.7 Release v0.1.0 via `/release` (after Shrey sets up the PyPI pending publisher and the GitHub `release` environment, START_HERE §7).
- Accept: fresh machine → install → first result < 5 min; MCP tools work in Claude Code.

## Later (each needs Shrey's go)
bioRxiv/medRxiv source (v1.1, with community help) · Obsidian/Notion export · prediction ledger · reading/quiz mode · lab mode · hosted index (metadata + verified claims only).
