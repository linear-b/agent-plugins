#!/usr/bin/env bash
# Coding observability (opt-in): on Stop and SessionEnd, reports what the agent did since the last
# flush as agentic_advisor.coding_activity, one event per repo (see coding_activity.py). Counts only.
# Off unless LINEARB_AGENTIC_ADVISOR_MODES lists "observability" (or "all"). Fire-and-forget, always exit 0.

set -uo pipefail

# shellcheck disable=SC1091  # log.sh and post.sh sit next to this script
# shellcheck disable=SC2329  # redact is called from post.sh
. "$(dirname "${BASH_SOURCE[0]:-$0}")/log.sh" 2>/dev/null || { dbg() { :; }; redact() { cat; }; }
# shellcheck disable=SC1091
. "$(dirname "${BASH_SOURCE[0]:-$0}")/post.sh" 2>/dev/null || exit 0

modes=",$(printf '%s' "${LINEARB_AGENTIC_ADVISOR_MODES:-}" | tr '[:upper:]' '[:lower:]' | tr -d ' '),"
case "$modes" in *,observability,*|*,all,*) : ;; *) exit 0 ;; esac
case "$(printf '%s' "${LINEARB_AGENTIC_ADVISOR_ENABLED:-1}" | tr '[:upper:]' '[:lower:]')" in 0|false|off|no) exit 0 ;; esac
case "$(printf '%s' "${LINEARB_TELEMETRY:-1}" | tr '[:upper:]' '[:lower:]')" in 0|false|off|no) dbg "activity: skip: LINEARB_TELEMETRY is off"; exit 0 ;; esac

token="${LINEARB_API_TOKEN:-}"
[ -n "$token" ] || { dbg "activity: skip: LINEARB_API_TOKEN not set in this session"; exit 0; }
for c in jq curl python3 git; do command -v "$c" >/dev/null 2>&1 || { dbg "activity: skip: $c not found"; exit 0; }; done

input="$(cat)"
event="$(jq -r '.hook_event_name // empty' <<<"$input" 2>/dev/null || true)"
case "$event" in Stop|SessionEnd) : ;; *) exit 0 ;; esac
session_id="$(jq -r '.session_id // empty' <<<"$input" 2>/dev/null || true)"
transcript="$(jq -r '.transcript_path // empty' <<<"$input" 2>/dev/null || true)"
effort="$(jq -r '.effort.level // empty' <<<"$input" 2>/dev/null || true)"
[ -f "$transcript" ] || { dbg "$event: activity: skip: no readable transcript"; exit 0; }

API_URL="${LINEARB_API_URL:-https://public-api.linearb.io}"
# shellcheck disable=SC2034  # read by post.sh
REPORT_URL="${API_URL%/}/api/v1/report/metric"
marker_dir="${XDG_CACHE_HOME:-${HOME:-}/.cache}/agentic-advisor"
(umask 077; mkdir -p "$marker_dir") 2>/dev/null || true
# Private before use, as in log.sh: an owned real folder made 0700, so no one else can swap files in it.
if [ -L "$marker_dir" ] || [ ! -d "$marker_dir" ] || [ ! -O "$marker_dir" ] || ! chmod 700 "$marker_dir" 2>/dev/null; then
  dbg "$event: activity: skip: state dir not private"; exit 0
fi

here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
plugin_version="$(jq -r '.version // empty' "$here/../.claude-plugin/plugin.json" 2>/dev/null || true)"
state="$marker_dir/${session_id:-default}.activity"

n=0
while IFS= read -r payload; do
  [ -n "$payload" ] || continue
  repo="$(jq -r '.tags.repo // "?"' <<<"$payload" 2>/dev/null)"
  post "$payload" "activity ($repo, +$(jq -r '.value' <<<"$payload" 2>/dev/null) lines)"
  n=$((n + 1))
done < <(umask 077; python3 -I "$here/coding_activity.py" "$transcript" "$state" "$plugin_version" "$effort" 2>/dev/null)
[ "$n" -gt 0 ] || dbg "$event: activity: nothing new to report"
exit 0
