# delta-radar — Evaluation (Gate A)

Purpose: prove that matching papers to a user's actual work beats free alternatives, and that search sets are useful. Publish the results in the README, losses included.

## A. Radar eval
**Profiles:** 10 in `eval/repos.yaml`, chosen by Shrey (not Claude): RAG (2) · fine-tuning/LoRA (1) · inference/serving (1) · agents/tool use (2) · eval harness (1) · computer vision (1) · bio-ML or speech (1) · a research repo with seed papers (1). Each: `url`, `commit`, 2-line description by Shrey, optional seeds. Ask testers (e.g. LinkedIn commenters) to contribute their own.

**Systems (same frozen 30-day window):**
1. delta-radar top 3.
2. Keyword: BM25 over title+abstract with README + dependency names as the query.
3. Semantic Scholar: Recommendations API seeded with papers the repo cites/links or its seeds; else top search hits for the description.

**Protocol:** produce three top-3 lists per profile; shuffle and hide the system; Shrey (+ one friend if possible) labels each paper `2 = would change or inform this work now`, `1 = relevant topic, not actionable`, `0 = not relevant`, then picks the best list. Tune on profiles 1–5 only; report 6–10 (held out) and all 10.

**Pass:** mean precision@3 (label 2) ≥ 0.67 AND delta-radar preferred on ≥ 7 of 10 profiles.

## B. Search eval
**Ideas:** 5 in `eval/ideas.yaml`, written by Shrey (e.g. "speculative decoding for small on-device models"), each with 3–5 papers he already knows must appear ("must-haves").
**Measure:** recall of must-haves in the top 20; Shrey rates each set "would use as my reading list" yes/no; count of off-topic papers in the top 10.
**Pass:** ≥ 4 of 5 sets rated yes AND mean must-have recall ≥ 0.6.

## C. Claim check
Hand-check 50 verified claims from shown papers: each claim vs its source sentence. **Pass:** 0 unsupported. Report the drop rate too (if > 40% of claims are dropped, fix the card prompt, not the verifier).

## Integrity rules
- Labels live in `eval/labels/*.jsonl` and are written only by `dradar eval label` run by a human at a terminal. The command refuses to run inside Claude Code (`CLAUDECODE` set) or without a TTY; settings, the sandbox and a hook also block Claude.
- No tuning on held-out profiles. Freeze weights before the held-out run and record the commit SHA in `eval/REPORT.md`.

## If Gate A fails, try in this order
1. Better profile extraction (more signals; weight modules by how central they are in the import graph; use seeds).
2. Stricter rerank prompt + higher threshold.
3. Method-level matching: paper method-section embedding vs local function-summary embeddings.
4. Bigger rerank model for the final 5 candidates only (watch cost).
Still failing → publish the result honestly and stop (DECISION.md).
