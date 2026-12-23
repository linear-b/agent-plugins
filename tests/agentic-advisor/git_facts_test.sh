#!/usr/bin/env bash
# git_facts.py: per-file counts and shares from a throwaway repo, and a shallow clone is never complete.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
facts() { python3 -EsB "$ROOT/plugins/agentic-advisor/skills/agentic-advisor/git_facts.py" "$@"; }

pass=0; fail=0
check() {
  local name=$1; shift
  if "$@"; then pass=$((pass+1)); printf 'ok   %s\n' "$name"; else fail=$((fail+1)); printf 'FAIL %s\n' "$name"; fi
}

export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1  # the developer's own identity must not leak in
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
R="$T/repo"; git init -q "$R"
commit() { git -C "$R" add -A && git -C "$R" -c user.name="$1" -c user.email="$2" commit -qm "$3"; }
seq 1 9 > "$R/a.txt"; commit Owner owner@example.com "add a"
echo 10 >> "$R/a.txt"; commit Dev Dev@Example.com "extend a"
sed -i.bak '1,3d' "$R/a.txt" && rm "$R/a.txt.bak"; commit Owner owner@example.com "bugfix: trim a"
git -C "$R" config user.email dev@example.com

out="$(facts "$R" a.txt new.txt)"
f() { jq -r "$1" <<<"$out"; }
check "full clone is complete"            [ "$(f .complete)" = true ]
check "commits counted"                   [ "$(f '.files[0].commits')" = 3 ]
check "deleted lines counted"             [ "$(f '.files[0].deleted_90d')" = 3 ]
check "fix-worded commits counted"        [ "$(f '.files[0].fix_commits_90d')" = 1 ]
check "top owner share, not mine"         [ "$(f '.files[0].top_owner_share')" = 0.857 ]
check "my share matches email any case"   [ "$(f '.files[0].my_share')" = 0.143 ]
check "my last commit in weeks"           [ "$(f '.files[0].my_last_commit_weeks')" = 0 ]
check "new file has no owners"            [ "$(f '.files[1] | [.top_owner_share, .my_share] | tostring')" = '[null,null]' ]
no_identities() { ! grep -qE 'Owner|Dev|example\.com' <<<"$out"; }   # the authors' names and emails; keys are lowercase
check "no names or emails in the output"  no_identities

git clone -q --depth 1 "file://$R" "$T/shallow"
check "shallow clone is never complete"   [ "$(facts "$T/shallow" a.txt | jq -r .complete)" = false ]

git -C "$R" config --unset user.email
check "no identity: familiarity unknown"  [ "$(facts "$R" a.txt | jq -c '.files[0] | [.my_share, .my_last_commit_weeks]')" = '[null,null]' ]

git -C "$R" config user.email dev@example.com
git -C "$R" config user.email noreply@anthropic.com
my_share() { CLAUDE_CODE_USER_EMAIL=$1 facts "$R" a.txt | jq -c '.files[0].my_share'; }
check "cloud session: the signed-in email" [ "$(my_share dev@example.com)" = 0.143 ]
check "cloud session: unknown without one" [ "$(my_share "")" = null ]
git -C "$R" config user.email dev@example.com
git -C "$R" mv a.txt b.txt; commit Owner owner@example.com "move a"
check "history follows a rename"          [ "$(facts "$R" b.txt | jq -c '.files[0] | [.commits, .deleted_90d]')" = '[4,3]' ]

printf 'Dev <dev@example.com> <dev@personal.example>\n' > "$R/.mailmap"
git -C "$R" config user.email dev@personal.example
check "identity goes through .mailmap"    [ "$(facts "$R" b.txt | jq -r '.files[0].my_share')" = 0.143 ]
printf 'Dev <dev@example.com> Laptop Dev <dev@personal.example>\n' > "$R/.mailmap"; git -C "$R" config user.name "Laptop Dev"
check "a name-qualified .mailmap entry"    [ "$(facts "$R" b.txt | jq -r '.files[0].my_share')" = 0.143 ]
git -C "$R" config --unset user.name; rm "$R/.mailmap"

no_usage() { ! facts 2>/dev/null; }
mkdir -p "$R/[id]" "$R/i"; echo x > "$R/[id]/p.ts"; echo y > "$R/i/p.ts"; commit Owner owner@example.com "pages"
echo z >> "$R/i/p.ts"; commit Owner owner@example.com "fix: i"
check "a path with [brackets] is literal" [ "$(facts "$R" '[id]/p.ts' | jq -c '.files[0] | [.commits, .fix_commits_90d]')" = '[1,0]' ]
check "no arguments is a usage error"     no_usage
git init -q "$T/unborn"
no_unborn() { ! facts "$T/unborn" a.txt 2>/dev/null | grep -q .; }
check "a failed history read is an error" no_unborn

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
