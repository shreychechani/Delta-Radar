---
paths:
  - "src/delta_radar/eval/**"
  - "eval/**"
---
# Evaluation integrity
- Follow docs/EVAL.md. Labels in `eval/labels/` are written only by a human through `dradar eval label`; Claude never writes or edits them.
- Lists are shuffled and system names hidden before labelling. Tune only on profiles 1–5; freeze weights and record the commit SHA before held-out runs.
- Report losses as plainly as wins.
