#!/usr/bin/env bash
# PreToolUse (Edit|Write|Bash): block writes to human-only and guard files. Exit 2 = blocked, stderr goes to Claude.
set -u
INPUT=$(cat)
read -r TOOL TARGET < <(printf '%s' "$INPUT" | python3 -c '
import sys, json
d = json.load(sys.stdin); ti = d.get("tool_input", {})
tool = d.get("tool_name", "")
target = ti.get("file_path") or ti.get("command") or ""
print(tool or "unknown", " ".join(target.split()))' 2>/dev/null || echo "PARSE_ERROR ")
TARGET="${TARGET//\\//}"

block() { echo "Blocked by .claude/hooks/guard.sh: $1" >&2; exit 2; }

[ "$TOOL" = "PARSE_ERROR" ] && block "could not read the tool input (is python3 on PATH?). Failing closed."

if [ "$TOOL" = "Edit" ] || [ "$TOOL" = "Write" ] || [ "$TOOL" = "NotebookEdit" ]; then
  case "$TARGET" in
    */eval/labels/*) block "eval/labels/ is written only by Shrey through 'dradar eval label' (blind labelling)." ;;
    */.env.example) exit 0 ;;
    */.env|*/.env.*) block "secrets files are edited by Shrey only." ;;
    */.claude/settings.json|*/.claude/hooks/*) block "Claude Code guard config is changed by Shrey only. Propose the change in chat instead." ;;
  esac
  exit 0
fi

if [ "$TOOL" = "Bash" ]; then
  case "$TARGET" in
    *"eval label"*) block "'dradar eval label' is for Shrey only (blind labelling)." ;;
  esac
  case "$TARGET" in
    *eval/labels*)
      case "$TARGET" in
        *">"*|*tee\ *|*" -i"*|*mv\ *|*cp\ *|*rm\ *|*truncate*|*dd\ *) block "shell writes to eval/labels/ are blocked for Claude (blind labelling)." ;;
        ls\ *|cat\ *|wc\ *|head\ *|tail\ *|git\ diff*|git\ log*|git\ status*) exit 0 ;;
        *) block "shell access to eval/labels/ is read-only for Claude (blind labelling)." ;;
      esac ;;
  esac
fi
exit 0
