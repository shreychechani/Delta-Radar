# Skills, plugins and MCP in this repo

Every third-party skill here was taken from its canonical repository at a pinned commit, read file by file, and scanned with `.claude/skills/skill-vetting/scripts/vet_skills.py` (static, never executes anything). Hooks, `openai.yaml` shims and eval folders were not copied. Re-vet on every update (`skill-vetting`).

## Third-party skills
| Skill | Source @ commit | Licence | Used for | Scan notes |
|---|---|---|---|---|
| mcp-builder | anthropics/skills @ c82f95b | Apache-2.0 | MCP server | reference scripts only run when asked |
| frontend-design | anthropics/skills @ c82f95b | Apache-2.0 | HTML reading view and email look | instructions only |
| webapp-testing | anthropics/skills @ c82f95b | Apache-2.0 | screenshot checks of the HTML view | Playwright helper script runs a local server you start |
| skill-creator | anthropics/skills @ c82f95b | Apache-2.0 | writing the shipped `skill/SKILL.md` and testing when it triggers | eval scripts call `claude -p` locally as a subprocess; the review viewer kills whatever process holds its local port (default 3117) and loads Google Fonts in reports. Run its scripts only when writing the shipped skill, with Shrey watching |
| systematic-debugging | obra/superpowers @ 22f0b46 | MIT | any bug | `find-polluter.sh` runs tests; read before use |
| test-driven-development | obra/superpowers @ 22f0b46 | MIT | every feature/fix | instructions only |
| verification-before-completion | obra/superpowers @ 22f0b46 | MIT | evidence before "done" | instructions only |
| modern-python | trailofbits/skills @ 149d7b2 | CC BY-SA 4.0 | uv, ruff, pyright, pytest, packaging | templates only |
| supply-chain-risk-auditor | trailofbits/skills @ 149d7b2 | CC BY-SA 4.0 | vetting each new dependency | helper scripts query public package metadata |
| differential-review | trailofbits/skills @ 149d7b2 | CC BY-SA 4.0 | security review of diffs | instructions only |
| property-based-testing | trailofbits/skills @ 149d7b2 | CC BY-SA 4.0 | Hypothesis tests for redaction, normalisation, sentence IDs, claim matching | instructions only |
| open-sourcing | trailofbits/skills @ 149d7b2 | CC BY-SA 4.0 | release readiness | `check_readiness.sh` lists tracked files with secret-like names (read-only); `detect_org.sh` reads git remote/log |
| agentic-actions-auditor | trailofbits/skills @ 149d7b2 | CC BY-SA 4.0 | auditing workflows and the shipped GitHub Action template | reference docs contain example attack strings (expected for a security skill) |

Not copied (Claude Code bundles a current version): `claude-api`, used as `/claude-api`.

## Project skills (written for this repo)
`plan-phase`, `build-task`, `review-task`, `security-gate`, `eval-gate`, `release` (workflow; user-invoked) · `delta-radar-design` (design rules) · `skill-vetting` (vetting checklist + scanner) · `find-skill` (find, vet and add a new skill/plugin/MCP server from trusted sources, with Shrey's yes).

## Official plugins (from `claude-plugins-official`; each person installs once)
| Plugin | Why | Needs |
|---|---|---|
| `security-guidance` | Claude reviews its own edits, turns and commits for vulnerabilities; reads `.claude/claude-security-guidance.md` | Python 3.10+, git repo |
| `pyright-lsp` | type errors and go-to-definition after every edit | `pyright-langserver` on PATH (from the `pyright` package) |

## MCP servers
None by default. Add one only after `skill-vetting` and Shrey's OK. Turn off MCP servers you aren't using to save context.

## Licence notes
Third-party skill folders keep their own LICENSE files. Trail of Bits skills are CC BY-SA 4.0: changes to those files stay under CC BY-SA 4.0 with attribution. They are development tools and are not part of the published Python package.
