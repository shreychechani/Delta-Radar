---
name: security-gate
description: Run delta-radar's local security gate (secrets, SAST, dependency audit, workflow lint, no-leak and injection tests) and report PASS/FAIL per check. Use before every commit and before any release.
allowed-tools: Bash(uv run *) Bash(uvx pip-audit *) Bash(gitleaks *) Bash(semgrep *) Bash(zizmor *) Bash(git diff *) Bash(git status *)
---

Run each check and print a table: check · command · PASS/FAIL · first relevant line of output. A tool that isn't installed is FAIL with "not installed: <how to install>", never skipped silently.

1. Secrets (gitleaks pinned to v8.30.1; `detect`/`protect` are deprecated since v8.19): `gitleaks git --staged --no-banner --redact -v` (the task's staged work) and `gitleaks git --log-opts="main..HEAD" --no-banner --redact` (commits on this branch)
2. Lint incl. security rules: `uv run ruff check .`
3. Types: `uv run pyright`
4. SAST: `semgrep scan --error --config p/python --config p/owasp-top-ten --config p/secrets .`
5. Dependencies: `uv run pip-audit` (or `uvx pip-audit` if not a dev dependency)
6. Workflows: `zizmor .github/workflows/` (if the folder exists)
7. Privacy: `uv run pytest -q tests/test_no_leak.py` (once it exists)
8. Untrusted text: `uv run pytest -q -m injection` (once those tests exist)
9. Agent-mode validation: `uv run pytest -q -m agent` (once those tests exist)
10. AI-app credentials: `uv run pytest -q tests/test_no_ai_creds.py` (once it exists; grep part and runtime part)

Overall PASS only if every check passes. If something fails, explain the finding and the smallest fix; do not change code unless I ask. Never mark a finding as a false positive without showing why.
