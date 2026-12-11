---
name: plan-phase
description: Have the architect (Opus) write the plan for one build phase of delta-radar, then stop for approval.
disable-model-invocation: true
argument-hint: <phase number>
---

Use the **architect** subagent to plan phase $ARGUMENTS.

It reads `CLAUDE.md`, `docs/PRD.md`, `docs/ARCHITECTURE.md`, `docs/BUILD_PLAN.md` (phase $ARGUMENTS), `TASKS.md`, earlier plans, and `docs/PROMPTS.md`, `docs/EVAL.md`, `docs/DESIGN.md`, `docs/SECURITY_PLAN.md` where relevant, then writes `docs/plans/phase-$ARGUMENTS.md`.

Show me: the task list (one line each, with the skill each task uses), the key decisions, the risks, and anything in the PRD it thinks is wrong. Ask me to approve. Do not build. After I approve, mark the plan "approved" in `TASKS.md`.
