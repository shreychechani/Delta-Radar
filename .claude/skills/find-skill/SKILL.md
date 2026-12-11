---
name: find-skill
description: Find, vet and add a skill, plugin or MCP server that delta-radar needs but doesn't have yet. Use whenever a task would be done better with an existing skill or plugin than from scratch, or when a plan lists a capability the repo lacks. Searches trusted sources only, vets every file, and asks Shrey before adding.
argument-hint: "<what capability is needed>"
---

# Finding and adding a skill, plugin or MCP server

Goal: give the build the best tools without ever installing something malicious. Fake skills and plugins are common (copycat repos, poisoned "improved" forks, README links to .zip files), so speed never beats vetting.

## 1. Check what we already have
- `.claude/skills/` and `docs/SKILLS.md`; Claude Code's bundled skills (e.g. `/claude-api`, `/verify`); installed plugins (`claude plugin list`).
- If an existing one covers the need, use it and stop.

## 2. Search trusted sources only
In this order:
1. Anthropic's official plugin marketplace `claude-plugins-official` (github.com/anthropics/claude-plugins-official)
2. github.com/anthropics/skills
3. github.com/obra/superpowers
4. github.com/trailofbits/skills
5. github.com/vercel-labs/agent-skills, github.com/supabase/agent-skills (only for their own products)

Use `gh` or WebFetch on those repos. Anything else (skill directories, mirrors, "awesome" lists, forks, `npx skills add …` one-liners, pastebins, URL shorteners) is **not** a source. If only an untrusted source has it, report that and propose writing our own small skill instead.

## 3. Vet it (follow the `skill-vetting` skill)
- Clone into a scratch folder outside the repo: `git clone --depth 1 <canonical repo> /tmp/vet-<name>`; record the commit SHA.
- Read every file in the skill/plugin folder. Run `python3 -I .claude/skills/skill-vetting/scripts/vet_skills.py /tmp/vet-<name>/<path>` and explain each finding.
- Never copy third-party hooks, `settings.json`, shell shims or `openai.yaml`; never run bundled scripts before a human has read them.

## 4. Propose, then wait for Shrey
Show: name · source repo @ SHA · licence · what it adds to which phase/task · files to copy and files left out · scanner findings with explanations · context cost (how big the SKILL.md is) · for plugins, what hooks/MCP servers it runs.
Ask: "Add it? (yes / no)". Do nothing until the answer is yes.

## 5. Add it (only after yes)
- **Skill:** copy only the skill folder into `.claude/skills/<name>/` with its LICENSE; add a row to `docs/SKILLS.md` (source, SHA, licence, use, scan notes); mention it in CLAUDE.md's skill table if it maps to a kind of work; commit on the current task branch.
- **Official plugin:** `claude plugin install <name>@claude-plugins-official --scope project` (asks Shrey), add it to `enabledPlugins` in the settings proposal for Shrey (Claude doesn't edit `.claude/settings.json`), and add a row to `docs/SKILLS.md`.
- **MCP server:** propose the exact `claude mcp add …` line and its scope; Shrey runs or approves it. Prefer none: every MCP server costs context.
- Delete the scratch clone.
