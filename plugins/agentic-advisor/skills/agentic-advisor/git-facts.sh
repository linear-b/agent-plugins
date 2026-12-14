#!/usr/bin/env bash
# Usage: git-facts.sh <repo dir> <path>... (paths relative to the repo root)
# Prints the "git" block of a grade request: per-file counts from local git, no names or emails.
set -uo pipefail
dir="${1:?usage: git-facts.sh <repo dir> <path>...}"; shift
export GIT_LITERAL_PATHSPECS=1   # paths like app/[id]/page.tsx are names, not globs
root="$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null)" || { echo "not a git repo" >&2; exit 1; }
g() { git -C "$root" "$@"; }
fail() { echo "git history read failed: $1" >&2; exit 1; }   # never print a failed read as zero counts

# A shallow clone hides older commits and blames their lines on the boundary commit: never complete
complete=true
[ "$(g rev-parse --is-shallow-repository 2>/dev/null)" = "false" ] || complete=false

# Mapped through .mailmap, as blame's author-mail is
email="$(g config user.email | tr -d '[:space:]')"; name="$(g config user.name)"
me=""   # name-qualified .mailmap entries need the name too
[ -z "$email" ] || me="$(g check-mailmap "${name:+$name }<$email>" 2>/dev/null | sed -n 's/.*<\(.*\)>$/\1/p' | tr '[:upper:]' '[:lower:]')"
now="$(date +%s)"
files="[]"
for path in "$@"; do
  commits="$(g log --follow --no-merges --since='52 weeks ago' --format=%H -- "$path" | wc -l | tr -d ' ')" || fail "$path"
  deleted="$(g log --follow --no-merges --since='90 days ago' --numstat --format= -- "$path" \
    | awk '$2 ~ /^[0-9]+$/ {d += $2} END {print d + 0}')" || fail "$path"
  fixes="$(g log --follow --no-merges --since='90 days ago' -i -E --grep='(^|[^a-z]|bug|hot)(fix|revert|rollback)' \
    --format=%H -- "$path" | wc -l | tr -d ' ')" || fail "$path"

  top=null; mine=null   # a file not in HEAD (new) has no owners, mine included
  if g cat-file -e "HEAD:$path" 2>/dev/null; then
    # Lines per author email, bots left out
    blame="$(g blame -w -M --line-porcelain HEAD -- "$path" 2>/dev/null)" || fail "$path"
    shares="$(sed -n 's/^author-mail <\(.*\)>$/\1/p' <<<"$blame" | tr '[:upper:]' '[:lower:]' \
      | awk '!/\[bot\]/' | sort | uniq -c)"
    total="$(awk '{t += $1} END {print t + 0}' <<<"$shares")"
    if [ "$total" -gt 0 ]; then
      top="$(awk -v me="$me" -v t="$total" '$2 != me && $1 > m {m = $1} END {printf "%.3f", m / t}' <<<"$shares")"
      [ -n "$me" ] && mine="$(awk -v me="$me" -v t="$total" '$2 == me {m = $1} END {printf "%.3f", m / t}' <<<"$shares")"
    fi
  fi

  last=null
  if [ -n "$me" ]; then
    ts="$(g log --follow --no-merges --since='52 weeks ago' --format='%ct %aE' -- "$path" \
      | awk -v me="$me" 'tolower($2) == me && !t {t = $1} END {if (t) print t}')" || fail "$path"   # reads all: no SIGPIPE
    [ -n "$ts" ] && last=$(( (now - ts) / 604800 ))
  fi

  files="$(jq -c --arg p "$path" --argjson c "$commits" --argjson d "$deleted" --argjson f "$fixes" \
    --argjson top "$top" --argjson mine "$mine" --argjson last "$last" \
    '. + [{path: $p, commits: $c, deleted_90d: $d, fix_commits_90d: $f,
           top_owner_share: $top, my_share: $mine, my_last_commit_weeks: $last}]' <<<"$files")"
done
jq -cn --argjson complete "$complete" --argjson files "$files" '{complete: $complete, files: $files}'
