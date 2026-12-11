# First prompt for Claude Code

Before pasting: start with `claude --model opusplan`, run `/doctor` and `/doctor prompt-audit` yourself, and fix anything they flag.

Paste this:

```
We're starting a new open-source project, delta-radar. Everything you need is in this repo; nothing is built yet.

1. Read CLAUDE.md, then docs/DECISION.md, docs/COMMUNITY.md, docs/PRD.md, docs/ARCHITECTURE.md, docs/BUILD_PLAN.md, docs/SECURITY_PLAN.md, docs/SKILLS.md and TASKS.md. Also read docs/changes/CR-001-run-modes.md: an approved change (key / agent / basic run modes) that isn't applied to the docs yet; we'll apply it right after this. Skim .claude/ (agents, skills, rules, hooks, settings.json). Use the scout agent if you need to search.
2. Tell me in at most 15 lines: what we're building, the two modes (radar and search), the six product rules, how a task flows through the agents and the security gate, and which model does what (Opus plans and reviews, Sonnet codes and does basic tasks, Haiku searches).
3. List anything in the docs that is contradictory, risky, missing, or that you'd do differently, and the questions you need me to answer before Phase 0. Check current official docs for any tool you're unsure about instead of guessing.
4. Then stop.

Rules for this session: don't write code yet. Don't edit .claude/settings.json or .claude/hooks/ (propose changes in chat). If you think we're missing a skill, plugin or MCP server, list it; from Phase 0 on, add tools only through the find-skill skill (trusted sources, vetted, my yes).
```

Second prompt (after you've read its summary and answered its questions):

```
Apply docs/changes/CR-001-run-modes.md. Use the architect agent in plan mode: first re-check the official pages linked in the CR, then list every file and section you'll change. Wait for my yes. Then make the edits, keep all files consistent with each other (tool names, commands, gates), keep CLAUDE.md under 120 lines, and show me a summary of the diff per file. Don't touch .claude/settings.json or .claude/hooks/. Don't write product code. When I approve, mark the CR "applied" and log it in TASKS.md.
```

After that: `/plan-phase 0` → approve → `/build-task 0.1` … one task at a time.
