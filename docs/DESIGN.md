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

1  Late-interaction rerankers at 4x lower latency            2512.01234
   Why for you: your repo uses a cross-encoder reranker (sentence-transformers); this cuts its cost.
   Try: distil your reranker into a ColBERT-style model; read §3 and Table 2 first.
   Claims (3 verified) → dradar paper 2512.01234

   useful: dradar useful 2512.01234   skip: dradar skip 2512.01234
```
- Width-aware, works without colour (`NO_COLOR`), `--json` for scripts.
- Errors say what happened and what to do next ("arXiv is rate-limiting; retrying in 3 s").

## HTML reading view (`dradar open`)
One self-contained file: inline CSS, no external fonts/scripts/CDNs, works offline and in email clients (email version is a simplified table layout).
- **Header:** profile name, mode (radar / search set / history), date range, counts.
- **List:** cards with title, authors (first 3 + "et al."), date, why-line, tags (matched terms), badges ("code", "trusted author").
- **Card expanded:** one-liner, plain explanation, what to try, read-first sections, claims; each claim has a source chip `§4.1` that reveals the exact sentence inline (details/summary, no JS needed) and links to the arXiv HTML anchor.
- **Search sets:** grouped by theme, with the idea text at the top and an export bar (Markdown · BibTeX).
- **History:** a search box (small inline JS, optional; page still usable without it), filter by profile/date/useful.
- Light and dark (`prefers-color-scheme`), readable at 375 px and 1280 px, keyboard navigable, visible focus, contrast ≥ 4.5:1, system font stack + monospace for quotes.
- Copyable feedback commands next to each paper.

## Email
Subject: `delta-radar · 3 papers for my-rag-app · week of 8 Dec`. Optional briefing paragraph first (BYOK), then the 3 cards (no expanded claims; link "see sources" to the arXiv page). Plain-text part always included.

## Checks before "done" for any view
Screenshot at 375 px and 1280 px, light and dark (`webapp-testing`); no external requests (assert in test); long titles and missing fields don't break layout; empty states written.
