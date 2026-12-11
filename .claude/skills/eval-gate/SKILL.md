---
name: eval-gate
description: Run the Gate A evaluation from docs/EVAL.md (radar vs baselines, search sets, claim check), write eval/REPORT.md, and stop for Shrey.
disable-model-invocation: true
argument-hint: "[radar|search|claims|all]"
---

Follow `docs/EVAL.md` for part "$ARGUMENTS" (default all).

1. Confirm the frozen window and the weights commit; record both in `eval/REPORT.md`.
2. Generate the lists: `uv run dradar eval run --part <part>` (delta-radar + baselines). Shuffle and hide system names.
3. Labelling is human-only: tell me to run `uv run dradar eval label` myself. Never write or edit anything in `eval/labels/` (a hook blocks it anyway).
4. After I say labels are done: `uv run dradar eval report` → precision@3 per profile and mean, preference wins, search must-have recall and yes-rate, claim-check results, cost and runtime.
5. Show the pass/fail table against the Gate A thresholds, then the failure analysis and the next fix from EVAL.md's list. Stop. Don't tune on held-out profiles.
