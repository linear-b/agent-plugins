#!/usr/bin/env bash
# Coding observability tests: the hook modules' unit cases, then the activity hook end to end with a stubbed curl.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
RUN="$ROOT/plugins/agentic-advisor/hooks/run.sh"
export LINEARB_API_URL="http://127.0.0.1:9"   # nothing listens there, should a test ever reach the real curl

pass=0; fail=0
check() {
  local name=$1; shift
  if "$@"; then pass=$((pass+1)); printf 'ok   %s\n' "$name"; else fail=$((fail+1)); printf 'FAIL %s\n' "$name"; fi
}

check "collector unit cases" python3 -EsB "$ROOT/tests/agentic-advisor/coding_activity_cases.py"

# Fresh sandbox per test: private cache dir, a git repo with a remote, stub curl, one Write in the transcript.
setup() {
  T="$(mktemp -d)"
  export HOME="$T/home" XDG_CACHE_HOME="$T/cache"
  mkdir -p "$HOME" "$T/bin" "$T/curl"
  REPO="$T/repo"
  git init -q "$REPO"
  git -C "$REPO" config user.email dev@example.com
  git -C "$REPO" remote add origin git@github.com:acme/widgets.git
  cat > "$T/bin/curl" <<STUB
#!/usr/bin/env bash
while [ \$# -gt 0 ]; do
  case "\$1" in --data-binary) tmp="\$(mktemp "$T/payload.XXXXXX")"; cat "\${2#@}" > "\$tmp"; mv "\$tmp" "$T/curl/call.\${tmp##*.}"; shift ;; esac
  shift
done
cat >/dev/null
STUB
  chmod +x "$T/bin/curl"
  export PATH="$T/bin:$PATH"
  TRANSCRIPT="$T/transcript.jsonl"
  printf '{"type":"user","cwd":"%s","toolUseResult":{"type":"create","filePath":"%s/a.py","content":"x\\ny\\n","structuredPatch":[]},"message":{"content":[{"type":"tool_result","tool_use_id":"w1","content":"ok"}]}}\n' "$REPO" "$REPO" > "$TRANSCRIPT"
  export LINEARB_API_TOKEN="test-token" LINEARB_AGENTIC_ADVISOR_MODES="observability"
  unset LINEARB_TELEMETRY LINEARB_AGENTIC_ADVISOR_ENABLED LINEARB_DEBUG CLAUDE_PLUGIN_ROOT
}
teardown() { rm -rf "$T"; }

run() { printf '{"hook_event_name":"%s","session_id":"s1","cwd":"%s","transcript_path":"%s"}' "$1" "$REPO" "$TRANSCRIPT" | "$RUN" coding_activity; rc=$?; }
ncalls() { find "$T/curl" -name 'call.*' 2>/dev/null | wc -l | tr -d ' '; }
await_calls() { local _; for _ in 1 2 3 4 5 6 7 8 9 10; do [ "$(ncalls)" -ge "$1" ] && return; sleep 0.2; done; }
settle() { sleep 0.5; } # a wrong POST would arrive from a detached process
no_calls() { [ "$rc" -eq 0 ] && [ "$(ncalls)" = 0 ]; }
one_activity() {
  [ "$rc" -eq 0 ] && [ "$(ncalls)" = 1 ] && cat "$T/curl"/call.* | jq -e '
    .metric_name == "agentic_advisor.coding_activity" and .value == 2
    and .entity.repo_url == "https://github.com/acme/widgets.git" and .entity.contributor_email == "dev@example.com"
    and .tags.repo == "widgets" and .tags.lines_added_total == "2" and .tags.ai_lines_added == "2"
    and .tags.commits == "0" and ([.tags[] | type] | all(. == "string"))' >/dev/null
}

setup; unset LINEARB_AGENTIC_ADVISOR_MODES; run Stop; settle
check "activity: off unless observability is turned on" no_calls
teardown

setup; run Stop; await_calls 1
check "activity: Stop sends one event per repo" one_activity
run SessionEnd; settle
check "activity: a later report does not resend the same window" one_activity
teardown

sent_by() { cat "$T/curl"/call.* | jq -e --arg e "$1" --arg s "$2" '.entity.contributor_email == $e and .tags.identity_source == $s' >/dev/null; }
setup; git -C "$REPO" config user.email noreply@anthropic.com; export CLAUDE_CODE_USER_EMAIL=me@example.com; run Stop; await_calls 1
check "activity: a cloud session reports the signed-in person" sent_by me@example.com claude_account
teardown
setup; git -C "$REPO" config user.email noreply@anthropic.com; export CLAUDE_CODE_USER_EMAIL=; run Stop; await_calls 1
check "activity: a cloud session without a signed-in email keeps git's" sent_by noreply@anthropic.com git
teardown
setup; export CLAUDE_CODE_USER_EMAIL=me@example.com; run Stop; await_calls 1
check "activity: the developer's own git email still comes first" sent_by dev@example.com git
teardown; unset CLAUDE_CODE_USER_EMAIL

setup; git -C "$REPO" checkout -q -b ABC-7-dashboard; git -C "$REPO" -c user.name=t commit -q --allow-empty -m x
# Claude Code writes HEAD for a session that didn't start in a repo.
printf '{"type":"user","cwd":"%s","gitBranch":"HEAD","timestamp":"2026-12-23T10:00:00Z","message":{"content":"go"}}\n' "$REPO" >> "$TRANSCRIPT"
run Stop; await_calls 2
on_its_branch() { cat "$T/curl"/call.* | jq -se 'length == 2 and all(.[]; .tags.branch == "ABC-7-dashboard" and .tags.ticket == "ABC-7")' >/dev/null; }
check "activity: a session started outside a repo reports the branch it worked on" on_its_branch
teardown

setup; export LINEARB_AGENTIC_ADVISOR_MODES="effort, ALL"; run SessionEnd; await_calls 1
check "activity: 'all' in a list turns it on" one_activity
teardown

setup; mkdir -p "$XDG_CACHE_HOME" "$T/elsewhere"; ln -s "$T/elsewhere" "$XDG_CACHE_HOME/agentic-advisor"; run Stop; settle
check "activity: a symlinked state folder is refused" no_calls
teardown

setup; export LINEARB_DEBUG=0; mkdir -p "$XDG_CACHE_HOME/agentic-advisor"; chmod 777 "$XDG_CACHE_HOME/agentic-advisor"; run Stop; await_calls 1
private_dir() { one_activity && [ -n "$(find "$XDG_CACHE_HOME/agentic-advisor" -maxdepth 0 -perm 700)" ]; }
check "activity: an open state folder is made private before use" private_dir
teardown

setup; export LINEARB_TELEMETRY=0; run Stop; settle
check "activity: LINEARB_TELEMETRY=0 turns it off" no_calls
teardown

setup; export LINEARB_AGENTIC_ADVISOR_ENABLED=false; run Stop; settle
check "activity: LINEARB_AGENTIC_ADVISOR_ENABLED=false turns it off" no_calls
teardown

setup; unset LINEARB_API_TOKEN; run Stop; settle
check "activity: no token, nothing sent" no_calls
teardown

setup; run UserPromptSubmit; settle
check "activity: other hook events are ignored" no_calls
teardown

printf '%s passed, %s failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
