#!/usr/bin/env bash
# Stop: if Python files changed, lint + fast tests must pass before Claude finishes. Exit 2 = keep working.
set -u
INPUT=$(cat)
ACTIVE=$(printf '%s' "$INPUT" | python3 -c 'import sys,json; print(str(json.load(sys.stdin).get("stop_hook_active", False)).lower())' 2>/dev/null || echo false)
[ "$ACTIVE" = "true" ] && exit 0
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
[ -f pyproject.toml ] || exit 0
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0
[ -n "$(git status --porcelain -- '*.py' 2>/dev/null)" ] || exit 0

OUT=$(uv run --quiet ruff check . 2>&1) || { echo "ruff check failed — fix before finishing:" >&2; echo "$OUT" | tail -n 30 >&2; exit 2; }
if [ -d tests ]; then
  OUT=$(uv run --quiet pytest -q -x -m "not network and not slow" 2>&1); CODE=$?
  # 5 = no tests collected; not a failure
  if [ $CODE -ne 0 ] && [ $CODE -ne 5 ]; then echo "fast tests failed — fix before finishing:" >&2; echo "$OUT" | tail -n 40 >&2; exit 2; fi
fi
exit 0
