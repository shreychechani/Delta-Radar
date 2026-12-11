---
paths:
  - "tests/**"
---
# Tests
- Test first (`test-driven-development`). Property tests with Hypothesis for redaction, normalisation, sentence IDs and claim matching (`property-based-testing`).
- Markers: `network` (real network), `slow` (> 2 s), `injection` (prompt-injection fixtures), `agent` (agent-mode submission validation and the AI-credential tests). The Stop hook runs `-m "not network and not slow"`.
- Never weaken, skip or delete a failing test to get green. Fix the code or ask.
