# What users told us (and what we did with it)

Source: replies to two public LinkedIn posts by the maintainer (Dec 2026). Post 1 asked "How do you find papers right now?" (about 42,000 impressions, 30 comments). Post 2 announced an open-source build and asked "If you could add one thing to your paper workflow tomorrow, what would it be?" (about 6,000 impressions). Paraphrased. Commenters are described by role only; nobody is named here without their permission.

## Patterns from post 1
1. Many people built their own pipeline: keyword scripts, LLMs that grade papers against their work, lab tools.
2. The good ones rank against the user's project, not a topic list.
3. Even with AI, the pile grows faster than anyone can read.
4. Most still want to do the reading themselves.
5. Trust still comes from people: journals, researchers, posters, recommendations.

## Specific asks → product decisions
| Who (role) | What they said | What we build |
|---|---|---|
| ML scientist (bio) | Two run options: **project-based search** to build a set of papers for an idea, and a **periodic newsletter** search (weekly?) to keep up with the field | Search mode (`dradar search`) + Radar mode (`dradar radar`, weekly default) |
| ML scientist (bio) | **History** of papers that passed the weekly search, to find "that one paper" later | `dradar history` / `dradar find` with full-text search |
| ML scientist (bio) | **Nice UI**, maybe HTML, for reading the list and opening links | `dradar open` self-contained HTML reading view |
| ML scientist (bio) | **BYOK Monday morning briefing** | Weekly briefing written by the user's own model, from verified claims only |
| ML scientist (bio) | Offered to share their own bio-paper pipeline | Source plugin interface; bioRxiv as the first community source (v1.1) |
| Research software engineer | LLM ranks a few papers weekly from a set of journals; reads them personally; writes their own summary and has the model check it; a new tool "feels unnecessary" | Short cards that point to sections; open and scriptable so it fits existing pipelines; summary-check mode later |
| Independent researcher | LLM ranking with relevance estimates; a "ledger" where the model checks its past predictions; duplicate-paper problems | Version de-duplication from day one; feedback log; prediction ledger later |
| Small-lab founder | Lab software screening all papers against research projects; values being able to tweak it | Config files, plugin sources, open code; lab mode later (business gate) |
| Professor | Wants scans connected to the team's research pipeline to vet ideas | Search mode + JSON output + MCP for pipeline use |
| Quant/AI practitioner | Uses a paper-reading site plus AI suggestions; "probably I need to build an agent" | MCP server and agent skill |
| Clinician working with AI | LLM explains a found paper with questions to check learning | Out of v1 (reading/quiz mode later) |
| Several others | Trust journals, researchers, networks, conference posters | Trusted authors/venues boost in profiles |

## Credits
People who shape the project are credited here only with their explicit permission.
