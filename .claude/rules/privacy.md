---
paths:
  - "src/delta_radar/profile/**"
  - "src/delta_radar/redact.py"
  - "src/delta_radar/llm.py"
  - "src/delta_radar/mcp_server.py"
  - "src/delta_radar/cli.py"
  - "tests/test_no_leak.py"
---
# Privacy boundary
- Outgoing payloads may contain only the fields in docs/ARCHITECTURE.md §3. Build request bodies from typed pydantic models whose fields are the allowlist; never from raw dicts of scan results.
- The repo scanner produces technique terms locally. File paths, file names, code, function/class names, repo name and git remote never leave the machine.
- Questions pass through `redact.py` before any network call. Redaction has property tests (use `property-based-testing`).
- Any change here must keep `uv run pytest -q tests/test_no_leak.py` green, and the reviewer treats violations as blockers.
