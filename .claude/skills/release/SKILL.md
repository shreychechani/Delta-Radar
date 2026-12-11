---
name: release
description: Cut a delta-radar release to PyPI through GitHub Trusted Publishing. Only Shrey starts this.
disable-model-invocation: true
argument-hint: <version, e.g. 0.1.0>
---

Release version $ARGUMENTS. Stop at the first failure and report it.

1. Clean `main`, up to date with origin; CI and security checks green on the last commit (`gh run list --branch main --limit 3`).
2. `/security-gate` → PASS. Full-history secrets scan: `gitleaks git --log-opts="--all" --no-banner --redact` (gitleaks v8.30.1).
3. `open-sourcing` readiness check; `agentic-actions-auditor` on `.github/workflows/` and `templates/`.
4. On branch `release/v$ARGUMENTS`: bump the version in `pyproject.toml`, update `CHANGELOG.md` (what changed, in plain words), commit "release: v$ARGUMENTS", open a PR (asks me). I merge it after CI is green; then `git switch main && git pull`.
5. Build and smoke-test locally: `uv build`, then install the wheel in a fresh venv and run `dradar --version` and `dradar radar --help`. Check `release.yml` exists and the PyPI pending publisher + GitHub `release` environment are set up (START_HERE §7); if not, stop.
6. Ask me to confirm. Then create a signed tag `v$ARGUMENTS` and push it (the push will ask me for permission). The `release.yml` workflow publishes via Trusted Publishing from the protected `release` environment; it needs my approval in GitHub.
7. After publish: `uvx --from "delta-radar==$ARGUMENTS" dradar --version` from a clean machine/venv, and draft the GitHub release notes for me to post.
