#!/usr/bin/env bash
# Starts a hook: run.sh <trigger|report|coding_activity>. Always exits 0, so a broken or missing Python never blocks work.
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || exit 0
python3 -EsB "$here/$1.py" 2>/dev/null && exit 0   # -Es: no PYTHON* variables or user packages; -B: no cache files here
[ "$1" = report ] || exit 0   # one log line per Stop is enough
case "${LINEARB_DEBUG:-1}" in 0|[Ff]alse|FALSE|[Oo]ff|OFF|[Nn]o|NO) exit 0 ;; esac
umask 077
d="${XDG_CACHE_HOME:-${HOME:-}/.cache}/agentic-advisor"
f="$d/report.log"
mkdir -p "$d" 2>/dev/null
# Only in the user's own private folder: anyone else who can write there could swap the log for a link.
[ ! -L "$d" ] && [ -O "$d" ] && chmod 700 "$d" 2>/dev/null || exit 0
if [ -L "$f" ] || { [ -e "$f" ] && { [ ! -f "$f" ] || [ ! -O "$f" ]; }; }; then exit 0; fi
{ echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) skip: python3 is missing or failed, the hooks are off" >> "$f" && chmod 600 "$f"; } 2>/dev/null
exit 0
