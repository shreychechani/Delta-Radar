# delta-radar — Design (CLI, HTML reading view, email)

Full rules are in the `delta-radar-design` skill. Feel: calm, precise, typographic, like a good lab notebook. The user does the reading; we help them choose and trust.

## Principles
1. **Quiet.** At most 3 picks in radar mode. An empty run is a good result: "Nothing relevant this week. That's the point."
2. **Show the evidence.** Every claim shows its source sentence one click (or one line) away, with a link to that place in the paper.
3. **Short.** One-liner, why it matters to *your* work, what to try, where to start reading. No walls of summary.
4. **Plain words.** Numbers over adjectives. No "AI magic", no hype, no emoji in output.
5. **Yours.** Everything works offline from the local cache; every view can be exported.

## CLI output (`rich`)
```
dradar · radar · my-rag-app · week of 8 Dec 2026 · 3 of 412 new papers
ranked by <model> (key mode)

1  Late-interaction rerankers at 4x lower latency            2512.01234
   Why for you: it is about the cross-encoder reranking step your project relies on. (model's opinion, not checked against the paper)
   Try: distil your reranker into a ColBERT-style model; read §3 and Table 2 first.
   Claims (3 verified) → dradar paper 2512.01234

   useful: dradar useful 2512.01234   skip: dradar skip 2512.01234
```
In basic mode, and in key mode until there are checked cards, each pick shows its why-line, the abstract (at most 600 characters) and its links:
```
dradar · radar · my-rag-app · week of 8 Dec 2026 · 2 of 412 new papers
matched locally, not AI-ranked (basic mode)

1  Late-interaction rerankers at 4x lower latency            2512.01234
   Matches your work on: reranking, dense retrieval
   <the abstract>
   https://arxiv.org/abs/2512.01234 · code: https://github.com/x/y

   useful: dradar useful 2512.01234   skip: dradar skip 2512.01234
```
- The header's period is `week of <start>` for 7 days, today's date for 1, else `last N days`.
- A quiet run says `Nothing relevant this week. That's the point.` (7 days) or `Nothing relevant this time. That's the point.` With no papers at all: `No new papers in the last N days.`
- A why-line a model wrote is always shown as `Why for you: <why> (model's opinion, not checked against the paper)`, in every view. Basic mode never says "Why for you".
- A trusted name adds `From an author you trust` or `From a venue you trust`. A run repeated on the same day ends with `Same result as earlier today. For a new match: dradar radar --again`.
- Warnings go to stderr. `--json` prints `{"results": […], "warnings": […]}` and nothing else on stdout.
- A new run with at least one pick is also saved as Markdown in `.delta/digests/radar-<date>.md` (local date; a later run that day replaces it), and the screen ends with `Saved in .delta/digests/radar-<date>.md`. The digest has the same content with the whole abstract. All profile, paper and model text in it is escaped; the only links delta-radar writes are the arXiv page and the stored code link. A viewer may still link a bare email address in the text, because escaping `@` cannot stop GFM autolinks.
- `--all` runs every project set up on this machine, a blank line between. A project that is gone, broken or empty is a warning; exit 1 only if none could run. A model error stops the rest, after what is finished is printed.
- Width-aware, works without colour (`NO_COLOR`), `--json` for scripts.
- Errors say what happened and what to do next ("arXiv is rate-limiting; retrying in 3 s").

## HTML reading view (`dradar open`)
One self-contained file: inline CSS, no external fonts/scripts/CDNs, works offline and in email clients (email version is a simplified table layout).
- **Header:** profile name, mode (radar / search set / history), how it was ranked (see "Run mode in every view"), date range, counts.
- **List:** cards with title, authors (first 3 + "et al."), date, why-line, tags (matched terms), badges ("code", "trusted author").
- **Card expanded:** one-liner, plain explanation, what to try, read-first sections, claims; each claim has a source chip `§4.1` that reveals the exact sentence inline (details/summary, no JS needed) and links to the arXiv HTML anchor.
- **Search sets:** grouped by theme, with the idea text at the top and an export bar (Markdown · BibTeX).
- **History:** a search box (small inline JS, optional; page still usable without it), filter by profile/date/useful.
- Light and dark (`prefers-color-scheme`), readable at 375 px and 1280 px, keyboard navigable, visible focus, contrast ≥ 4.5:1, system font stack + monospace for quotes.
- Copyable feedback commands next to each paper.

## Email
Subject: `delta-radar · 3 papers for my-rag-app · week of 8 Dec`. Optional briefing paragraph first (key mode only; basic mode has none), then the 3 cards, or in basic mode the 3 abstracts with matched terms (no expanded claims; link "see sources" to the arXiv page). Plain-text part always included.

## Run mode in every view
Every view (CLI, HTML, Markdown, email) says in its header how the picks were ranked, with exactly these strings:
- key mode: `ranked by <model> (key mode)`
- agent mode: `ranked by your AI app (agent mode)`
- basic mode: `matched locally, not AI-ranked (basic mode)`

The string comes from `shown.ranked_by`, so history rows keep the mode they were made in (a small tag on each row). Claims whose support was checked by the host app are labelled `support checked by your AI app`. Basic-mode items show the abstract and "Matches your work on: <terms>": no one-liner, no claims, no "what to try". Email exists in key and basic modes only.

Setup text printed by `dradar init` and `dradar doctor` (printed only; delta-radar never writes into another app's config). Check the exact commands against the current Claude Code and Codex docs when they are built in Phase 6:
- Claude Code: `claude mcp add --transport stdio delta-radar -- dradar mcp`, then `mkdir -p .claude/skills/delta-radar && dradar skill > .claude/skills/delta-radar/SKILL.md`
- Codex: `codex mcp add delta-radar -- dradar mcp`, then `mkdir -p .agents/skills/delta-radar && dradar skill > .agents/skills/delta-radar/SKILL.md`

`dradar doctor` warning when `ANTHROPIC_API_KEY` is set: "ANTHROPIC_API_KEY is set. Claude Code uses this key instead of your Claude subscription and bills your API account: in interactive mode it asks once and remembers your answer; with `claude -p` it always uses the key. Run /status in Claude Code to check. To use your plan, start Claude Code without the variable. Monthly API credits in Max and Ultra plans can't be used in Claude Code."

README requirements (written in task 6.5): a "Which mode is for me?" table (the PRD §5.0 table in plain words), and a Gemini free-tier note: "A free Gemini API key works in key mode. On the free tier Google may use what you send and what the model returns to improve its products, and human reviewers may read it. delta-radar sends technique names, your notes, seed paper titles, trusted author or venue names you chose, your idea text, your redacted questions and paper text, never your code; keep confidential details out of your notes. Google's OpenAI-compatible endpoint is still in beta. In the EEA, Switzerland and the UK, Google's paid-service data terms apply to free use too." The README does not promise agent mode for Gemini, Cursor or Antigravity until each is tested.

## Checks before "done" for any view
Screenshot at 375 px and 1280 px, light and dark (`webapp-testing`); no external requests (assert in test); long titles and missing fields don't break layout; empty states written.
