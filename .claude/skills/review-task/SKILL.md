---
name: review-task
description: Fresh review of the current branch by the reviewer agent, against the plan and product rules.
disable-model-invocation: true
---

Use the **reviewer** subagent on the current diff (`git diff main...HEAD`, or staged changes). Show its findings grouped by severity and its verdict. Do not fix anything until I say which findings to act on.
