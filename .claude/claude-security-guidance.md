# Security guidance for delta-radar (read by the security-guidance plugin)

- Code never leaves the user's machine. Outgoing requests may contain only the fields in docs/ARCHITECTURE.md §3. Flag any request body built from file contents, file paths, function names, repo names or environment variables.
- Paper text, abstracts, titles, model output and MCP tool inputs are untrusted. Never pass them to a shell, eval/exec, file paths, SQL string building, or HTML without escaping (Jinja autoescape stays on; no `|safe` on them).
- API keys come only from environment variables or the OS keyring. Never log them, never write them to the cache, config or error messages.
- Network calls only in src/delta_radar/sources/ (incl. full text and Semantic Scholar), llm.py, deliver/email.py, and embed.py for the one-time pinned model download. arXiv: one request every 3 seconds, one connection.
- GitHub workflows: actions pinned to commit SHAs, least-privilege permissions, no pull_request_target with PR checkout, no secrets in logs.
- Never read, store or pass on any AI app's credentials or session tokens (`~/.claude`, `~/.codex`, `~/.gemini`, `~/.agents`, `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_AUTH_TOKEN`); detect AI apps by PATH only. In agent mode every submission from the host app is untrusted and must be validated; no MCP tool result may contain file paths, file contents or the profile name.
- Don't disable or weaken tests in tests/test_no_leak.py, tests/test_no_ai_creds.py, any test marked injection or any test marked agent.
