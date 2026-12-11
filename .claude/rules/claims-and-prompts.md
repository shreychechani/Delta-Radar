---
paths:
  - "src/delta_radar/cards/**"
  - "src/delta_radar/match/**"
  - "src/delta_radar/search/**"
  - "src/delta_radar/briefing.py"
  - "src/delta_radar/llm.py"
  - "docs/PROMPTS.md"
---
# Claims, prompts and model calls
- Prompt text lives in `src/delta_radar/prompts/` (one source for `llm.py` and `skill/SKILL.md`; `tests/test_skill_prompts.py` keeps them in sync); until a file exists, docs/PROMPTS.md is the spec. Implement exactly; change the spec first (architect), then the code.
- Every model call goes through `llm.py` with a task name (`rerank`, `verify`, `card`, `expand`, `briefing`) so cost is logged and the model is configurable. Use the bundled `/claude-api` skill for Anthropic specifics (current model IDs, caching, JSON).
- Paper text and user notes are wrapped as untrusted data (`<paper id=…>`). Model output is parsed with pydantic and never executed or used as a path.
- A claim is shown only if `verified` is true (quote match + "supports"). Fewer than 2 verified claims → abstract fallback.
- Prompts must also work on small open models (Ollama/Groq presets): short, explicit JSON schemas.
