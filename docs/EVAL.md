# delta-radar — Evaluation (Gate A and Gate A2)

Purpose: prove that matching papers to a user's actual work beats free alternatives, and that search sets are useful. Gate A runs everything in key mode (the user's own model). Gate A2 (section D) repeats the radar part in agent mode, before the beta. Basic mode is reported as an extra baseline. Publish the results in the README, losses included.

## A. Radar eval
**Profiles:** 10 in `eval/repos.yaml`, chosen by Shrey (not Claude): RAG (2) · fine-tuning/LoRA (1) · inference/serving (1) · agents/tool use (2) · eval harness (1) · computer vision (1) · bio-ML or speech (1) · a research repo with seed papers (1). Each: `url`, `commit`, 2-line description by Shrey, optional seeds. Ask testers (e.g. LinkedIn commenters) to contribute their own.

**Systems (same frozen 30-day window):**
1. delta-radar top 3 (key mode).
2. Keyword: BM25 over title+abstract with README + dependency names as the query.
3. Semantic Scholar: Recommendations API seeded with papers the repo cites/links or its seeds; else top search hits for the description.
4. Basic mode: delta-radar's local matching only (no model), top 3. Reported, not part of the pass rule: it shows whether the model earns its cost.

**Protocol:** produce four top-3 lists per profile; shuffle and hide the system; Shrey (+ one friend if possible) labels each paper `2 = would change or inform this work now`, `1 = relevant topic, not actionable`, `0 = not relevant`, then ranks the four lists. Key mode wins a profile when its list ranks above both BM25 and Semantic Scholar; basic mode is ignored for the win count. Tune on profiles 1–5 only; report 6–10 (held out) and all 10.

**Pass:** mean precision@3 (label 2) ≥ 0.67 AND delta-radar (key mode) wins on ≥ 7 of 10 profiles.

## B. Search eval
**Ideas:** 5 in `eval/ideas.yaml`, written by Shrey (e.g. "speculative decoding for small on-device models"), each with 3–5 papers he already knows must appear ("must-haves").
**Measure:** recall of must-haves in the top 20; Shrey rates each set "would use as my reading list" yes/no; count of off-topic papers in the top 10.
**Pass:** ≥ 4 of 5 sets rated yes AND mean must-have recall ≥ 0.6.

## C. Claim check
Hand-check 50 verified claims from shown papers (key mode here; Gate A2 repeats it for agent mode): each claim vs its source sentence. **Pass:** 0 unsupported. Report the drop rate too (if > 40% of claims are dropped, fix the card prompt, not the verifier).

## D. Gate A2: agent mode (after Phase 6, before the release and the beta)
Purpose: show that agent mode finds papers nearly as well as key mode and keeps the claim rule. Same 10 profiles, same frozen window, same repos at their pinned commits as part A.

**Setup**
- Shrey drives Claude Code with the shipped skill and `dradar mcp --eval` (it serves Gate A's frozen window) in each eval repo. Start Claude Code without `ANTHROPIC_API_KEY` exported, and check that `/status` shows the subscription.
- Agent lists are produced only in sessions Shrey drives: never by a script (`claude -p`, `codex exec`) and never by Claude on its own.
- Store every agent-mode list with the host app, model and version (the model is self-reported; Shrey confirms it).

**Blind labelling.** A2 re-serves Gate A's stored lists (key mode, basic mode, BM25, Semantic Scholar) together with the agent-mode lists, shuffled and with system names hidden. Every unique paper is labelled again for its profile with `dradar eval label` (Shrey only; roughly 100–150 papers). Gate A's labels are neither shown nor reused. Agent mode is compared with key mode on this session's labels, which cancels labeller drift; also report how key mode's precision@3 differs between the Gate A and Gate A2 labelling.

**Pass:** agent-mode mean precision@3 (label 2) ≥ key-mode mean precision@3 − 0.10, **and** 0 unsupported among 50 hand-checked agent-mode claims (Claude Code; report the drop rate as in part C).

**Codex:** 25 hand-checked claims (0 unsupported), the skill trigger tests (BUILD_PLAN 6.2), and one full loop on 3 profiles. Codex does not count toward the precision rule.

**If it fails:** any unsupported claim turns agent mode off in v0.1.0 (key mode and basic mode still ship). A precision-only failure ships agent mode labelled "preview", with the numbers published. Report losses as plainly as wins.

## Integrity rules
- Labels live in `eval/labels/*.jsonl` and are written only by `dradar eval label` run by a human at a terminal. The command refuses to run inside Claude Code (`CLAUDECODE` set) or without a TTY; settings, the sandbox and a hook also block Claude.
- No tuning on held-out profiles. Freeze weights before the held-out run and record the commit SHA in `eval/REPORT.md`.
- Agent-mode lists (Gate A2) are produced only in sessions Shrey drives, stored with host app, model and version, and labelled blind among the key-mode, basic-mode and baseline lists.

## If Gate A fails, try in this order
1. Better profile extraction (more signals; weight modules by how central they are in the import graph; use seeds).
2. Stricter rerank prompt + higher threshold.
3. Method-level matching: paper method-section embedding vs local function-summary embeddings.
4. Bigger rerank model for the final 5 candidates only (watch cost).
Still failing → publish the result honestly and stop (DECISION.md).
