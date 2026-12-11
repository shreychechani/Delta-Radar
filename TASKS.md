# TASKS

Status: `todo` · `planned` · `approved` · `in progress` · `done` · `blocked (why)`

## Phase 0 — Foundations
- [ ] Plan `docs/plans/phase-0.md` — todo
- [ ] 0.1 Name check (PyPI package + `dradar` command clash; GitHub repo is `Delta-Radar`) — todo
- [ ] 0.2 pyproject, tooling, pre-commit — todo
- [ ] 0.3 CI + security workflows (SHA-pinned) — todo
- [ ] 0.4 config (incl. `mode`), store, llm.py (incl. `gemini`), `dradar cost`, AI-credential grep test — todo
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
