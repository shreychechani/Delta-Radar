---
paths:
  - ".github/**"
  - "templates/github-action/**"
---
# GitHub workflows and the Action template
- Pin every action to a full commit SHA (comment the version). Least-privilege `permissions:` per job; default `contents: read`.
- No `pull_request_target` that checks out PR code. No secrets in logs; no untrusted input (titles, branch names, issue text) interpolated into `run:` lines.
- Releases: Trusted Publishing (OIDC) from a protected `release` environment; no PyPI tokens.
- Run `zizmor` and the `agentic-actions-auditor` skill on every workflow change.
- The Action template runs in key mode or basic mode only. It never uses `CLAUDE_CODE_OAUTH_TOKEN` or any other AI-app login or session token (product rule 7).
