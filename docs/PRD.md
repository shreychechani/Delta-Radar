# delta-radar — Product Requirements (v2.2)

**One line:** Your own research radar. Point it at your work; get the few new papers that matter to it, every claim checked against the paper. Open source, runs on your machine: with your own API key, inside the AI app you already use, or fully local.

Licence MIT. Package `delta-radar`, command `dradar` (confirm the PyPI name is free and the command doesn't clash in Phase 0; backups `paper-radar`, `delta-papers`). GitHub repo: `shreychechani/Delta-Radar` (exact name). Why this direction: `DECISION.md`. Evidence from users: `COMMUNITY.md`.

## 1. Problem
arXiv now receives about 40,000 papers a month. Researchers and engineers can't find the handful that matter to what they're working on. The people who care most already build their own pipelines (keyword scripts, LLM graders, lab tools), each rebuilding the same plumbing: fetching, de-duplicating, matching to their work, ranking, summarising, delivering. Most rank against a topic list, not the actual project, and their summaries can't be trusted without opening the PDF.

## 2. Users
1. **AI/ML engineer** who lives in Claude Code, Codex or Cursor and won't send company code anywhere.
2. **Researcher / research student** (AI, and adjacent fields such as bio-ML) who runs or wants a personal pipeline and wants control and history.
3. **Small lab** (later): papers matched to the team's projects. Business gate only.

## 3. Jobs to be done
- "Keep me on top of my field, quietly, on a schedule I choose." → **Radar mode** (daily or weekly)
- "I have an idea. Build me the set of papers I should read before working on it." → **Search mode**
- "Find that one paper I saw weeks ago." → **History**
- "Let me trust a summary: show me the sentence each claim came from." → **Verified cards**
- "Let me read and click comfortably." → **HTML reading view**
- "A Monday briefing, written by my own model or by the AI app I already use." → **Weekly briefing** (key mode: your own model; agent mode: your AI app writes it, shown in the HTML or Markdown digest)
- "While coding, ask whether a recent paper solves my problem." → **Ask (MCP)**

## 4. First five minutes (must work without help)
```
pipx install delta-radar          # or: uv tool install delta-radar
cd my-project
dradar init                        # "How do you want to run it?" key / agent / basic; profile from the repo / notes / seed papers
dradar radar                       # top picks from the last 7 days, so there's a result on day one
dradar open                        # same result as an HTML page in the browser
```
No account. First useful result in under 5 minutes including install, on a typical repo.

`dradar init` asks "How do you want to run it?" (key / agent / basic). It detects what is available (which provider key env var names are set, never their values; Ollama on localhost; installed AI apps, by PATH only) and prints the matching next step. For agent mode it prints the exact MCP setup line and skill install line for the detected app (Claude Code or Codex). It never writes into another app's config and never reads one. In agent mode, `dradar radar` in the terminal prints basic-mode results plus a hint to ask the AI app; the ranked cards come from the AI app session.

## 5. Scope v1

### 5.0 Run modes
| Mode | Who it's for | What thinks | Cost |
|---|---|---|---|
| Key | Has an API key (Anthropic, OpenAI-compatible, Gemini, Groq) or runs Ollama | delta-radar calls the user's model | User's API bill; free with a Gemini free-tier key or Ollama |
| Agent | Uses Claude Code or Codex on a Claude or ChatGPT plan, no API key | The host app's model, guided by the shipped skill, through agent-mode MCP tools | Counts against the user's plan limits |
| Basic | No model at all | Nobody: local embeddings + keyword scores | Free |

Rules that hold in every run mode:
- delta-radar never collects, stores or passes on any AI app's credentials or session tokens (product rule 7). Anthropic does not allow third-party tools to use Claude.ai logins or plan credentials, so agent mode works the other way round: the AI app calls delta-radar's tools.
- Everything the host model submits is untrusted and validated (ARCHITECTURE §6).
- A claim is shown only if the quote check passes locally and a "supports" verdict exists (key mode: your model; agent mode: the host model, labelled "support checked by your AI app"). Basic mode shows no claims.
- Agent mode is promised and tested in v1 only in Claude Code and Codex. The key-mode MCP tools work in any stdio MCP app. Gemini users run key mode with a free Gemini API key.

| Feature | key mode | agent mode | basic mode |
|---|---|---|---|
| Radar (`dradar radar`) | ranked by your model | ranked by your AI app | matched locally, not AI-ranked |
| Search | model-written queries and themes | host-written queries (validated) and themes | queries built locally from the idea text, no themes |
| History, HTML view, Markdown, exports | yes | yes | yes |
| Verified cards | yes (support checked by your model) | yes (support checked by your AI app) | no (abstract and matched terms) |
| Weekly briefing | yes (your model) | yes (written by the host, shown in the HTML or Markdown digest) | no |
| MCP Ask | yes | yes (through the search loop) | no |
| Email digest, schedules, GitHub Action | yes | no | yes (no cards, no briefing) |

### 5.1 Profiles (what "your work" means)
A profile can be built from any mix of:
- **Repo:** scanner reads dependency files, imports, configs, model names and README → techniques from `taxonomy/techniques.yaml` (~250, IDF-weighted). Python first, TS/JS by imports.
- **Notes:** a short description and optional notes files ("this month: speeding up reranking").
- **Seed papers:** arXiv IDs or a BibTeX file of papers the user already values (strongest signal for researchers without code).
- **Trusted people and places:** optional authors (including group authors such as DeepSeek-AI) and venues to boost (users said trust still comes from people).
Stored in `.delta/profile.yaml` (per project) and editable by hand; edits win, and you can add techniques in your own words. `dradar profile` shows it, with what a model may see. Several profiles allowed (`dradar radar --all`).

### 5.2 Sources
- **arXiv** (any categories; defaults cs.LG, cs.CL, cs.AI, cs.CV, cs.IR, stat.ML; q-bio etc. allowed) via the official API. Max 1 request / 3 s, one connection. Local SQLite cache, version de-duplication.
- Optional signals: Hugging Face Daily Papers, code-link present.
- A small **source plugin interface** (`fetch_new(since)`, `search(query, window)`, `full_text(id)`) so others can add sources. **bioRxiv/medRxiv** is the first planned community source (v1.1; a commenter with a bio pipeline offered to help).

### 5.3 Radar mode (`dradar radar`)
1. Candidate filter (no LLM): technique overlap (IDF) + embedding similarity between profile and title+abstract (local `bge-small-en-v1.5`) + seed-paper similarity + small boosts (code link, trusted author/venue, recency). Weights in config.
2. LLM rerank of top ~20: sees only profile terms, the user's own notes/focus, seed paper titles, and abstracts. Scores 0–2 and writes one line on which part of your work it touches; the model's opinion, not a checked claim.
3. Threshold; **max 3** per profile per run; quiet runs say "nothing relevant this week" for a 7-day window and "this time" otherwise.
4. Cadence: `daily` or `weekly` (default **weekly**), set in config (a weekday comes with scheduled runs); `--days N` to override.
5. By run mode: in key mode step 2 is the user's model. In agent mode `delta_radar_start` does step 1 (no model) and the host app's model does step 2; delta-radar applies the threshold and the max of 3 itself. In basic mode there is no step 2: the local score ranks, the header says "matched locally, not AI-ranked (basic mode)", and quiet runs say the same as in the other modes.

### 5.4 Search mode (`dradar search "<idea>"`)
- Input: an idea in a sentence or two, optional seed papers, time window (default 2 years), max papers (default 20).
- Query expansion (LLM, from the idea text only) → arXiv API search (+ optional Semantic Scholar search for papers outside arXiv) → same filter + rerank → a **reading set**: ranked papers, each with "why it's in the set", grouped into 3–5 themes.
- Saved as a named collection (`dradar sets`, `dradar set show <name>`); export Markdown, BibTeX, HTML.
- By run mode: key mode expands the idea and groups themes with the user's model. In agent mode the host model writes the 3–6 queries (`delta_search_start`, validated before they reach arXiv) and the themes (`delta_submit_themes`). Basic mode builds queries locally from the idea words and returns a ranked list without themes.

### 5.5 Verified cards (only for papers shown)
- Fetch arXiv HTML (PDF fallback) into the local cache; split into sentences with stable IDs.
- Card: one-line summary; plain explanation (≤ 120 words); "what to try" (1–3 bullets tied to the matched profile terms); 3–6 claims with sentence ID + exact quote.
- **Verification:** quote matches the cited sentence after normalisation, then an entailment check says "supports". Others are dropped. Fewer than 2 verified claims → show the abstract with a note instead of a summary.
- By run mode: cards exist in key mode and agent mode only. The quote match always runs locally. In key mode the entailment check is the user's model; in agent mode the host must return a verdict for every claim, and any claim without `supports` is dropped. Agent-mode claims are labelled "support checked by your AI app". There is no local entailment model in v1. Basic mode shows the abstract and the matched terms instead.
- Short by default: users want to do the reading themselves. Cards point to the sections worth reading.

### 5.6 History (`dradar history`, `dradar find "<words>"`)
- Every paper that was ever shown (radar or search) is kept with date, profile, why-line, card and feedback.
- Full-text search over titles, abstracts and why-lines (SQLite FTS5). Filters: profile, date range, useful/skipped.

### 5.7 Delivery
- **CLI** output (rich, readable, also `--json`).
- **HTML reading view** (`dradar open`): one self-contained file, no external scripts or fonts, works offline; list → card → claim with its source sentence → link to the paper. Same template for radar, search sets and history.
- **Markdown** digests in `.delta/digests/`.
- **Email** (optional; key and basic modes only; there is no `dradar send` command in v1): SMTP or Resend with the user's own credentials; HTML + plain text.
- **Weekly briefing**: on the weekly run, a short "this week in your area" paragraph above the picks, using only the picked papers' verified claims. Key mode: the user's own model writes it. Agent mode: the host app's model writes it (`delta_submit_briefing`), shown in the HTML and Markdown digest, not emailed. Basic mode: none.
- **MCP server** (`dradar mcp`, stdio) with two tool sets, 16 tools in total. Key-mode tools (7): `delta_radar`, `delta_search`, `delta_ask`, `delta_paper`, `delta_history`, `delta_feedback`, `delta_profile`. Agent-mode tools (9): `delta_radar_start`, `delta_search_start`, `delta_submit_ranking`, `delta_paper_sentences`, `delta_submit_card`, `delta_submit_verdicts`, `delta_submit_themes`, `delta_submit_briefing`, `delta_render`. Tools are registered by mode (ARCHITECTURE §6).
- **Agent skill** (`skill/SKILL.md`): says when to use delta-radar and holds the agent-mode loop step by step. Installed per host (Claude Code `.claude/skills/`, Codex `.agents/skills/`); `dradar skill` prints it and `dradar init` prints the install line.
- **GitHub Action template** that runs the radar on schedule in the user's own repo and emails the digest. Key mode or basic mode only; it never uses `CLAUDE_CODE_OAUTH_TOKEN` or any other AI-app login.

### 5.8 Feedback and Ask
- `dradar useful <id>` / `dradar skip <id>` (also from MCP and the HTML page via copyable commands). Stored locally; useful papers count as seeds, skipped ones don't come back; powers the eval.
- `dradar ask "<question>" [--file path]`: local technique tags for the file, question redacted (code blocks, paths, identifiers, secrets), search recent cache + arXiv, rerank, verified cards. Key mode and agent mode only (agent mode runs it through the search loop); not available in basic mode.

## 6. Not in v1
Web app, accounts, server, payments, hosted index, lab/team mode, prediction ledger, quiz/learning mode, Notion/Obsidian/Slack delivery, telemetry, non-arXiv sources other than the plugin interface (bioRxiv is v1.1). Also not in v1: MCP sampling (revisit when Claude Code documents support); agent mode in apps other than Claude Code and Codex (Antigravity CLI, Cursor and others, until each is tested); a local entailment model; `dradar send` and emailed or scheduled agent-mode runs.

## 7. Non-functional requirements
- **Privacy:** code never leaves the machine. Providers see only the allowlisted fields (ARCHITECTURE §3). Plain data statement in the README. No telemetry. By run mode: in key mode delta-radar sends the allowlisted fields to the user's chosen provider; in agent mode delta-radar makes no model calls and the host app sees only what its own model reads through MCP tool results (paper text, technique terms, notes), never file contents or paths; in basic mode nothing goes to a model. A free Gemini API key works in key mode, but Google may use free-tier content to improve its products (the README says so plainly).
- **Trust:** 0 unsupported claims among 50 hand-checked verified claims, in key mode and in agent mode (Gate A and Gate A2).
- **Cost:** in key mode (user's key) radar ≤ $0.10 per profile per run with a small model for rerank/verify; search ≤ $0.50 per set; a "free" profile using Ollama, Groq or a free Gemini key. `dradar cost` shows spend. Agent mode counts against the user's plan limits; basic mode is free.
- **Speed:** radar on a cached window ≤ 60 s per profile; search ≤ 3 min; every agent-mode tool call answers in < 45 s.
- **Reliability:** idempotent steps, retries with backoff, works offline on cached data, clear error messages.
- **Portability:** macOS, Linux, Windows (WSL at least); Python 3.11+.
- **Security:** `docs/SECURITY_PLAN.md` (CI gate, Trusted Publishing, pinned deps, prompt-injection defences).

## 8. Gates
- **Gate A (quality, before public release):** EVAL.md. Radar beats keyword and Semantic Scholar baselines blind on ≥ 7 of 10 profiles with mean precision@3 ≥ 0.67; search sets judged useful on ≥ 4 of 5 ideas with mean must-have recall ≥ 0.6; 0 unsupported claims among 50 hand-checked verified claims. Gate A runs in key mode; basic mode is reported as an extra baseline.
- **Gate A2 (agent mode, after Phase 6 and before the release and the beta):** EVAL.md part D. Mean precision@3 of agent mode at least key mode's minus 0.10 (same blind labelling session) and 0 unsupported among 50 hand-checked agent-mode claims in Claude Code; Codex gets a reduced check. If a claim fails, agent mode is off in v0.1.0; if only precision fails, it ships as "preview" with the numbers.
- **Gate B (adoption, ~2 weeks after the beta):** ≥ 5 outside people install and get a result without help; ≥ 3 still running it after 2 weeks; ≥ 2 name a paper it found that their usual method missed and that they acted on.
- **Business gate (optional, after Gate B):** ≥ 1 lab agrees in writing to a paid pilot at a price they name. Only then: lab mode, hosted index (metadata + verified claims only; never redistribute full text).
