# Decision record: open-source, local-first (10–11 Dec 2026)

## Decision
Build `delta-radar`: an MIT-licensed tool that runs on the user's machine (or in their own GitHub Actions) and finds the few new papers that matter to their work, with every claim checked against the paper. It runs in the tools people already use (CLI, Claude Code/Cursor via MCP, an agent skill, email, a local HTML page). The earlier closed SaaS plan (web app, accounts, paid plans) is dropped; it lives in the old Delta repo for reference only.

## Why
- Shrey's LinkedIn post (~42,000 impressions, 30 comments): the pain is real, but serious users build their own LLM pipelines and want control. See `COMMUNITY.md`.
- Open-source digests already exist (ArxivDigest, gpt_paper_assistant, claude-scholar's daily-paper skill, arxiv-mcp-server, many skills). They rank abstracts by keywords or an LLM prompt. None found matches papers to the user's code/seed papers and verifies claims sentence by sentence. That pair is the difference and must be proven (Gate A).
- Semantic Scholar offers free recommendations and embeddings, so "processing papers" alone is not a moat.
- Founder board (three published-framework lenses): closed SaaS scored 3.3/10, open-source 5.0/10; all three voted to fund a narrowed open-source tool.
- Fits Shrey's path: an open, evaluated tool is strong evidence for a frontier-lab role; a company stays possible later.

## Follow-up input (11 Dec)
A commenter (an ML scientist working on bio papers) asked for two modes (idea search + periodic newsletter), a searchable history, an HTML reading view, and a BYOK Monday briefing, and offered to contribute. All are in PRD v2.1.

## Kill or pivot signals
- Gate A fails after the fixes in EVAL.md → publish the eval, stop.
- Gate B: fewer than 3 people still using it after 2 weeks → keep as a portfolio project.
- No lab accepts a paid pilot by end of Feb 2027 → stays open source only.
