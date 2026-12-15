#!/usr/bin/env bash
# Fetches the skill's LinearB signals for Kiro's prompt hook, so the model gets the figures as context
# and never handles the token (Kiro's approve-for-me check refuses a skill that calls an API with one).
#
# Usage: signals.sh <cwd> [prompt] [file] [ticket] [decision_id]   prints one "LinearB signals …" block; always exits 0
# file: a held edit's path inside the repo; its local git counts (no names or emails) are graded in the same call.
# ticket, decision_id: the task's, from its prompt's block, so a held edit's call keeps them
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || exit 0
cwd="${1:-.}"; prompt="${2:-}"; file="${3:-}"; ticket="${4:-}"; decision="${5:-}"
lb="${LINEARB_API_URL:-https://public-api.linearb.io}"; lb="${lb%/}"
say() { printf 'LinearB signals (fetched by the plugin hook for %s; use these, never call the API or read a token yourself):\n%s\n' "$lb" "$1"; }

token="${LINEARB_API_TOKEN:-}"
[ -n "$token" ] || token="$(cat "$here/token" 2>/dev/null)"   # saved by install.sh --token
[ -n "$token" ] || { say "unavailable: LINEARB_API_TOKEN not set"; exit 0; }
api() { curl -fsS -H @- -H "Content-Type: application/json" "$@" <<<"x-api-key: $token"; }   # key on stdin, never in argv

# The repo by its exact URL, as the skill does it: user:token@ stripped, .git added.
raw="$(git -C "$cwd" config --get remote.origin.url 2>/dev/null)"
case "$raw" in
  git@*:*)     url="https://$(printf '%s' "${raw#git@}" | sed 's#:#/#')" ;;
  ssh://git@*) rest="${raw#ssh://git@}"; host="${rest%%/*}"
               case "$host" in \[*) host="${host%%]*}]" ;; *) host="${host%%:*}" ;; esac
               url="https://$host/${rest#*/}" ;;
  *)           url="$raw" ;;
esac
[ -n "$url" ] || { say "unavailable: no git remote in $cwd"; exit 0; }
case "$url" in *.git) : ;; *) url="${url%/}.git" ;; esac
rest="${url#*://}"; host="${rest%%/*}"
case "$host" in *@*) url="${url%%://*}://${host##*@}${rest#"$host"}" ;; esac

# Ticket key: from the prompt, else the branch; only a strict key is sent.
key="$(printf '%s' "$prompt" | grep -oE '[A-Z][A-Z0-9]+-[0-9]+' | head -1)"
[ -n "$key" ] || key="$ticket"
[ -n "$key" ] || key="$(git -C "$cwd" branch --show-current 2>/dev/null | grep -oE '[A-Za-z][A-Za-z0-9]+-[0-9]+' | head -1 | tr '[:lower:]' '[:upper:]')"

key="$(printf '%s' "$key" | tr '[:lower:]' '[:upper:]')"; [[ "$key" =~ ^[A-Z][A-Z0-9]+-[0-9]+$ ]] || key=""
# One grade call: LinearB grades repo health, org incidents, the ticket and the file, and keeps the thresholds.
# 8s for the call (a cold start can take ~6s) still leaves git-facts.sh (~0.5s) room inside Kiro's 10s.
facts=""
if [ -n "$file" ]; then   # unreadable history is missing data: never a repo-only grade passed off as the file's
  facts="$(bash "$here/../skills/agentic-advisor/git-facts.sh" "$cwd" "$file" 2>/dev/null)" && [ -n "$facts" ] \
    || { say "unavailable: the git history of $file could not be read (not a calm file)"; exit 0; }
fi
[[ "$decision" =~ ^d_[A-Za-z0-9]+$ ]] || decision=""
body="$(jq -cn --arg u "$url" --arg k "$key" --arg f "$facts" --arg d "$decision" '{repo_url: $u}
  + (if $d == "" then {} else {decision_id: $d} end) + (if $k == "" then {} else {ticket_key: $k} end)
  + (if $f == "" then {} else ($f | fromjson) as $g | {files: [$g.files[].path], git: $g} end)' 2>/dev/null)" || exit 0
err="$(mktemp)" || exit 0
trap 'rm -f "$err"' EXIT
graded="$(api -m 8 -X POST "$lb/api/v1/agentic-advisor/grade" -d "$body" 2> "$err" \
  | jq -c --arg k "$key" '{repo, grade, evidence: (.evidence // "" | .[:1500]), decision_id} + (if $k == "" then {} else {ticket: $k} end)' 2>/dev/null)"
if grep -qE 'error: 40[13]' "$err" 2>/dev/null; then
  say "unavailable: the token was refused (HTTP 401/403) — tell the user to refresh it"; exit 0
fi
say "${graded:-unavailable: the grade call failed (not a calm repo)}"
