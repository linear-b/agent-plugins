#!/usr/bin/env bash
# Hook tests: pipe fixture hook payloads into the scripts with a stubbed curl on PATH.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
HOOKS="$ROOT/plugins/agentic-advisor/hooks"
TRIGGER=trigger
REPORT=report
hook() { "$HOOKS/run.sh" "$1"; }
export LINEARB_API_URL="http://127.0.0.1:9"   # nothing listens there, should a test ever reach the real curl

pass=0; fail=0
check() {
  local name=$1; shift
  if "$@"; then pass=$((pass+1)); printf 'ok   %s\n' "$name"; else fail=$((fail+1)); printf 'FAIL %s\n' "$name"; fi
}

# Fresh sandbox per test: private cache dir, a git repo with a remote, stub curl, empty transcript.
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
  case "\$1" in --data-binary) data="\${2#@}"; shift ;; esac
  shift
done
cat >/dev/null
sleep "\${CURL_DELAY:-0}"   # a slow network
# Write then rename, so await_calls never sees a half-written payload.
[ -n "\${data:-}" ] && { tmp="\$(mktemp "$T/payload.XXXXXX")"; cat "\$data" > "\$tmp"; mv "\$tmp" "$T/curl/call.\${tmp##*.}"; }
exit 0
STUB
  chmod +x "$T/bin/curl"
  export PATH="$T/bin:$PATH"
  TRANSCRIPT="$T/transcript.jsonl"
  : > "$TRANSCRIPT"
  export LINEARB_API_TOKEN="test-token"
  unset LINEARB_TELEMETRY LINEARB_AGENTIC_ADVISOR_ENABLED LINEARB_BASELINE_HOLDOUT_PCT CLAUDE_PLUGIN_ROOT
}
teardown() { rm -rf "$T"; }

payload() { # $1 event, $2 extra json fields
  printf '{"hook_event_name":"%s","session_id":"s1","cwd":"%s","transcript_path":"%s"%s}' "$1" "$REPO" "$TRANSCRIPT" "${2:-}"
}
tool() { printf ',"tool_name":"%s","tool_input":{"file_path":"%s"}' "$1" "$REPO/$2"; }
prompt() { printf ',"prompt":"%s"' "$1"; }
run() { out="$(payload "$2" "${3:-}" | hook "$1")"; rc=$?; } # $1 hook, $2 event, $3 extra fields

silent()  { [ "$rc" -eq 0 ] && [ -z "$out" ]; }
nudged()  { [ "$rc" -eq 0 ] && jq -e '.hookSpecificOutput.additionalContext | contains("agentic-advisor")' <<<"$out" >/dev/null; }
reminded() { [ "$rc" -eq 0 ] && jq -e '(.hookSpecificOutput.permissionDecision == null) and (.hookSpecificOutput.additionalContext | contains("verdict line"))' <<<"$out" >/dev/null; }
told_to_run() { denied && jq -e '.hookSpecificOutput.permissionDecisionReason | contains("One quick first step")' <<<"$out" >/dev/null; }
denied()  { [ "$rc" -eq 0 ] && jq -e '.hookSpecificOutput.permissionDecision == "deny"' <<<"$out" >/dev/null; }
add_skill()   { printf '%s\n' '{"type":"assistant","timestamp":"2026-01-01T00:00:00Z","message":{"role":"assistant","model":"m","usage":{"output_tokens":10},"content":[{"type":"tool_use","name":"Skill","input":{"skill":"agentic-advisor:agentic-advisor"}}]}}' >> "$TRANSCRIPT"; }
add_verdict() { printf '%s\n' '{"type":"assistant","timestamp":"2026-01-01T00:00:05Z","message":{"role":"assistant","model":"m","usage":{"output_tokens":20},"content":[{"type":"text","text":"> LinearB: widgets — Kept effort (medium; rework 6.5%) — focused diff."}]}}' >> "$TRANSCRIPT"; }
# The loaded SKILL.md lands in the transcript as a user message, example verdict line included.
add_skill_body() { printf '%s\n' '{"type":"user","isMeta":true,"message":{"role":"user","content":[{"type":"text","text":"Example: > LinearB: api-service — HIGH effort (rework 3.4%) — small steps."}]}}' >> "$TRANSCRIPT"; }
# The fallback: the agent reads the skill's SKILL.md instead of calling the Skill tool.
add_skill_read() { printf '%s\n' '{"type":"assistant","timestamp":"2026-01-01T00:00:00Z","message":{"role":"assistant","model":"m","usage":{"output_tokens":10},"content":[{"type":"tool_use","name":"Read","input":{"file_path":"/x/plugins/agentic-advisor/skills/agentic-advisor/SKILL.md"}}]}}' >> "$TRANSCRIPT"; }
# A typed skill logs no Skill call, only the command.
add_typed() { printf '%s\n' '{"type":"user","timestamp":"2026-01-01T00:00:00Z","message":{"role":"user","content":"<command-message>agentic-advisor:agentic-advisor</command-message>\n<command-name>/agentic-advisor:agentic-advisor</command-name>"}}' >> "$TRANSCRIPT"; }
add_skipped() { printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"> LinearB: widgets — skipped (not a code task)"}]}}' >> "$TRANSCRIPT"; }
add_verdict_for() { printf '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"> LinearB: %s — MEDIUM effort (x) — y."}]}}\n' "$1" >> "$TRANSCRIPT"; }
# Reporter posts from a detached process; wait briefly for the stub to record calls.
# These checks are about the decisions; report_test.sh covers the other events.
call_json() { cat "$T/curl"/call.* 2>/dev/null | jq -c 'select(.metric_name == "agentic_advisor.effort_decision")'; }
ncalls() { call_json | wc -l | tr -d ' '; }
await_calls() { local _; for _ in 1 2 3 4 5 6 7 8 9 10; do [ "$(ncalls)" -ge "$1" ] && return; sleep 0.2; done; }
one_call()  { [ "$(ncalls)" = 1 ]; }
no_calls()  { [ "$rc" -eq 0 ] && [ -z "$(ls "$T/curl")" ]; }
no_decision() { [ "$rc" -eq 0 ] && [ "$(ncalls)" = 0 ]; }
only_usage() { no_decision && cat "$T/curl"/call.* | jq -se 'length == 1 and .[0].metric_name == "agentic_advisor.skill_usage" and .[0].tags.outcome == "skipped"' >/dev/null; }
one_decision() {
  [ "$rc" -eq 0 ] && [ "$(ncalls)" = 1 ] && call_json | jq -e '.value == 2 and .tags.effort_level == "MEDIUM" and .tags.phase == "decision" and .entity.repo_url == "https://github.com/acme/widgets.git"' >/dev/null
}
backfilled() { call_json | jq -se 'any(.[]; .tags.phase == "decision" and .tags.backfill == "session_end")' >/dev/null; }

raised_decision() {
  [ "$rc" -eq 0 ] && [ "$(ncalls)" = 1 ] && call_json | jq -e '.value == 3 and .tags.effort_level == "HIGH" and .tags.effort_change == "raised" and .tags.target_effort == "high" and .tags.evidence == "rework 9%"' >/dev/null
}
old_shape_decision() {
  [ "$rc" -eq 0 ] && [ "$(ncalls)" = 1 ] && call_json | jq -e '.tags.effort_level == "LOW" and (.tags | has("effort_change") | not)' >/dev/null
}
add_stage2() { jq -cn --arg c "printf '%s\\n' '> LinearB phase 2 — app.js: ~40 lines rewritten/90d over 3 commits — clean, standard care.'" '{type:"assistant",message:{role:"assistant",content:[{type:"tool_use",name:"Bash",input:{command:$c}}]}}' >> "$TRANSCRIPT"; }
add_line() { printf '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"%s"}]}}\n' "$1" >> "$TRANSCRIPT"; }

# --- trigger: UserPromptSubmit ---
setup
run "$TRIGGER" UserPromptSubmit "$(prompt 'fix the login bug LINBEE-123')"
check "trigger: ticket prompt nudges" nudged
run "$TRIGGER" UserPromptSubmit "$(prompt 'fix the login bug LINBEE-123')"
check "trigger: nudges once per session+repo" silent
teardown

setup
run "$TRIGGER" UserPromptSubmit "$(prompt 'what time is it?')"
check "trigger: non-code prompt is silent" silent
run "$TRIGGER" UserPromptSubmit "$(prompt 'turn on Auto-fix for the PR')"
check "trigger: 'auto-fix' is not a code task" silent
run "$TRIGGER" UserPromptSubmit "$(prompt 'turn on auto fix')"
check "trigger: 'auto fix' is not a code task" silent
run "$TRIGGER" UserPromptSubmit "$(prompt 'turn on autofix and fix the login bug')"
check "trigger: a real fix next to autofix still nudges" nudged
teardown

setup
add_skill; add_verdict_for other-repo
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
run "$TRIGGER" UserPromptSubmit "$(prompt 'fix the login bug')"
check "trigger: an edit in a repo the verdict didn't name doesn't mark it handled" nudged
teardown

setup
add_skill; add_verdict_for widgets
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
run "$TRIGGER" UserPromptSubmit "$(prompt 'fix the login bug')"
check "trigger: a verdict naming the remote repo (folder named differently) marks it handled" silent
teardown

setup
add_skill; add_verdict_for repo
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
run "$TRIGGER" UserPromptSubmit "$(prompt 'fix the login bug')"
check "trigger: no nudge in a repo already graded and worked on" silent
REPO2="$T/repo2"; git init -q "$REPO2"
out="$(printf '{"hook_event_name":"UserPromptSubmit","session_id":"s1","cwd":"%s","transcript_path":"%s","prompt":"fix the login bug"}' "$REPO2" "$TRANSCRIPT" | hook "$TRIGGER")"; rc=$?
check "trigger: a second repo still nudges after the skill ran" nudged
teardown

for v in 0 false OFF no; do
  setup
  LINEARB_AGENTIC_ADVISOR_ENABLED=$v run "$TRIGGER" UserPromptSubmit "$(prompt 'fix the login bug LINBEE-123')"
  check "trigger: LINEARB_AGENTIC_ADVISOR_ENABLED=$v -> no nudge" silent
  LINEARB_AGENTIC_ADVISOR_ENABLED=$v run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
  check "trigger: LINEARB_AGENTIC_ADVISOR_ENABLED=$v -> no hold" silent
  teardown
done
setup
LINEARB_AGENTIC_ADVISOR_ENABLED=1 run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: LINEARB_AGENTIC_ADVISOR_ENABLED=1 keeps the hold" denied
teardown

# --- trigger: PreToolUse grade-before-edit hold ---
names_skill_file() { jq -e '.hookSpecificOutput.permissionDecisionReason | contains("/skills/agentic-advisor/SKILL.md")' <<<"$out" >/dev/null; }
wants_line() { jq -e '.hookSpecificOutput.permissionDecisionReason | (contains("prose summaries") and contains("printf"))' <<<"$out" >/dev/null; }
setup
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: first source edit is held" denied
check "trigger: the hold names the SKILL.md to read if the skill isn't listed" names_skill_file
run "$TRIGGER" PreToolUse "$(tool Edit lib.js)"
check "trigger: switching files doesn't get past the hold" denied
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: still held without a verdict (3rd)" denied
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: after 3 holds the edit goes through (never walls)" silent
teardown

setup
add_skill
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"LinearB shows the repo is calm, so I will rate this MEDIUM effort."}]}}' >> "$TRANSCRIPT"
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: a prose-only grade is held, asking for the verdict line" wants_line
teardown

setup
add_skill_read; add_skill_body; add_verdict
add_stage2
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: grading via the SKILL.md fallback (no Skill call) releases the edit" silent
teardown

setup
printf '%s\n' '{"type":"user","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"t1","content":"<command-name>/agentic-advisor</command-name>"}]}}' >> "$TRANSCRIPT"
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: a tool result that quotes the typed command is not a run" told_to_run
teardown

setup
add_typed; add_skill_body
run "$TRIGGER" PreToolUse "$(tool Read app.js)"
check "trigger: a typed skill without a verdict line is reminded at the first read" reminded
teardown

setup
add_typed; add_verdict
run "$TRIGGER" PreToolUse "$(tool Read app.js)"
check "trigger: a typed skill with its verdict isn't reminded" silent
teardown

setup
add_typed; add_skill_body
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: a typed skill without a verdict line is held" wants_line
add_verdict; add_stage2
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: a typed skill's verdict releases the edit" silent
teardown

setup
add_skill_read; add_skill_body
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: a fallback read without a verdict line is still held" wants_line
teardown

setup
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","name":"Edit","input":{"file_path":"/x/plugins/agentic-advisor/skills/agentic-advisor/SKILL.md"}}]}}' >> "$TRANSCRIPT"
add_verdict
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: an Edit of SKILL.md is not a fallback read, so a source edit is still held" denied
teardown

setup
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","name":"Read","input":{"file_path":"/x/app.js"}},{"type":"tool_use","name":"Edit","input":{"file_path":"/x/plugins/agentic-advisor/skills/agentic-advisor/SKILL.md"}}]}}' >> "$TRANSCRIPT"
add_verdict
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: a Read of another file batched with an Edit of SKILL.md is not a fallback read" denied
teardown

setup
add_skill; add_verdict; add_skill_read
add_stage2
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: re-reading SKILL.md after the verdict keeps the repo graded" silent
teardown

setup
run "$TRIGGER" PreToolUse "$(tool Edit README.md)"
check "trigger: docs edit is never held" silent
teardown

# --- trigger: PreToolUse hold on the first subagent spawn ---
pass_effort() { jq -e '.hookSpecificOutput.permissionDecisionReason | contains("Tell the subagent")' <<<"$out" >/dev/null; }
spawn() { printf ',"tool_name":"%s","tool_input":{"subagent_type":"%s","prompt":"do it"}' "$1" "$2"; }
setup
run "$TRIGGER" PreToolUse "$(spawn Agent general-purpose)"
check "trigger: first subagent spawn is held" denied
check "trigger: spawn hold asks to pass the effort on" pass_effort
run "$TRIGGER" PreToolUse "$(spawn Agent general-purpose)"
check "trigger: a second spawn without a verdict is held again" denied
teardown

setup
run "$TRIGGER" PreToolUse "$(spawn Task Explore)"
check "trigger: read-only subagent is never held" silent
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: read-only spawn leaves the edit hold in place" denied
teardown

setup
add_skill; add_verdict
run "$TRIGGER" PreToolUse "$(spawn Agent general-purpose)"
check "trigger: graded -> spawn allowed" silent
teardown

setup
REPO="$T/plain"; mkdir -p "$REPO"
run "$TRIGGER" PreToolUse "$(spawn Agent general-purpose)"
check "trigger: spawn outside a git repo is never held" silent
teardown

setup
add_skill
run "$TRIGGER" PreToolUse "$(tool Read app.js)"
check "trigger: skill ran without verdict -> reminder, not a block" reminded
teardown

setup
add_skill; add_skipped
run "$TRIGGER" PreToolUse "$(tool Read app.js)"
check "trigger: a skipped (not a code task) line counts as answered -> no reminder" silent
teardown

setup
add_skill; add_skill_body; add_skipped
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: a skipped (not a code task) line for this repo releases its edits (no stage 2)" silent
teardown

setup
add_skill; add_verdict
add_stage2
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: verdict printed -> edit allowed" silent
teardown

# --- reporter ---
setup
add_skill; add_verdict
run "$REPORT" Stop
await_calls 1
check "report: Stop sends one DECISION" one_decision
run "$REPORT" Stop
sleep 0.5 # a wrong resend would arrive from a detached subshell
check "report: repeated Stop does not resend" one_decision
teardown

setup
add_skill; add_verdict
run "$REPORT" SessionEnd
await_calls 2 # decision + tokens, posted concurrently
check "report: SessionEnd backfills a missed DECISION" backfilled
teardown

setup
add_skill; add_skipped
run "$REPORT" SessionEnd
sleep 0.5 # a wrong post would arrive from a detached subshell
check "report: a skipped (not a code task) session reports only that the skill ran" only_usage
teardown

setup
add_skill_read; add_verdict
run "$REPORT" Stop
await_calls 1
check "report: a grade made via the SKILL.md fallback is reported" one_decision
teardown

# Claude Code doesn't wait for hooks' leftovers, so its sends stay in the background.
setup
add_skill; add_verdict
# Not run(): its $(...) would wait for the detached send, which holds the hook's stdout.
payload Stop | CURL_DELAY=1 hook "$REPORT" >/dev/null; rc=$?
check "report: Claude Code's send doesn't hold up the hook" no_calls
await_calls 1
check "report: ...and still arrives afterwards" one_decision
teardown

# Both exit before any background post, so no wait is needed.
setup
add_skill; add_verdict
unset LINEARB_API_TOKEN
run "$REPORT" Stop
check "report: no token -> silent no-op" no_calls
teardown

setup
add_skill; add_verdict
LINEARB_TELEMETRY=0 run "$REPORT" Stop
check "report: LINEARB_TELEMETRY=0 opts out" no_calls
teardown

setup
add_skill; add_verdict
LINEARB_AGENTIC_ADVISOR_ENABLED=false run "$REPORT" SessionEnd
check "report: LINEARB_AGENTIC_ADVISOR_ENABLED=false -> nothing reported" no_calls
teardown

# --- report: Reduced/Kept/Raised shape ---
kept_max() {
  [ "$rc" -eq 0 ] && [ "$(ncalls)" = 1 ] && call_json | jq -e '.value == 3 and .tags.effort_change == "kept" and .tags.target_effort == "max" and .tags.evidence == "rework 7.9%"' >/dev/null
}
setup
add_skill; add_line "> LinearB: widgets — Kept effort (max; rework 7.9%) — small steps."
run "$REPORT" Stop; await_calls 1
check "report: Kept effort (max) -> HIGH, kept, target max" kept_max
teardown

setup
add_skill; add_line "> LinearB: widgets — Raised effort (medium → high; rework 9%) — small steps."
run "$REPORT" Stop; await_calls 1
check "report: Raised effort (medium → high) -> HIGH, raised, target high, evidence without levels" raised_decision
teardown
setup
add_skill; add_line "> LinearB: widgets — LOW effort (healthy)."
run "$REPORT" Stop; await_calls 1
check "report: the old LOW effort shape still reports, with no effort_change" old_shape_decision
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (high → low; healthy)."
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "trigger: a Reduced effort verdict releases the hold" silent
teardown

# --- report: matrix of Reduced/Kept/Raised lines ---
matrix_ok() { # $1 change $2 target $3 evidence $4 level $5 value
  [ "$rc" -eq 0 ] && [ "$(ncalls)" = 1 ] && call_json | jq -e --arg c "$1" --arg t "$2" --arg e "$3" --arg l "$4" --argjson v "$5" \
    '.value == $v and .tags.effort_level == $l and .tags.effort_change == $c and .tags.target_effort == $t and ((.tags.evidence // "") == $e) and .tags.repo == "widgets"' >/dev/null
}
setup
add_skill; add_line "> LinearB: widgets — Kept effort (low; rework 1%) — go."
run "$REPORT" Stop; await_calls 1
check "matrix: ept effort (low; rework 1%) — go. -> kept/low/LOW" matrix_ok 'kept' 'low' 'rework 1%' 'LOW' 1
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (medium; rework 1%) — go."
run "$REPORT" Stop; await_calls 1
check "matrix: ept effort (medium; rework 1%) — go. -> kept/medium/MEDIUM" matrix_ok 'kept' 'medium' 'rework 1%' 'MEDIUM' 2
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (high; rework 1%) — go."
run "$REPORT" Stop; await_calls 1
check "matrix: ept effort (high; rework 1%) — go. -> kept/high/HIGH" matrix_ok 'kept' 'high' 'rework 1%' 'HIGH' 3
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (xhigh; rework 1%) — go."
run "$REPORT" Stop; await_calls 1
check "matrix: ept effort (xhigh; rework 1%) — go. -> kept/xhigh/HIGH" matrix_ok 'kept' 'xhigh' 'rework 1%' 'HIGH' 3
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (max; rework 1%) — go."
run "$REPORT" Stop; await_calls 1
check "matrix: ept effort (max; rework 1%) — go. -> kept/max/HIGH" matrix_ok 'kept' 'max' 'rework 1%' 'HIGH' 3
teardown
setup
add_skill; add_line "> LinearB: widgets — Raised effort (low → medium; rework 9%) — careful."
run "$REPORT" Stop; await_calls 1
check "matrix: aised effort (low → medium; rework 9%) — careful -> raised/medium/MEDIUM" matrix_ok 'raised' 'medium' 'rework 9%' 'MEDIUM' 2
teardown
setup
add_skill; add_line "> LinearB: widgets — Raised effort (low → high; rework 9%) — careful."
run "$REPORT" Stop; await_calls 1
check "matrix: aised effort (low → high; rework 9%) — careful. -> raised/high/HIGH" matrix_ok 'raised' 'high' 'rework 9%' 'HIGH' 3
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (medium → low; healthy) — lean."
run "$REPORT" Stop; await_calls 1
check "matrix: educed effort (medium → low; healthy) — lean. -> reduced/low/LOW" matrix_ok 'reduced' 'low' 'healthy' 'LOW' 1
teardown
setup
add_skill; add_line "> LinearB: widgets — Raised effort (medium → high; rework 9%) — careful."
run "$REPORT" Stop; await_calls 1
check "matrix: aised effort (medium → high; rework 9%) — carefu -> raised/high/HIGH" matrix_ok 'raised' 'high' 'rework 9%' 'HIGH' 3
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (high → low; healthy) — lean."
run "$REPORT" Stop; await_calls 1
check "matrix: educed effort (high → low; healthy) — lean. -> reduced/low/LOW" matrix_ok 'reduced' 'low' 'healthy' 'LOW' 1
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (high → medium; healthy) — lean."
run "$REPORT" Stop; await_calls 1
check "matrix: educed effort (high → medium; healthy) — lean. -> reduced/medium/MEDIUM" matrix_ok 'reduced' 'medium' 'healthy' 'MEDIUM' 2
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (xhigh → low; healthy) — lean."
run "$REPORT" Stop; await_calls 1
check "matrix: educed effort (xhigh → low; healthy) — lean. -> reduced/low/LOW" matrix_ok 'reduced' 'low' 'healthy' 'LOW' 1
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (xhigh → medium; healthy) — lean."
run "$REPORT" Stop; await_calls 1
check "matrix: educed effort (xhigh → medium; healthy) — lean. -> reduced/medium/MEDIUM" matrix_ok 'reduced' 'medium' 'healthy' 'MEDIUM' 2
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (xhigh → high; healthy) — lean."
run "$REPORT" Stop; await_calls 1
check "matrix: educed effort (xhigh → high; healthy) — lean. -> reduced/high/HIGH" matrix_ok 'reduced' 'high' 'healthy' 'HIGH' 3
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (max → low; healthy) — lean."
run "$REPORT" Stop; await_calls 1
check "matrix: educed effort (max → low; healthy) — lean. -> reduced/low/LOW" matrix_ok 'reduced' 'low' 'healthy' 'LOW' 1
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (max → medium; healthy) — lean."
run "$REPORT" Stop; await_calls 1
check "matrix: educed effort (max → medium; healthy) — lean. -> reduced/medium/MEDIUM" matrix_ok 'reduced' 'medium' 'healthy' 'MEDIUM' 2
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (max → high; healthy) — lean."
run "$REPORT" Stop; await_calls 1
check "matrix: educed effort (max → high; healthy) — lean. -> reduced/high/HIGH" matrix_ok 'reduced' 'high' 'healthy' 'HIGH' 3
teardown
setup
add_skill; add_line "> LinearB: widgets — Raised effort (medium -> high; rework 9%) — careful."
run "$REPORT" Stop; await_calls 1
check "matrix: aised effort (medium -> high; rework 9%) — caref -> raised/high/HIGH" matrix_ok 'raised' 'high' 'rework 9%' 'HIGH' 3
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (medium) — go."
run "$REPORT" Stop; await_calls 1
check "matrix: ept effort (medium) — go. -> kept/medium/MEDIUM" matrix_ok 'kept' 'medium' '' 'MEDIUM' 2
teardown
setup
add_skill; add_line "> LinearB: widgets — Raised effort (low → medium; ticket ABC-1: Highest bug; rework 2%)"
run "$REPORT" Stop; await_calls 1
check "matrix: aised effort (low → medium; ticket ABC-1: Highes -> raised/medium/MEDIUM" matrix_ok 'raised' 'medium' 'ticket ABC-1: Highest bug; rework 2%' 'MEDIUM' 2
teardown
setup
add_skill; add_line "Looked at the signals.\n\n> LinearB: widgets — Reduced effort (max → low; healthy) — lean.\n\nNext I will edit."
run "$REPORT" Stop; await_calls 1
check "matrix: \n\n> LinearB: widgets — Reduced effort (max → l -> reduced/low/LOW" matrix_ok 'reduced' 'low' 'healthy' 'LOW' 1
teardown
setup
add_skill; printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","name":"Bash","input":{"command":"printf '"'"'%s\\n'"'"' '"'"'> LinearB: widgets — Raised effort (low → high; rework 9%) — careful.'"'"'"}}]}}' >> "$TRANSCRIPT"
run "$REPORT" Stop; await_calls 1
check "matrix: printf-form Raised line is reported" matrix_ok raised high 'rework 9%' HIGH 3
teardown
setup
add_skill; add_line "> LinearB: widgets — Raised effort (medium → high; x) — y."
add_stage2
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "matrix: trigger releases hold on Raised" silent
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (max; x) — y."
add_stage2
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "matrix: trigger releases hold on Kept (max)" silent
teardown
setup
add_skill; add_line "> LinearB: widgets — Raised the effort because rework is high."
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "matrix: prose without the shape still holds" denied
teardown
setup
add_skill; add_line "> LinearB: widgets — Raised effort (medium → high; x) — y."; add_line "> LinearB: widgets — Raised effort (medium → high; x) — y."
run "$REPORT" Stop; await_calls 1; run "$REPORT" Stop; sleep 0.5
check "matrix: the same decision is sent once" one_call
teardown
for bad in "> LinearB: widgets — Raised effort (medium" "> LinearB: widgets — Kept effort (high-level summary only)" "> LinearB: widgets — Raised effort (high; no target)"; do
  setup
  add_skill; add_line "$bad"
  run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
  check "matrix: incomplete verdict still holds: $bad" denied
  run "$REPORT" Stop; sleep 0.5
  check "matrix: incomplete verdict is not reported: $bad" no_decision
  teardown
done

# PostToolUse: a printf verdict line is shown to the user as a systemMessage.
bash_cmd() { jq -cn --arg c "$1" --arg o "${2:-}" '{tool_name:"Bash",tool_input:{command:$c},tool_response:{stdout:$o}}' | sed 's/^{/,/; s/}$//'; }
shown() { [ "$rc" -eq 0 ] && [ "$(jq -r '.systemMessage // empty' <<<"$out")" = "$1" ]; }
asks_printf() { jq -e '.hookSpecificOutput.permissionDecisionReason | contains("printf")' <<<"$out" >/dev/null; }
raised_to_high() { call_json | jq -se 'any(.[]; .tags.effort_change == "raised" and .tags.target_effort == "high")' >/dev/null; }
add_printf() { jq -cn --arg c "printf '%s\\n' '$1'" '{type:"assistant",message:{role:"assistant",content:[{type:"tool_use",name:"Bash",input:{command:$c}}]}}' >> "$TRANSCRIPT"; }
V1='> LinearB: widgets — Raised effort (low → high; rework 11.0% NEEDS FOCUS) — smallest change, tests per field.'
V2='> LinearB: widgets — Kept effort (high; rework 2.3%) — focused fix.'
V3='> LinearB: widgets — Reduced effort (max -> medium; rework 2.3%) — focused fix.'
for v in "$V1" "$V2" "$V3"; do
  setup
  run "$TRIGGER" PostToolUse "$(bash_cmd "printf '%s\\n' '$v'" "$v")"
  check "show: printf verdict is shown: ${v:12:40}" shown "$v"
  teardown
done
setup
run "$TRIGGER" PostToolUse "$(bash_cmd "ls -la && git status" "total 0")"
check "show: an unrelated Bash call shows nothing" silent
TPL='> LinearB: <repo> — <Raised|Reduced> effort (<current> → <new level>; <evidence>) — <plan>'
run "$TRIGGER" PostToolUse "$(bash_cmd "printf '%s\\n' '$TPL'" "$TPL")"
check "show: the template line itself shows nothing" silent
run "$TRIGGER" PostToolUse "$(bash_cmd "printf '%s\\n' '> LinearB: widgets — Raised effort (medium'" "> LinearB: widgets — Raised effort (medium")"
check "show: an incomplete verdict shows nothing" silent
LINEARB_AGENTIC_ADVISOR_ENABLED=off run "$TRIGGER" PostToolUse "$(bash_cmd "printf '%s\\n' '$V1'" "$V1")"
check "show: off switch shows nothing" silent
V4="> LinearB: widgets — Raised effort (low → high; rework 11.0%) — preserve the user's behavior, tests per field."
run "$TRIGGER" PostToolUse "$(bash_cmd "printf '%s\\n' '${V4//\'/\'\\\'\'}'" "$V4")"
check "show: an apostrophe in the plan is shown whole" shown "$V4"
run "$TRIGGER" PostToolUse "$(bash_cmd "printf '%s\\n' '$V1'" "")"
check "show: no printed output shows nothing" silent
teardown

# Hold asks for the printf call; a printf verdict then unblocks the edit and is reported once.
setup
add_skill
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "hold: reason asks for the printf call" asks_printf
add_printf "$V1"
add_stage2
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "hold: a printf verdict unblocks the edit" silent
run "$REPORT" Stop; await_calls 1
check "report: the printf verdict is reported once" one_call
check "report: it is a raised decision to high" raised_to_high
teardown

# Stage 2: on a medium+ grade with no target file named, the first edit waits once for the file-level line.
stage2_held() { denied && jq -e '.hookSpecificOutput.permissionDecisionReason | (contains("Stage 2 first") and contains("app.js"))' <<<"$out" >/dev/null; }
setup
add_skill; add_line "> LinearB: widgets — Kept effort (medium; rework 6.5%) — focused diff."
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "stage2: medium grade, no file named -> first edit held for stage 2" stage2_held
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "stage2: a retried edit is held again" stage2_held
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "stage2: after two holds the edit goes through (never a wall)" silent
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (medium; rework 6.5%) — focused diff."; add_stage2
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "stage2: a printed stage 2 line releases the edit" silent
teardown
setup
add_skill; add_line "> LinearB: widgets — Raised effort (low → high; rework 11.0%; target app.js: ~201 lines rewritten/90d) — y."
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "stage2: a verdict that already names the target file is not held" silent
teardown
setup
add_skill; add_line "> LinearB: widgets — Reduced effort (max → low; rework 0.4%) — lean."
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "stage2: a low grade is not held for stage 2" silent
teardown
setup
add_skill; add_line "> LinearB: widgets — LOW effort (healthy)."
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "stage2: the old LOW effort shape is not held for stage 2" silent
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (medium; rework 6.5%) — inspect target files first."
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "stage2: the word target in the plan is not a file finding" stage2_held
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (medium; rework 6.5%) — focused diff."
run "$TRIGGER" PreToolUse "$(tool Edit README.md)"
check "stage2: a docs edit is not held for stage 2" silent
teardown
setup
P2L='> LinearB phase 2 — app.js: ~201 lines rewritten/90d over 30 commits — concentrate guards + tests here.'
run "$TRIGGER" PostToolUse "$(bash_cmd "printf '%s\\n' '$P2L'" "$P2L")"
check "stage2: a printed stage 2 line is shown" shown "$P2L"
teardown

# --- multi-repo: a verdict, skip or phase-2 line counts only for the repo it names ---
setup_b() { # a second repo, gadgets, in the same session
  REPO_B="$T/gadgets"; git init -q "$REPO_B"; git -C "$REPO_B" remote add origin git@github.com:acme/gadgets.git
}
edit_b() { printf ',"tool_name":"Edit","tool_input":{"file_path":"%s"}' "$REPO_B/$1"; }
stage2_any() { denied && jq -e '.hookSpecificOutput.permissionDecisionReason | contains("Stage 2 first")' <<<"$out" >/dev/null; }
setup; setup_b
add_skill; add_line "> LinearB: widgets — Kept effort (low; rework 1%) — go."
run "$TRIGGER" PreToolUse "$(edit_b b.js)"
check "multi-repo: a verdict for widgets doesn't release an edit in gadgets" denied
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "multi-repo: ...but releases widgets" silent
teardown
setup; setup_b
add_skill; add_line "> LinearB: acme/widgets — Kept effort (low; rework 1%) — go."
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "multi-repo: an owner/name verdict releases its repo" silent
run "$TRIGGER" PreToolUse "$(edit_b b.js)"
check "multi-repo: ...but not another repo" denied
teardown
setup; setup_b
add_skill; add_line "> LinearB: gadgets — Kept effort (low; rework 1%) — go."; add_skill
run "$TRIGGER" PreToolUse "$(edit_b b.js)"
check "multi-repo: an unfinished re-run (for widgets) doesn't hold graded gadgets" silent
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "multi-repo: ...while ungraded widgets is still held" denied
teardown
setup; setup_b
mkdir -p "$REPO/src"; : > "$REPO/src/core.js"; git -C "$REPO" add src/core.js
add_skill; add_line "> LinearB: widgets — Kept effort (medium; rework 6%) — y."; add_line "> LinearB: gadgets — Kept effort (medium; rework 6%) — y."
add_printf "> LinearB phase 2 — core.js: ~40 lines rewritten/90d over 3 commits — clean, standard care."
run "$TRIGGER" PreToolUse "$(edit_b b.js)"
check "multi-repo: a phase-2 line naming a widgets file doesn't satisfy gadgets" stage2_any
run "$TRIGGER" PreToolUse "$(tool Edit src/other.js)"
check "multi-repo: ...but satisfies widgets (file found in the repo)" silent
teardown
setup
add_skill; add_line "> LinearB: widgets — Kept effort (medium; rework 6%) — y."; add_stage2
add_skill; add_line "> LinearB: widgets — Kept effort (medium; rework 6%) — y."
run "$TRIGGER" PreToolUse "$(tool Edit app.js)"
check "stage2: a phase-2 line before this repo's latest verdict doesn't count" stage2_held
teardown
setup; setup_b
add_skill; add_skipped
run "$TRIGGER" PreToolUse "$(edit_b b.json)"
check "multi-repo: a skipped line for widgets doesn't release gadgets" denied
run "$TRIGGER" PreToolUse "$(tool Edit config.json)"
check "multi-repo: ...but releases a non-doc edit in widgets" silent
teardown


printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
