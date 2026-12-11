# delta-radar — Product Requirements (v2.1)

**One line:** Your own research radar. Point it at your work; get the few new papers that matter to it, every claim checked against the paper. Open source, runs on your machine, your model.

Licence MIT. Package `delta-radar`, command `dradar` (confirm the PyPI name is free and the command doesn't clash in Phase 0; backups `paper-radar`, `delta-papers`). GitHub repo: `shreychechani/Delta-Radar` (exact name). Why this direction: `DECISION.md`. Evidence from users: `COMMUNITY.md`.

## 1. Problem
arXiv now receives about 40,000 papers a month. Researchers and engineers can't find the handful that matter to what they're working on. The people who care most already build their own pipelines (keyword scripts, LLM graders, lab tools), each rebuilding the same plumbing: fetching, de-duplicating, matching to their work, ranking, summarising, delivering. Most rank against a topic list, not the actual project, and their summaries can't be trusted without opening the PDF.

## 2. Users
1. **AI/ML engineer** who lives in Claude Code or Cursor and won't send company code anywhere.
2. **Researcher / research student** (AI, and adjacent fields such as bio-ML) who runs or wants a personal pipeline and wants control and history.
3. **Small lab** (later): papers matched to the team's projects. Business gate only.

## 3. Jobs to be done
- "Keep me on top of my field, quietly, on a schedule I choose." → **Radar mode** (daily or weekly)
- "I have an idea. Build me the set of papers I should read before working on it." → **Search mode**
- "Find that one paper I saw weeks ago." → **History**
- "Let me trust a summary: show me the sentence each claim came from." → **Verified cards**
- "Let me read and click comfortably." → **HTML reading view**
- "A Monday briefing in my inbox, written by my own model." → **Weekly briefing (BYOK)**
- "While coding, ask whether a recent paper solves my problem." → **Ask (MCP)**

## 4. First five minutes (must work without help)
```
pipx install delta-radar          # or: uv tool install delta-radar
cd my-project
dradar init                        # profile from the repo / notes / seed papers; pick provider + key env var
dradar radar                       # top picks from the last 7 days, so there's a result on day one
dradar open                        # same result as an HTML page in the browser
```
No account. First useful result in under 5 minutes including install, on a typical repo.

## 5. Scope v1

### 5.1 Profiles (what "your work" means)
A profile can be built from any mix of:
- **Repo:** scanner reads dependency files, imports, configs, model names and README → techniques from `taxonomy/techniques.yaml` (~250, IDF-weighted). Python first, TS/JS by imports.
- **Notes:** a short description and optional notes files ("this month: speeding up reranking").
- **Seed papers:** arXiv IDs or a BibTeX file of papers the user already values (strongest signal for researchers without code).
- **Trusted people and places:** optional authors, labs and venues to boost (users said trust still comes from people).
Stored in `.delta/profile.yaml` (per project) and editable by hand; edits win. `dradar profile` shows it. Several profiles allowed (`dradar radar --all`).

### 5.2 Sources
- **arXiv** (any categories; defaults cs.LG, cs.CL, cs.AI, cs.CV, cs.IR, stat.ML; q-bio etc. allowed) via the official API/RSS. Max 1 request / 3 s, one connection. Local SQLite cache, version de-duplication.
- Optional signals: Hugging Face Daily Papers, code-link present.
- A small **source plugin interface** (`fetch_new(since)`, `search(query, window)`, `full_text(id)`) so others can add sources. **bioRxiv/medRxiv** is the first planned community source (v1.1; a commenter with a bio pipeline offered to help).

### 5.3 Radar mode (`dradar radar`)
1. Candidate filter (no LLM): technique overlap (IDF) + embedding similarity between profile and title+abstract (local `bge-small-en-v1.5`) + seed-paper similarity + small boosts (code link, trusted author/venue, recency). Weights in config.
2. LLM rerank of top ~20: sees only profile terms, the user's own notes/focus, seed paper titles, and abstracts. Scores 0–2 and writes one "why this matters to your work" line.
3. Threshold; **max 3** per profile per run; quiet runs say "nothing relevant this time".
4. Cadence: `daily` or `weekly` (default **weekly, Monday**), set in config; `--days N` to override.

### 5.4 Search mode (`dradar search "<idea>"`)
- Input: an idea in a sentence or two, optional seed papers, time window (default 2 years), max papers (default 20).
- Query expansion (LLM, from the idea text only) → arXiv API search (+ optional Semantic Scholar search for papers outside arXiv) → same filter + rerank → a **reading set**: ranked papers, each with "why it's in the set", grouped into 3–5 themes.
- Saved as a named collection (`dradar sets`, `dradar set show <name>`); export Markdown, BibTeX, HTML.

### 5.5 Verified cards (only for papers shown)
- Fetch arXiv HTML (PDF fallback) into the local cache; split into sentences with stable IDs.
- Card: one-line summary; plain explanation (≤ 120 words); "what to try" (1–3 bullets tied to the matched profile terms); 3–6 claims with sentence ID + exact quote.
- **Verification:** quote matches the cited sentence after normalisation, then an entailment check says "supports". Others are dropped. Fewer than 2 verified claims → show the abstract with a note instead of a summary.
- Short by default: users want to do the reading themselves. Cards point to the sections worth reading.

### 5.6 History (`dradar history`, `dradar find "<words>"`)
- Every paper that was ever shown (radar or search) is kept with date, profile, why-line, card and feedback.
- Full-text search over titles, abstracts, why-lines and notes (SQLite FTS5). Filters: profile, date range, useful/skipped.

### 5.7 Delivery
- **CLI** output (rich, readable, also `--json`).
- **HTML reading view** (`dradar open`): one self-contained file, no external scripts or fonts, works offline; list → card → claim with its source sentence → link to the paper. Same template for radar, search sets and history.
- **Markdown** digests in `.delta/digests/`.
- **Email** (optional): SMTP or Resend with the user's own credentials; HTML + plain text.
- **Weekly briefing (BYOK)**: on the weekly run, the user's model writes a short "this week in your area" paragraph above the picks, using only the picked papers' verified claims.
- **MCP server** (`dradar mcp`, stdio): `delta_radar`, `delta_search`, `delta_ask`, `delta_paper`, `delta_history`, `delta_feedback`, `delta_profile`.
- **Agent skill** (`skill/SKILL.md`) so Claude Code or an assistant's daily brief can call it.
- **GitHub Action template** that runs the radar on schedule in the user's own repo and emails the digest.

### 5.8 Feedback and Ask
- `dradar useful <id>` / `dradar skip <id>` (also from MCP and the HTML page via copyable commands). Stored locally; tunes weights; powers the eval.
- `dradar ask "<question>" [--file path]`: local technique tags for the file, question redacted (code blocks, paths, identifiers, secrets), search recent cache + arXiv, rerank, verified cards.

## 6. Not in v1
Web app, accounts, server, payments, hosted index, lab/team mode, prediction ledger, quiz/learning mode, Notion/Obsidian/Slack delivery, telemetry, non-arXiv sources other than the plugin interface (bioRxiv is v1.1).

## 7. Non-functional requirements
- **Privacy:** code never leaves the machine. Providers see only the allowlisted fields (ARCHITECTURE §3). Plain data statement in the README. No telemetry.
- **Trust:** 0 unsupported claims among 50 hand-checked verified claims.
- **Cost (user's key):** radar ≤ $0.10 per profile per run with a small model for rerank/verify; search ≤ $0.50 per set; a "free" profile using Ollama or Groq. `dradar cost` shows spend.
- **Speed:** radar on a cached window ≤ 60 s per profile; search ≤ 3 min.
- **Reliability:** idempotent steps, retries with backoff, works offline on cached data, clear error messages.
- **Portability:** macOS, Linux, Windows (WSL at least); Python 3.11+.
- **Security:** `docs/SECURITY_PLAN.md` (CI gate, Trusted Publishing, pinned deps, prompt-injection defences).

## 8. Gates
- **Gate A (quality, before public release):** EVAL.md. Radar beats keyword and Semantic Scholar baselines blind on ≥ 7 of 10 profiles with mean precision@3 ≥ 0.67; search sets judged useful on ≥ 4 of 5 ideas with mean must-have recall ≥ 0.6; 0 unsupported claims among 50 hand-checked verified claims.
- **Gate B (adoption, ~2 weeks after release):** ≥ 5 outside people install and get a result without help; ≥ 3 still running it after 2 weeks; ≥ 2 name a paper it found that their usual method missed and that they acted on.
- **Business gate (optional, by end Feb 2027):** ≥ 1 lab agrees in writing to a paid pilot at a price they name. Only then: lab mode, hosted index (metadata + verified claims only; never redistribute full text).
