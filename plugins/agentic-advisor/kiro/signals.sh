#!/usr/bin/env bash
# Fetches the skill's LinearB signals for Kiro's prompt hook, so the model gets the figures as context
# and never handles the token (Kiro's approve-for-me check refuses a skill that calls an API with one).
#
# Usage: signals.sh <cwd> [prompt]   prints one "LinearB signals …" block; always exits 0
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || exit 0
cwd="${1:-.}"; prompt="${2:-}"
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

# Ticket key: from the prompt, else the branch.
key="$(printf '%s' "$prompt" | grep -oE '[A-Z][A-Z0-9]+-[0-9]+' | head -1)"
[ -n "$key" ] || key="$(git -C "$cwd" branch --show-current 2>/dev/null | grep -oE '[A-Za-z][A-Za-z0-9]+-[0-9]+' | head -1 | tr '[:lower:]' '[:upper:]')"

tmp="$(mktemp -d)" || exit 0
trap 'rm -rf "$tmp"' EXIT
# Time-boxed and in parallel (4s, then 3s for measurements): Kiro gives the hook 10s.
api -m 4 -G --data-urlencode "http_url=$url" "$lb/api/v1/repositories" > "$tmp/repo" 2> "$tmp/repo.err" &
api -m 4 -X POST "$lb/api/v1/incidents/search" -d '{"limit": 50, "sort_by": "issued_at", "sort_dir": "desc"}' > "$tmp/inc" 2>/dev/null &
[ -n "$key" ] && api -m 4 "$lb/api/v1/pm/issues?issue_keys=$key&limit=1" > "$tmp/ticket" 2>/dev/null &
wait

if grep -qE 'error: 40[13]' "$tmp/repo.err" 2>/dev/null; then
  say "unavailable: the token was refused (HTTP 401/403) — tell the user to refresh it"; exit 0
fi
repo="$(jq -c --arg u "$url" 'map(select((.http_url // "" | sub("://[^/@]*@"; "://") | ascii_downcase) == ($u | ascii_downcase))) | .[0] // empty | {id, name}' "$tmp/repo" 2>/dev/null)"
id="$(jq -r '.id // empty' <<<"$repo" 2>/dev/null)"
lines=()
if [ -n "$id" ]; then
  before="$(date -u +%F)"; after="$(date -u -v-30d +%F 2>/dev/null || date -u -d '30 days ago' +%F)"
  lines+=("repo: $repo")
  if api -m 3 -X POST "$lb/api/v2/measurements" -d '{"group_by":"repository","repository_ids":['"$id"'],
    "requested_metrics":[{"name":"commit.activity.rework.rate"},{"name":"pr.merged.without.review.count"}],
    "time_ranges":[{"after":"'"$after"'","before":"'"$before"'"}]}' > "$tmp/m" 2>/dev/null; then
    m="$(jq -c --argjson id "$id" '[.[0].metrics[]? | select(.repository_id == $id)] | .[0] // empty' "$tmp/m" 2>/dev/null)"
    lines+=("last 30 days: ${m:-no activity in the window (dormant)}")
  else lines+=("last 30 days: unavailable (call failed; not a calm repo)"); fi
elif [ -s "$tmp/repo" ]; then lines+=("repo: not found in LinearB ($url)")
else lines+=("repo: unavailable (call failed)"); fi
# Compact: Kiro files hook output over 3,000 characters away instead of showing it.
since="$(date -u -v-30d +%FT%TZ 2>/dev/null || date -u -d '30 days ago' +%FT%TZ)"
inc="$(jq -c --arg s "$since" '[.items[]?] | {open_or_last_30d: [.[] | select(.ended_at == null or (.issued_at // "") >= $s)
  | {title: (.title // "" | .[:60]), issued_at: (.issued_at // "" | .[:10]), open: (.ended_at == null)}][:8],
  issued_last_30d: [.[] | select((.issued_at // "") >= $s)] | length}' "$tmp/inc" 2>/dev/null)"
lines+=("org incidents (newest 50 searched): ${inc:-unavailable}")
if [ -n "$key" ]; then
  t="$(jq -c '.[0] // empty | {key: .provider_key, title: (.title // "" | .[:100]), type: .issue_type, state: .issue_state,
    priority: ([.attributes.fields[]? | select(.id=="priority") | .value[0]][0]),
    points: .properties.story_points, labels: ([.attributes.labels[]?.name | .[:30]]
      | map(select(test("security|incident|hotfix|migration|breaking"; "i"))) + map(select(test("security|incident|hotfix|migration|breaking"; "i") | not)))[:5]}' "$tmp/ticket" 2>/dev/null)"
  lines+=("ticket $key: ${t:-not found or unavailable}")
fi
say "$(printf '%s\n' "${lines[@]}")"
