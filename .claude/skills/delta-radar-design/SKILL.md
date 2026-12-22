---
name: delta-radar-design
description: Design rules for everything a delta-radar user sees - CLI output, the HTML reading view, email digests, README and error messages. Use before building or changing any of them, then use frontend-design for the visual details.
---

# delta-radar design rules

Users: AI/ML engineers and researchers (incl. bio-ML) who already read papers seriously and often run their own pipelines. They want to choose well and trust what they read, then do the reading themselves. Read `docs/DESIGN.md` for the views and `docs/COMMUNITY.md` for what users asked for.

## Principles
1. **Quiet.** Max 3 radar picks. Empty is a good result, said calmly.
2. **Evidence one step away.** Every claim → its exact sentence → link to that place in the paper.
3. **Short.** One-liner, why for *your* work, what to try, where to start reading.
4. **Plain words, numbers over adjectives.** No hype words ("revolutionary", "game-changing"), no emoji, no "AI magic".
5. **Yours.** Works offline from cache; every view exports; nothing phones home.

## The five flows and their success tests
| Flow | Success test |
|---|---|
| First run: install → `dradar init` → `dradar radar` | First useful result < 5 min with no docs open; every prompt in `init` has a sensible default |
| Weekly radar (terminal or email) | Decide read/skip for each pick in < 30 s |
| Idea search → reading set | Themes make sense to someone new to the idea; export works in one command |
| Find an old paper | Found with one remembered word in ≤ 2 commands |
| Trust check | From any claim to its source sentence in one step |

## States to design every time
Loading/fetching (with what's happening and rate-limit waits), empty, partial (paper HTML missing → PDF fallback note), error (what happened + what to do), offline (cached results + note).

## Copy rules
- Say what happens and what is sent: "Sends technique names and paper text to Anthropic. Never your code."
- Every view's header says how the picks were ranked, with the exact strings in `docs/DESIGN.md` ("Run mode in every view"). In agent mode say plainly what the AI app sees: "Your AI app reads paper text and technique names through delta-radar's tools. delta-radar returns no file contents or paths."
- Errors: cause + next step. "arXiv is busy (HTTP 503). Retrying in 30 s. Run with --offline to use the cache."
- Dates as "8 Dec 2026"; counts as "3 of 412 new papers".

## HTML view checks (must pass)
Self-contained file (no external requests) · works without JS (JS only for history search) · `prefers-color-scheme` light/dark · 375 px and 1280 px · keyboard navigation with visible focus · contrast ≥ 4.5:1 · Jinja autoescape, no raw paper text as HTML · `<meta http-equiv="Content-Security-Policy">` that blocks remote loads · long titles and missing fields don't break layout. Verify with `webapp-testing` screenshots.

## Visual direction
Lab-notebook calm: system font stack, a monospace face for quotes and IDs, generous line height, one accent colour reserved for "verified" source chips and the primary action, no decorative imagery.
