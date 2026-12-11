---
paths:
  - "src/delta_radar/profile/**"
  - "src/delta_radar/redact.py"
  - "src/delta_radar/llm.py"
  - "src/delta_radar/mcp_server.py"
  - "src/delta_radar/agent/**"
  - "src/delta_radar/cli.py"
  - "tests/test_no_leak.py"
---
# Privacy boundary
- Outgoing payloads may contain only the fields in docs/ARCHITECTURE.md §3. Build request bodies from typed pydantic models whose fields are the allowlist; never from raw dicts of scan results.
- The repo scanner produces technique terms locally. File paths, file names, code, function/class names, repo name and git remote never leave the machine.
- Questions pass through `redact.py` before any network call. Redaction has property tests (use `property-based-testing`).
- Agent mode: no MCP tool result contains file paths, file contents or the profile name (profiles appear as `p1`, `p2`…). Host-written search queries are validated and must pass `redact.py` unchanged. Paper text in results is capped and wrapped as untrusted data.
- Product rule 7: never collect, store or pass on an AI app's credentials or session tokens. Detect AI apps by PATH only; never read an AI app's folders or config, never spawn one.
- Any change here must keep `uv run pytest -q tests/test_no_leak.py` green, and the reviewer treats violations as blockers.
