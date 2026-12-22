# TASKS

Status: `todo` · `planned` · `approved` · `in progress` · `done` · `blocked (why)`

## Phase 0 — Foundations
- [x] Plan `docs/plans/phase-0.md` — approved
- [x] 0.1 Names and housekeeping — done. PyPI: `delta-radar`, `deltaradar`, `dradar` free. Homebrew, Debian: no `dradar`. npm `dradar` installs `radar`, no clash. `delta-radar` not checked on Homebrew, Debian, npm.
- [x] 0.2 pyproject, tooling, pre-commit — done (reviewer APPROVE; security gate green; github-actions Dependabot cooldown pulled forward from 0.3)
- [x] 0.3 CI + security workflows (SHA-pinned) — done (PR #3 green: https://github.com/shreychechani/Delta-Radar/actions/runs/50992217182, https://github.com/shreychechani/Delta-Radar/actions/runs/50992217210). After merge Shrey requires `ci-ok`, `security-ok` and CodeQL code scanning results on `main`.
- [x] 0.4a `config.py` (incl. `mode`) — done (reviewer APPROVE; security gate green)
- [x] 0.4b `store.py`, `dradar cost` — done (reviewer APPROVE, findings fixed; security gate green). pytest reads `src/` directly because macOS can hide the editable `.pth`.
- [x] 0.4c `llm.py` (incl. `gemini`), AI-credential tests — done (reviewer APPROVE; security gate green). Follow-ups: refuse `OPENAI_ADMIN_KEY` as `api_key_env`; clearer Ollama error messages; Gemini `json_schema` shape not tried against a live server.
- [ ] 0.5 Prove the Claude Code guards (hooks) — todo

## Later phases
See `docs/BUILD_PLAN.md`. The architect adds each phase's tasks here when its plan is approved.

## Decisions log
- Before Phase 0: Open-source, local-first direction (docs/DECISION.md). Two modes (radar + search), history, HTML view, BYOK weekly briefing added from community feedback (docs/COMMUNITY.md).
- Before Phase 0: CR-001 applied. Three run modes (key, agent, basic); agent mode is promised for Claude Code and Codex only; Gate A (key mode) and Gate A2 (agent mode, after Phase 6) are separate; the beta moves back one week; email, schedules and the GitHub Action are key and basic modes only. The repo is public, so tracked files use phase and gate names and the dates live in `SCHEDULE.local.md`. Open items for the Phase 6 plan are listed under BUILD_PLAN 6.1.

## Pending change requests
- (none)

## Open questions for Shrey
- (none yet)
