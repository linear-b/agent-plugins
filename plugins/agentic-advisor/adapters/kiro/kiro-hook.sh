#!/usr/bin/env bash
# Starts the Kiro CLI (V3) adapter from ~/.kiro/hooks/agentic-advisor.json: kiro-hook.sh trigger|report
# Kiro adds stdout to the context and reads exit 2 as "block": only a real hold may answer it, never a broken Python.
here="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || exit 0
command -v python3 >/dev/null 2>&1 || exec "$here/../../hooks/run.sh" "${1:-}"   # logs that the hooks are off
out="$(python3 -EsB "$here/kiro_hook.py" "${1:-}" 2>/dev/null)"; rc=$?
if [ "$rc" -eq 3 ]; then printf '%s\n' "$out" >&2; exit 2; fi
[ -z "$out" ] || printf '%s\n' "$out"
exit 0
