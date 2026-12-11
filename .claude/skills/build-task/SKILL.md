---
name: build-task
description: Build one task from an approved plan end to end - builder, tester, reviewer, security gate - and stop before committing.
disable-model-invocation: true
argument-hint: <task id, e.g. 2.3>
---

1. Find task $ARGUMENTS in `docs/plans/phase-<n>.md`. If that plan isn't marked approved in `TASKS.md`, stop and tell me.
   Make sure the working tree is clean and you're on branch `task/$ARGUMENTS` (create it from an up-to-date `main` with `git switch -c task/$ARGUMENTS`).
2. **builder** subagent: implement task $ARGUMENTS exactly as planned, test first.
3. **tester** subagent: lint, types, fast tests (+ no-leak / screenshot checks when relevant); fix in-scope failures. Then `git add -A` so new files are visible to review and the gate.
4. **reviewer** subagent: review the diff against the plan.
5. If CHANGES NEEDED: send blockers and should-fix items back to the builder, then test and review again. Max 2 rounds, then stop and ask me.
6. Run `/security-gate`.
7. Show me the evidence: commands run with output tails, reviewer verdict, gate result, `TASKS.md` diff, and a suggested commit message. Commit on the task branch only when I say so.
8. When I say "PR": push the branch and open a pull request with `gh pr create` (both ask me first). I merge it after CI is green.
