# START HERE — delta-radar with Claude Code

## 1. Create the repo (10 min)
1. On GitHub create **`Delta-Radar`** (exactly this name: `shreychechani/Delta-Radar`; the Python package stays `delta-radar`) as a **public** repo (free CodeQL, branch protection, private vulnerability reporting and unlimited Actions minutes all need public on a free account; you're building in public anyway). Don't add a README or licence (the kit has them).
2. Clone it, unzip this kit into it, then:
   ```bash
   chmod +x .claude/hooks/*.sh
   git add -A && git commit -m "chore: project kit (docs, Claude Code config, vetted skills)"
   git push -u origin main
   ```
3. Repo **Settings**:
   - **Actions → General:** Actions allowed (a previous repo had them switched off).
   - **Code security:** private vulnerability reporting, Dependabot alerts, secret scanning + push protection: on.
   - After Phase 0's first PR shows CI running: **Rules/Branches → protect `main`**: require a PR, require the CI and security checks, block force pushes.

## 2. Install tools (once)
- Claude Code (latest), `uv`, `gh` (run `gh auth login`), `gitleaks`, `semgrep`, `zizmor`, `pyright` (e.g. `npm install -g pyright` or `uv tool install pyright`).
- In Claude Code (terminal), install two official plugins:
  ```
  /plugin install security-guidance@claude-plugins-official
  /plugin install pyright-lsp@claude-plugins-official
  ```
  If the marketplace isn't found: `/plugin marketplace add anthropics/claude-plugins-official`, then retry.

## 3. Keys and guards
- Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY` (or a Groq or OpenAI-compatible key, or a free Gemini key: `GEMINI_API_KEY`). Never paste keys in chat.
- For Gate A2 (agent mode) start Claude Code without `ANTHROPIC_API_KEY` exported: Claude Code bills an exported key instead of your subscription. Check `/status`.
- Set a monthly spend limit in the Anthropic Console (e.g. $30 to start).
- The repo's `.claude/settings.json` turns on Claude Code's **sandbox** (shell commands can't read `.env` or write `eval/labels/`, and only reach package hosts without asking), blocks reading `.env`, asks before commit/push/PR/publish, and runs three hooks (format on edit, lint + fast tests before Claude says "done", and a guard for human-only files). If the sandbox blocks something legitimate, Claude will tell you; you decide whether to allow it.
- Tests that call real APIs are skipped unless you set `DELTA_LIVE_TESTS=1` yourself.

## 4. Start
```bash
claude --model opusplan
```
Run `/doctor` and `/doctor prompt-audit`, then paste the prompt in `FIRST_PROMPT.md`. Then for every phase (you type these; Claude can't start them itself):
```
/plan-phase 0      → read the plan, answer "yes" or give changes
/build-task 0.1    → review the evidence, say "commit", then "PR"; merge on GitHub when CI is green
/build-task 0.2    → …
```
Gate A: `/eval-gate all`. You label papers yourself in your own terminal: `uv run dradar eval label`. Gate A2 (agent mode, after Phase 6): `/eval-gate a2`; you label again, blind.

## 5. Session habits
- Explore → plan → code → commit. Give the file, the symptom and what "done" looks like.
- Watch the first minute; press **Esc** when it drifts; **/rewind** undoes.
- After two failed corrections: `/clear` and write one better prompt.
- `/clear` between tasks; `/compact focus on <task>` in long ones; `/rename` for multi-day work; `/btw` for side questions.
- `/usage` daily; `/effort high` for design, `/effort low` for small edits; "ultrathink" for one hard question.
- `/context` when things feel slow; turn off MCP servers you don't use. Personal notes go in `CLAUDE.local.md` (git-ignored).

## 6. Early testers
Invite the people who replied to your posts by DM or email (keep their names out of the repo; credit someone in `docs/COMMUNITY.md` only if they say yes). Ask each for a test profile for the Gate A eval (repo, notes or seed papers) and two weeks of use during the beta. Keep your own list of who you contacted in `CLAUDE.local.md` or outside the repo.

## 7. Before the first release (after Gate A2)
1. **PyPI:** create an account with 2FA. Under *Your projects → Publishing*, add a **pending publisher**: project `delta-radar`, owner `shreychechani`, repo `Delta-Radar` (exact GitHub name, capitalised), workflow `release.yml`, environment `release`.
2. **GitHub:** Settings → Environments → create `release` with yourself as required reviewer.
3. Then run `/release 0.1.0`. Releases go through a PR and your approval in the `release` environment; no PyPI token is ever stored.
