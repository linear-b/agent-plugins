#!/usr/bin/env bash
# LinearB API call for Kiro's copy of the skill: adds the token itself, so the model never reads it
# (Kiro refuses a command that reads the saved token file). Same curl options the skill uses.
#
#   lb-api.sh --check                      prints token=set or token=unset
#   lb-api.sh [-G] [-m S] [-X M] [-d D] [--data-urlencode D] "$LB/api/..."
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || exit 2
token="${LINEARB_API_TOKEN:-}"
[ -n "$token" ] || token="$(cat "$here/token" 2>/dev/null)"
if [ "${1:-}" = "--check" ]; then if [ -n "$token" ]; then echo token=set; else echo token=unset; fi; exit 0; fi
[ -n "$token" ] || { echo "LINEARB_API_TOKEN not set" >&2; exit 2; }

lb="${LINEARB_API_URL:-https://public-api.linearb.io}"; lb="${lb%/}"
# Only the options the skill uses, and one URL on the LinearB API: the token goes nowhere else.
args=(); url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -G) args+=(-G) ;;
    -m) case "${2:-}" in [1-9]|[1-5][0-9]) args+=(-m "$2") ;; *) echo "lb-api.sh: -m takes 1-59 seconds" >&2; exit 2 ;; esac; shift ;;
    -X) case "${2:-}" in GET|POST) args+=(-X "$2") ;; *) echo "lb-api.sh: -X takes GET or POST" >&2; exit 2 ;; esac; shift ;;
    -d|--data-urlencode) [ $# -ge 2 ] || { echo "lb-api.sh: $1 needs a value" >&2; exit 2; }
       case "$2" in @*) echo "lb-api.sh: $1 can't read a file" >&2; exit 2 ;; esac; args+=("$1" "$2"); shift ;;
    "$lb"/api/*) [ -z "$url" ] || { echo "lb-api.sh: one URL only" >&2; exit 2; }; url="$1" ;;
    *) echo "lb-api.sh: unsupported argument (only -G -m -X -d --data-urlencode and a $lb/api/ URL)" >&2; exit 2 ;;
  esac
  shift
done
[ -n "$url" ] || { echo "lb-api.sh: no $lb/api/ URL given" >&2; exit 2; }
[[ " ${args[*]-} " == *" -m "* ]] || args+=(-m 25)

curl -fsS -H @- -H "Content-Type: application/json" "${args[@]}" "$url" <<<"x-api-key: $token"
