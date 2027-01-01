# TASKS

Status: `todo` · `planned` · `approved` · `in progress` · `done` · `blocked (why)`

## Phase 0 — Foundations
- [x] Plan `docs/plans/phase-0.md` — approved
- [x] 0.1 Names and housekeeping — done. PyPI: `delta-radar`, `deltaradar`, `dradar` free. Homebrew, Debian: no `dradar`. npm `dradar` installs `radar`, no clash. `delta-radar` not checked on Homebrew, Debian, npm.
- [x] 0.2 pyproject, tooling, pre-commit — done (reviewer APPROVE; security gate green; github-actions Dependabot cooldown pulled forward from 0.3)
- [x] 0.3 CI + security workflows (SHA-pinned) — done (PR #3 green: https://github.com/shreychechani/Delta-Radar/actions/runs/50992217182, https://github.com/shreychechani/Delta-Radar/actions/runs/50992217210). After merge Shrey requires `ci-ok`, `security-ok` and CodeQL code scanning results on `main`.
- [x] 0.4a `config.py` (incl. `mode`) — done (reviewer APPROVE; security gate green)
- [x] 0.4b `store.py`, `dradar cost` — done (reviewer APPROVE, findings fixed; security gate green). pytest reads `src/` directly because macOS can hide the editable `.pth`.
- [x] 0.4c `llm.py` (incl. `gemini`), AI-credential tests — done (reviewer APPROVE; security gate green). Follow-ups: refuse `OPENAI_ADMIN_KEY` as `api_key_env`; clearer Ollama error messages; Gemini `json_schema` shape not tried against a live server.
- [x] 0.5 Prove the Claude Code guards (hooks) — done: `tests/test_hooks.py`; format and Stop hooks triggered live; `guard.sh` was seen blocking a real shell command. The live Write probe on the labels folder was not run (covered by the test). Known `guard.sh` gaps (not patched, D7, no tests; `guard.sh` only, other layers not tested): a chained command starting with a read-only one (`ls ...; touch ...`) passes, as does `cd eval && touch labels/x`; shell writes to `.env`, `.claude/settings.json` and hooks are not checked; `NotebookEdit` paths (`notebook_path`) are not read; relative paths, `..` or `//` segments and case variants do not match the file patterns. Fix for Shrey: the two plan changes, plus resolving and case-folding the path before matching.

## Phase 1 — Papers in
- [x] Plan `docs/plans/phase-1.md` — approved (with D1 to D5 as recommended)
- [x] 1.1 `sources/base.py`: paper model, plugin protocol, registry; `categories`, `sources`, `hf_daily` in config — done (reviewer APPROVE; security gate green)
- [x] 1.2a `sources/limiter.py`: one arXiv request at a time, 3 s apart, on the whole machine — done (reviewer APPROVE; security gate green). Known limit: a process killed mid-request leaves no pause.
- [x] Record the test fixtures (6 real requests, no key) — recorded; committed with 1.2b. `error.xml` came back as HTTP 400.
- [x] 1.2b `sources/arxiv.py`: `fetch_new`, `search`, parsing, retries — done (reviewer APPROVE; security gate green; feedparser 6.0.14 with feedparser-sgmllib held at 2.1.0). Open for the architect: no response size cap; the last 429's `Retry-After` is dropped.
- [x] 1.3 `sources/hf_daily.py` and code-link detection — done (reviewer APPROVE; security gate green)
- [x] 1.4a `store.py`: migration 2, saving papers, fetched days, vectors — done (reviewer finding fixed; security gate green)
- [x] 1.4b `embed.py`: pinned model, checked download, no telemetry — done (reviewer APPROVE; security gate green with one accepted pillow advisory, GHSA-rr9w-vmjp-9cg9: see SECURITY_PLAN.md)
- [x] 1.4c `ingest.py`, `dradar fetch`, first part of `tests/test_no_leak.py` — done (reviewer finding fixed; security gate green). Real 30-day run: 16,396 papers, 33 arXiv and 36 Hugging Face requests (model download included), preparing 37 papers/s (7 days ≈ 105 s, limit 180 s), re-run sent no requests. The clock-set-ahead case was fixed in 2.0.

## Phase 2 — Profiles
- [x] Plan `docs/plans/phase-2.md` — approved
- [x] 2.0 Three leftovers from Phase 1 — done (reviewer APPROVE; security gate green)
- [x] 2.1a YAML reader, taxonomy matcher, IDF — done (reviewer APPROVE; security gate green). Closed in 3.0: a user phrase like C++ can't match a lone 'c', because `Profile.techniques` only accepts plain words, so it is refused before the matcher.
- [x] 2.1b `techniques.yaml` — done (reviewer APPROVE; security gate green)
- [x] 2.5a `redact.py` — done (reviewer blocker fixed, APPROVE; security gate green). Known leaks are listed in the redact.py docstring; `dradar profile` must show the user what is left.
- [x] 2.2a `repo_scan.py`: safe file walk, Python, notebooks — done (reviewer findings fixed; security gate green)
- [x] 2.2b `repo_scan.py`: dependency files, configs, JS/TS, README — done (reviewer APPROVE; security gate green)
- [x] 2.3a `profile/model.py`, `profile/notes.py` — done (reviewer blockers fixed, APPROVE; security gate green)
- [x] 2.3b `profile/seeds.py`, looking up papers by ID — done (reviewer finding fixed, APPROVE; security gate green). bibtexparser 2.1.0 and pylatexenc 2.11 audited: no advisories.
- [x] 2.3c `profile/build.py`: weights, and what may leave the machine — done (reviewer blocker fixed, APPROVE; security gate green). Later phases must treat .bib titles and trusted names as untrusted text.
- [x] 2.4a `agent/modes.py`, writing `config.toml` — done (reviewer finding fixed, APPROVE; security gate green)
- [x] 2.4b `dradar init` — done (reviewer findings fixed, APPROVE; security gate green)
- [x] 2.4c `dradar profile`; seeds in `dradar fetch` — done (reviewer findings fixed; security gate green)
- [x] 2.5b No-leak test on a sample repo; audit-hook test — done (reviewer findings fixed; security gate green)
- [x] 2.6 Five real repos — done with a change Shrey asked for: five public repos from the internet and a notes-only case, judged by Claude, not by Shrey. Expected subjects were written down before the first run. The first run failed (TypeScript app, training code, diffusion code and one notes term missed; wrong molecule-generation and mixture-of-experts evidence); two rounds of `techniques.yaml` fixes followed. Result against the guide (at most 2 wrong in the top 10, nothing central missing): karpathy/nanoGPT passes; 567-labs/instructor passes, just (code generation and vision-language model are doubtful); sokrypton/ColabFold passes (no sequence-alignment technique exists to list); lucidrains/denoising-diffusion-pytorch passes, just (energy-based model and GAN are wrong, from one README mention; image generation is missing); vercel/ai-chatbot passes (reasoning model is missing); the notes-only case passes. Scans took about 1 s or less. These six are no longer unseen data. After review, one more edit beyond the two rounds: the `ai` package was too broad a sign of tool use and was replaced by the SDK's tool-loop names.

## Phase 3 — Radar
- [x] Plan `docs/plans/phase-3.md` — approved by Shrey's standing go-ahead ("just do"), given before the plan was written; Shrey has not read it. Was `planned` (D1 to D14 set to the recommended options). Build in the order below.
- [x] 3.0 Leftovers: comment and journal fields for trusted venues, votes for papers not stored yet, `first_seen` (migration 3) — done (reviewer APPROVE; security gate green). C++ note of 2.1a closed.
- [x] 3.1a `match/candidates.py`: the local score; `[match]` and `[radar]` in config — done (reviewer APPROVE, finding fixed; security gate green)
- [x] 3.1b `match/work.py`: from a profile and the store to candidates — done (reviewer APPROVE, finding fixed; security gate green)
- [x] 3.2a `match/threshold.py`; saving runs, shown papers and feedback — done (reviewer APPROVE, nits fixed; security gate green)
- [x] 3.2b `radar.py`: one basic-mode run — built and tested; useful papers are excluded like seeds; done (reviewer APPROVE after two rounds; security gate green).
- [x] 3.3a `dradar radar` in the terminal, with the empty state and `--json` — done (reviewer APPROVE; security gate green). For 3.2c: a model why-line must not skip the opinion label by starting like a local reason.
- [x] 3.2c `prompts/rerank.txt`, `match/rerank.py` — built against a stubbed provider; `why_is_local` flag closes the 3.3a note; done (reviewer APPROVE, finding fixed; security gate green) (the live test is optional and needs Shrey's OK)
- [x] 3.2d Key mode in `dradar radar` — built against a stubbed provider; no silent fallback to basic; done (reviewer APPROVE, finding fixed; security gate green)
- [x] 3.3b Markdown digest, `--all` — done (reviewer findings fixed; security gate green)
- [x] 3.4a Full-text search over history (FTS5, migration 4) — done (reviewer APPROVE, findings fixed; security gate green)
- [x] 3.4b `dradar history`, `find`, `useful`, `skip` — done (model why-lines labelled in history; reviewer findings fixed; security gate green)
- [x] 3.5 No-leak and audit-hook tests over whole radar runs — done; no leak or credential access found; ARCHITECTURE §3 updated (reviewer APPROVE; security gate green)
- [x] 3.6 Set the cut-offs on real papers; prove the acceptance list — done on 15,530 real papers from the last 30 days, 6 profiles (the five repos of 2.6 and this one; seed papers added to three): work range 0.67 to 0.79, seed range 0.72 to 0.86, basic_min_score 0.60 (median 3 per profile per week; at 0.55 it was 4.5). Cached run 2.5 to 2.7 s; a quiet run prints the empty state; find works on why-line words. Basic picks are uneven: one very active profile has up to 30 papers a week over the cut-off, and some picks match on one broad technique only. Gate A is the real test. (reviewer APPROVE; security gate green)

## Phase 4 — Verified cards
- [x] Plan `docs/plans/phase-4.md` — approved under the owner's standing go-ahead; Shrey has not read it (choices set to the recommended options). Build in the order below.
- [x] 4.1a `sources/arxiv_html.py`: an arXiv HTML page to sections — done (reviewer findings fixed; security gate green): fixture recorded from arXiv 2612.47105v1 (CC BY 4.0); it has no `ltx_equation`, `ltx_equationgroup` or `ltx_ERROR`, so those class names are still unchecked.
- [x] 4.1b `full_text` in the source protocol and in `ArxivSource` — done : HTML only, the PDF fallback is 4.1c; tested with a mock transport, no real request. (reviewer APPROVE; security gate green)
- [x] 4.2a `cards/sentences.py`: split, number, select — done: Hypothesis properties for no text loss and stable IDs. (reviewer APPROVE, findings fixed; security gate green)
- [x] 4.2b Migration 5; saving texts, cards and claims — done: `Store.card` returns checked claims only; a version 4 database upgrades and keeps its rows. (reviewer APPROVE; security gate green)
- [x] 4.4a `cards/verify.py`, local half: quote and number checks — done: Hypothesis properties; `rapidfuzz` 4.0.1 pinned (`>=4.0.1,<5`), `pip-audit` clean; `llm.clean_line` shared with the why-line. (reviewer APPROVE after three rounds; security gate green)
- [ ] 4.3 `prompts/card.txt`, `cards/generate.py` — todo
- [ ] 4.4b `prompts/verify.txt`, the entailment call — todo
- [ ] 4.4c `cards/build.py`: one card from start to finish — todo
- [ ] 4.5a Cards in a radar run — todo
- [ ] 4.5b Cards on the terminal and in the digest; cost line — todo
- [ ] 4.5c `dradar paper <id>` — todo
- [ ] 4.6 Privacy and poisoned-paper tests over whole runs — todo
- [ ] 4.1c PDF fallback (needs a yes to `pypdf`) — todo

## Later phases
See `docs/BUILD_PLAN.md`. The architect adds each phase's tasks here when its plan is approved.

## Decisions log
- Before Phase 0: Open-source, local-first direction (docs/DECISION.md). Two modes (radar + search), history, HTML view, BYOK weekly briefing added from community feedback (docs/COMMUNITY.md).
- Before Phase 0: CR-001 applied. Three run modes (key, agent, basic); agent mode is promised for Claude Code and Codex only; Gate A (key mode) and Gate A2 (agent mode, after Phase 6) are separate; the beta moves back one week; email, schedules and the GitHub Action are key and basic modes only. The repo is public, so tracked files use phase and gate names and the dates live in `SCHEDULE.local.md`. Open items for the Phase 6 plan are listed under BUILD_PLAN 6.1.

## Pending change requests
- (none)

## Open questions for Shrey
- (none; Phase 1 decisions D1 to D5 approved as recommended)
