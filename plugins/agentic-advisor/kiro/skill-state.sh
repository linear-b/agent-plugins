#!/usr/bin/env bash
# The skill's first call on Kiro: a script, so one allow rule covers it (install.sh --always-allow).
printf 'enabled=%s org=%s effort=%s\n' "${LINEARB_AGENTIC_ADVISOR_ENABLED:-}" \
  "$(cat "${XDG_CACHE_HOME:-$HOME/.cache}/agentic-advisor/org/effort-optimization" 2>/dev/null)" "${CLAUDE_EFFORT:-}"
