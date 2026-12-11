#!/usr/bin/env bash
# PostToolUse (Edit|Write): format the edited Python file (format only; lint fixes would delete imports mid-edit). Never blocks.
set -u
INPUT=$(cat)
FILE=$(printf '%s' "$INPUT" | python3 -c 'import sys,json; print(json.load(sys.stdin).get("tool_input",{}).get("file_path",""))' 2>/dev/null || true)
FILE="${FILE//\\//}"
case "$FILE" in
  *.py)
    cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
    [ -f pyproject.toml ] || exit 0
    uv run --quiet ruff format --quiet "$FILE" >/dev/null 2>&1 || true
    ;;
esac
exit 0
