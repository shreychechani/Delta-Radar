# CR-001 — Shrey's decisions

Answers to the questions raised when CR-001 was reviewed in the first session. **Apply these together with `CR-001-run-modes.md`.** Where a decision here differs from the CR text, this file wins.

## Already done before the first commit (not part of the CR edits)
- Repo layout: the kit lives at the repo root. GitHub repo is **`shreychechani/Delta-Radar`** (keep this exact name, capital letters included). The Python package stays `delta-radar`, the command `dradar`. START_HERE §1 and §7 (PyPI trusted publisher: repo `Delta-Radar`), PRD header and TASKS 0.1 updated.
- Sandbox `allowedDomains` now include `api.github.com` and `semgrep.dev` (Shrey edited `.claude/settings.json`).
- gitleaks pinned to **v8.30.1** (latest release, 21 Mar 2026). `detect`/`protect` are deprecated since v8.19. Commands now: staged work `gitleaks git --staged --no-banner --redact -v` (checked: exits 1 on a staged fake token); branch commits `gitleaks git --log-opts="main..HEAD" --no-banner --redact`; full history `gitleaks git --log-opts="--all" --no-banner --redact`. Updated in `security-gate`, `release` and SECURITY_PLAN. CI `security.yml` (Phase 0.3) must use the same version and commands.

## Decisions
| # | Topic | Decision |
|---|---|---|
| Q2 | Gate A and agent mode | **Split.** Gate A = key mode, in its planned slot. **Gate A2 = agent mode**, before the beta. Update EVAL, BUILD_PLAN, PRD §8, `eval-gate` accordingly. |
| Q3 | Host apps in v1 | **Claude Code and Codex.** Gemini via Antigravity CLI only after it is tested (see fact check below); the README must not promise Gemini agent mode until then. Gemini users get **key mode with a free Gemini API key**. Skill trigger tests (BUILD_PLAN 6.2) run in Claude Code and Codex. |
| Q4 | Agent-mode claims | dradar always runs the quote match locally (the hard check). The host must return a verdict for **every** claim; any claim without `supports` is dropped. These claims are labelled **"support checked by your AI app"**. No local entailment model in v1. |
| Q5 | Schedules, GitHub Action, email | **Key and basic modes only.** The Action template must never use `CLAUDE_CODE_OAUTH_TOKEN` (or any AI-app login). No `dradar send` command in v1. Fix the CR's "email: all modes". |
| Q6 | gitleaks | Done (above). |
| Q7 | Calendar | Beta moves back **one week**; Gate B shifts with it. Gate A is unchanged. Gate A2 goes between Phase 6 and the release, before the beta. (The calendar dates live only in `SCHEDULE.local.md`; this repo is public.) |

## Other review points, accepted
- **MCP tool count:** 7 key-mode tools is correct. Fix BUILD_PLAN 6.1 ("6 tools") and state the total including CR-001's 9 agent-mode tools.
- `guard.sh` stays as it is.
- **Product rule 7** (Anthropic's wording, applied to every AI app): *delta-radar never collects, stores or passes on any AI app's credentials or session tokens.* Source: code.claude.com/docs/en/legal-and-compliance ("may not collect, store, or intermediate Claude.ai credentials or session tokens").
- **`dradar doctor`** warning when `ANTHROPIC_API_KEY` is set: Claude Code uses the key instead of the subscription (in interactive mode it asks once and remembers; in `-p` mode it always uses the key) → "check `/status`". Also note Max-plan API credits can't be used in Claude Code.
- **README Gemini free-tier note:** human reviewers may read inputs and outputs; Google uses free-tier content to improve products; the user's **notes and idea text are sent too** (not only paper text and technique names); the OpenAI-compatible endpoint is **in beta**. (EEA/UK/Switzerland: paid-terms rules apply to unpaid use.)
- **Agent-mode eval (Gate A2):** generate and store the lists first, then label later mixed in with the key-mode and baseline lists (blind). Record host app, model and version for every agent-mode list.
- **#19 network rule:** the Ollama probe lives in `llm.py` (not `modes.py`). Detecting AI apps is PATH-only (`shutil.which`); never read `~/.claude`, `~/.codex`, `~/.gemini` or any app config. `dradar init` / `doctor` print setup lines; they never write into another app's config.
- **#20 credential test:** keep the grep test (it must skip its own list of paths) **and** add a runtime test: a `sys.addaudithook` on `open` events during a full pipeline run asserts nothing is opened under AI-app folders.
- **#21 missing pieces to add:** a `runs` table (run_id, mode, shortlist, expiry 2 h, host info); a `ranked_by` field on shown items/cards (feeds DESIGN's "ranked by …" header); `GEMINI_API_KEY` in `.env.example`; `test_no_leak.py` extended to **MCP tool results** (no file paths or contents); where the skill is installed per host (Claude Code `.claude/skills/`, Codex `.agents/skills/`); a cap on paper text per tool result (method/results sentences first) to protect plan limits and host context.
- **#22 rule 6, restated:** *Paper text is untrusted input: it is passed as quoted data with instructions to ignore any instructions inside it. delta-radar never sends the profile name to a provider, and no tool result contains file paths or file contents.*
- **#23 prompts:** prompt specs live in **`src/delta_radar/prompts/`** as the single source of truth, used by `llm.py` and by the skill build, with a test that the skill's prompt sections match. PROMPTS.md describes and points to them. The architect confirms this in the plan (it changes ARCHITECTURE §1).
- **#24 validation:** briefing check is best-effort and enforceable parts only: no arXiv IDs outside the picks, no URLs, length caps. Strip HTML **and** markdown links/images and control characters from every submission.

## Fact check (official pages, checked before Phase 0)
- Claude plans: API is billed separately; Max, Ultra and Team include monthly API credits (support.claude.com/en/articles/9876003); those credits can't be used in Claude Code (…/11145838).
- Claude Code does not document MCP sampling (code.claude.com/docs/en/mcp); it does document elicitation.
- Codex docs moved to learn.chatgpt.com. Codex CLI, IDE extension and the ChatGPT desktop app share one MCP config with stdio support; skills load from `.agents/skills` (repo) and `~/.agents/skills` (user).
- Gemini CLI: geminicli.com says "Gemini CLI is being replaced by Antigravity." **Antigravity CLI (`agy`)** documents local stdio MCP servers (`<workspace>/.agents/mcp_config.json` or `~/.gemini/config/mcp_config.json`; `agy mcp add …`) and Agent Skills (`.agents/skills/`), and sign-in with a personal Google account (Free, Pro or Ultra). Source: antigravity.google/docs/mcp, /docs/skills, /docs/install. **Not yet tested by us** → stays out of the v1 promise (Q3).
- Gemini API OpenAI-compatible endpoint `https://generativelanguage.googleapis.com/v1beta/openai/` works with the `openai` SDK; "still in beta"; docs moved to aistudio.google.com/docs/openai.
