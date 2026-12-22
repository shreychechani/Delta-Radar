---
name: eval-gate
description: Run the Gate A (key mode) or Gate A2 (agent mode) evaluation from docs/EVAL.md (radar vs baselines, search sets, claim check), write eval/REPORT.md, and stop for Shrey.
disable-model-invocation: true
argument-hint: "[radar|search|claims|all|a2]"
---

Follow `docs/EVAL.md` for part "$ARGUMENTS" (default all). `a2` runs Gate A2 (EVAL.md part D, agent mode); every other value is Gate A in key mode.

1. Confirm the frozen window and the weights commit; record both in `eval/REPORT.md`.
2. Generate the lists: `uv run dradar eval run --part <part>` (delta-radar + baselines). Shuffle and hide system names. For `a2`: Shrey drives the agent-mode sessions himself (Claude Code with the skill and `dradar mcp --eval`); never generate agent lists with `claude -p` or `codex exec`. Record host app, model and version for each agent list, then mix the lists with the stored key-mode, basic-mode and baseline lists.
3. Labelling is human-only: tell me to run `uv run dradar eval label` myself (for `a2` every paper is labelled again, blind; Gate A labels are not shown or reused). Never write or edit anything in `eval/labels/` (a hook blocks it anyway).
4. After I say labels are done: `uv run dradar eval report` → precision@3 per profile and mean, preference wins, search must-have recall and yes-rate, claim-check results, cost and runtime.
5. Show the pass/fail table against the Gate A thresholds (for `a2`, the Gate A2 pass rule and the Codex check), then the failure analysis and the next fix from EVAL.md's list. Stop. Don't tune on held-out profiles.
