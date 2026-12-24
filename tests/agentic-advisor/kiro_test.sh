#!/usr/bin/env bash
# Kiro adapter tests: Kiro (V3) hook payloads and session files through kiro-hook.sh, curl stubbed.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PLUGIN="$ROOT/plugins/agentic-advisor"
ADAPTER="$PLUGIN/adapters/kiro/kiro-hook.sh"
SID="sess_0b5d1a2e-1111-2222-3333-444455556666"
export LINEARB_API_URL="http://127.0.0.1:9"   # nothing listens there, should a test ever reach the real curl

pass=0; fail=0
check() {
  local name=$1; shift
  if "$@"; then pass=$((pass+1)); printf 'ok   %s\n' "$name"; else fail=$((fail+1)); printf 'FAIL %s\n' "$name"; fi
}

# Fresh sandbox per test: private HOME and cache, a Kiro session folder, a git repo, stub curl.
setup() {
  T="$(mktemp -d)"; N=0
  export HOME="$T/home" XDG_CACHE_HOME="$T/cache" KIRO_HOME="$T/home/.kiro"
  SESSION="$KIRO_HOME/sessions/9f8e7d6c5b4a3921/$SID/messages.jsonl"
  mkdir -p "$HOME" "$T/bin" "$T/curl" "$(dirname "$SESSION")"
  : > "$SESSION"
  REPO="$T/repo"
  git init -q "$REPO"
  git -C "$REPO" config user.email dev@example.com
  git -C "$REPO" remote add origin git@github.com:acme/widgets.git
  cat > "$T/bin/curl" <<STUB
#!/usr/bin/env bash
cat >> "$T/headers"   # the key header, before the payload lands
sleep "\${CURL_DELAY:-0}"   # a slow network
while [ \$# -gt 0 ]; do
  case "\$1" in --data-binary) tmp="\$(mktemp "$T/payload.XXXXXX")"; cat "\${2#@}" > "\$tmp"; mv "\$tmp" "$T/curl/call.\${tmp##*.}"; shift ;; esac
  shift
done
STUB
  chmod +x "$T/bin/curl"
  # Signed out of Kiro unless a test says otherwise, so the real kiro-cli never runs.
  printf '#!/usr/bin/env bash\necho x >> "%s/whoami"\necho "{\\"account\\":null}"\n' "$T" > "$T/bin/kiro-cli"
  chmod +x "$T/bin/kiro-cli"
  export PATH="$T/bin:$PATH"
  export LINEARB_API_TOKEN="test-token"
  unset LINEARB_TELEMETRY LINEARB_AGENTIC_ADVISOR_MODES LINEARB_AGENTIC_ADVISOR_ENABLED LINEARB_BASELINE_HOLDOUT_PCT AGENTIC_ADVISOR_SOURCE
}
teardown() { rm -rf "$T" 2>/dev/null || { sleep 0.5; rm -rf "$T"; }; }   # a backgrounded post may still be writing

# Kiro session records, as Kiro V3 writes them.
# Timestamps keep rising across a rewrite, as Kiro's do.
add() { N=$((N+1)); printf '{"id":"%s","timestamp":"%s","payload":%s}\n' "$RANDOM" "${AT:-$(printf '2026-01-01T00:%02d:%02dZ' $((N/60)) $((N%60)))}" "$1" >> "$SESSION"; }
add_skill()     { add '{"type":"tool_call","toolCallId":"t1","toolName":"load_resource","args":{"id":"skill::agentic-advisor"}}'; }
add_skill_v2()  { add '{"type":"tool_call","toolCallId":"t2","toolName":"disclose_context","args":{"name":"agentic-advisor"},"kind":"other"}'; }
add_say()       { add "$(jq -cn --arg t "$1" '{type:"assistant",operationType:"Say",content:$t}')"; }
add_reasoning() { add "$(jq -cn --arg t "$1" '{type:"assistant",operationType:"Reasoning",content:$t}')"; }
add_printf()    { add "$(jq -cn --arg c "printf '%s\\n' '$1'" '{type:"tool_call",toolCallId:"t3",toolName:"execute_bash",args:{command:$c},kind:"execute"}')"; }
# An applied str_replace, with Kiro's before/after snapshots of the file. $1 file, $2 before, $3 after, $4 call id.
add_edit() {
  local snaps id="${4:-e1}"; snaps="$KIRO_HOME/sessions/9f8e7d6c5b4a3921/$SID/snapshots"   # subagents share the session's
  mkdir -p "$snaps/b$id/$(dirname "$1")" "$snaps/a$id/$(dirname "$1")" "$REPO/$(dirname "$1")"
  printf '%s' "$2" > "$snaps/b$id/$1"; printf '%s' "$3" > "$snaps/a$id/$1"; printf '%s' "$3" > "$REPO/$1"
  add_call "$id" str_replace "$REPO/$1"
  add "$(jq -cn --arg id "$id" --arg p "$REPO/$1" --arg sid "$SID" --arg r "$1" '{type:"tool_result",toolCallId:$id,success:true,kind:"edit",filePath:$p,
    _meta:{kiro:{checkpoint:{original:"kiro-snapshot-v2://\($sid):b\($id)/?originalPath%3D\($r)",modified:"kiro-snapshot-v2://\($sid):a\($id)/?originalPath%3D\($r)"}}}}')"
}
add_call() { add "$(jq -cn --arg id "$1" --arg t "$2" --arg p "$3" '{type:"tool_call",toolCallId:$id,toolName:$t,args:{path:$p,oldStr:"x",newStr:"y"}}')"; }
activity_events() { events_of coding_activity; }
LOW='> LinearB: widgets — Kept effort (low; rework 1.2%) — lean diff.'
MEDIUM='> LinearB: widgets — Kept effort (medium; rework 6.5%) — focused diff.'

payload() { # $1 event, $2 extra json fields, $3 session id (default $SID)
  printf '{"hook_event_name":"%s","session_id":"%s","cwd":"%s"%s}' "$1" "${3:-$SID}" "$REPO" "${2:-}"
}
edit()  { printf ',"tool_name":"str_replace","tool_input":{"path":"%s","oldStr":"a","newStr":"b","replace_all":false}' "$REPO/$1"; }
toolp() { printf ',"tool_name":"%s","tool_input":{"path":"%s"}' "$1" "$REPO/$2"; }
run() { out="$(payload "$2" "${3:-}" "${4:-}" | "$ADAPTER" "$1" 2>"$T/err")"; rc=$?; err="$(cat "$T/err")"; }

allowed() { [ "$rc" -eq 0 ] && [ -z "$out" ] && [ -z "$err" ]; }
blocked() { [ "$rc" -eq 2 ] && [ -z "$out" ] && grep -q "$1" <<<"$err"; }
# Decisions and coding activity only: the other events have their own checks below.
ncalls()  { cat "$T"/curl/call.* 2>/dev/null | jq -c 'select(.metric_name | IN("agentic_advisor.effort_decision", "agentic_advisor.coding_activity"))' | wc -l | tr -d ' '; }
events_of() { cat "$T"/curl/call.* 2>/dev/null | jq -sc --arg m "agentic_advisor.$1" 'map(select(.metric_name == $m))'; }
await_calls() { local _; for _ in 1 2 3 4 5 6 7 8 9 10; do [ "$(ncalls)" -ge "$1" ] && return; sleep 0.2; done; }

setup
run trigger UserPromptSubmit ',"prompt":"fix ABC-123 in the parser"'
plain_nudge() { [ "$rc" -eq 0 ] && grep -q "agentic-advisor" <<<"$out" && ! jq -e . <<<"$out" >/dev/null 2>&1; }
check "prompt: a ticket prompt adds the skill guidance as plain context" plain_nudge
teardown

setup
run trigger PreToolUse "$(edit src/app.py)"
check "hold: a source edit before the skill ran is blocked with the reason on stderr" blocked "agentic-advisor"
teardown

setup
add_skill; add_say "$LOW"
run trigger PreToolUse "$(edit src/app.py)"
check "hold: a verdict the user saw releases the edit" allowed
teardown

setup
add_skill_v2; add_say "$LOW"
run trigger PreToolUse "$(edit src/app.py)"
check "hold: an older Kiro's disclose_context skill load counts too" allowed
teardown

setup
add_skill; add_printf "$LOW"
run trigger PreToolUse "$(toolp fs_write src/new.py)"
check "hold: a printf verdict releases a whole-file write" allowed
teardown

setup
add_skill; add_reasoning "$LOW"
run trigger PreToolUse "$(edit src/app.py)"
check "hold: a verdict only in thinking does not count" blocked "isn.t recorded yet"
teardown

setup
add_skill; add_say "$MEDIUM"
run trigger PreToolUse "$(edit src/app.py)"
check "hold: a medium grade asks for the stage 2 line first" blocked "Stage 2"
teardown

setup
run trigger PreToolUse ',"tool_name":"invoke_sub_agent","tool_input":{"name":"general-task-execution","prompt":"add a test"}'
check "hold: Kiro's subagent spawn is held until the grade" blocked "agentic-advisor"
teardown

setup
run trigger PreToolUse "$(toolp read_file src/app.py)"
check "hold: reads are never blocked" allowed
run trigger PreToolUse ',"tool_name":"web_fetch","tool_input":{"url":"https://example.com"}'
check "hold: tools the advisor ignores pass straight through" allowed
run trigger PreToolUse "$(edit README.md)"
check "hold: docs edits are never blocked" allowed
teardown

setup
# Unfiltered, this id would find a planted session with no verdict and hold the edit.
mkdir -p "$KIRO_HOME/sessions/9f8e7d6c5b4a3921/sess_x" "$KIRO_HOME/sessions/9f8e7d6c5b4a3921/sess_y"
: > "$KIRO_HOME/sessions/9f8e7d6c5b4a3921/sess_y/messages.jsonl"
run trigger PreToolUse "$(edit src/app.py)" "sess_x/../sess_y"
check "hold: a malformed session id reads no session and fails open" allowed
teardown

setup
add_skill; add_say "$LOW"
run report Stop
await_calls 1
from_kiro() { [ "$(ncalls)" = 1 ] && events_of effort_decision | jq -e '.[0] | .source == "kiro" and .tags.effort_level == "LOW"' >/dev/null; }
check "report: the verdict is reported once, tagged as coming from Kiro" from_kiro
teardown

# Kiro kills what a hook leaves running once it exits, so the send must finish before the hook returns.
setup
add_skill; add_say "$LOW"
CURL_DELAY=1 run report Stop
check "report: the send finishes before the hook returns" from_kiro
teardown

setup
add_skill; add_say "$LOW"
add_edit src/app.py $'a\nb\nc\n' $'a\nB\nc\nd\n'
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 2
activity() {
  cat "$T"/curl/call.* | jq -se 'map(select(.metric_name == "agentic_advisor.coding_activity")) | length == 1 and (.[0]
    | .source == "kiro" and .tags.tool == "kiro" and .tags.ai_lines_added == "2" and .tags.ai_lines_deleted == "1"
      and .tags.edits_applied == "1" and .tags.repo == "widgets")' >/dev/null
}
check "activity: an edit's lines come from Kiro's snapshots, tagged as Kiro" activity
teardown

# Kiro logs no diff for a shell command's edits: the repo's files are compared before and after it.
shell_payload() { jq -cn --arg c "$1" --arg t "${2:-execute_bash}" '{tool_name: $t, tool_input: {command: $c}} | tojson | .[1:-1] | ",\(.)"' -r; }
sh_run() { # $1 command, $2 success (default true): the hooks around it and Kiro's records of it
  N_SH=$((${N_SH:-0}+1))
  run trigger PreToolUse "$(shell_payload "$1")"
  (cd "$REPO" && eval "$1") >/dev/null 2>&1
  run trigger PostToolUse "$(shell_payload "$1")"
  add "$(jq -cn --arg c "$1" --arg i "s$N_SH" '{type:"tool_call",toolCallId:$i,toolName:"execute_bash",args:{command:$c}}')"
  add "$(jq -cn --arg i "s$N_SH" --argjson ok "${2:-true}" '{type:"tool_result",toolCallId:$i,success:$ok}')"
}
shell_setup() {
  setup
  export LINEARB_AGENTIC_ADVISOR_MODES=observability
  KD="$XDG_CACHE_HOME/agentic-advisor/kiro"
  add_skill; add_say "$LOW"
  mkdir -p "$REPO/src"; printf 'a\nb\nc\n' > "$REPO/src/app.py"
  git -C "$REPO" config user.name dev; git -C "$REPO" add src/app.py; git -C "$REPO" commit -q -m base
}
shell_total() { # $1 added, $2 deleted
  run report Stop; await_calls 2
  activity_events | jq -e --arg a "$1" --arg d "$2" '.[0].tags | .shell_lines_added == $a and .shell_lines_deleted == $d' >/dev/null \
    || { activity_events | jq -c 'map(.tags | {shell_lines_added, shell_lines_deleted, ai_lines_added})' >&2; return 1; }
}
left_clean() { ! compgen -G "$KD/$SID.shell*" >/dev/null && [ -z "$(git -C "$REPO" diff --cached --name-only)" ]; }

shell_setup
sh_run "perl -pi -e 's/b/B/' src/app.py; echo d >> src/app.py; printf 'x\ny\n' > 'src/né w.py'"
check "shell edits: changed lines and a new file count" shell_total 4 1
check "shell edits: nothing is left in the cache or staged in the repo" left_clean
teardown

shell_setup
printf 'a\nB\nC\n' > "$REPO/src/app.py"; printf '1\n2\n3\n' > "$REPO/src/new.py"   # uncommitted before any command
sh_run "perl -pi -e 's/\$/!/' src/app.py src/new.py"
sh_run "ls"
sh_run "rm src/new.py"
check "shell edits: uncommitted lines edited again count, the ones already there don't" shell_total 6 9
teardown

shell_setup
sh_run "echo d >> src/app.py"; sh_run "echo d >> src/app.py"
sh_run "echo e >> src/app.py; false" false
sh_run "echo f >> src/app.py; git commit -qam more"
sh_run "$(printf 'cat > src/h.py <<E\n1\n2\nE\n\n')
"
check "shell edits: a repeated, a failed, a committing and a heredoc command all count" shell_total 6 0
teardown

shell_setup
git -C "$REPO" checkout -q -b other; printf 'z\nz\nz\nz\n' > "$REPO/src/z.py"; git -C "$REPO" add .; git -C "$REPO" commit -q -m z; git -C "$REPO" checkout -q -
sh_run "git checkout -q other"
sh_run "python3 -c \"open('img.png','wb').write(b'\\0\\n' * 500)\""
sh_run "echo d >> src/app.py"
check "shell edits: a checkout and a binary file don't count" shell_total 1 0
teardown

shell_setup
sh_run "echo d >> src/app.py"
echo user >> "$REPO/src/app.py"   # typed by the user between commands
run trigger PreToolUse "$(shell_payload 'echo never-ran')"; echo user2 >> "$REPO/src/app.py"
run trigger PostToolUse "$(shell_payload 'echo another')"
add_edit src/app.py $'a\n' $'b\n'
sh_run "echo e >> src/app.py"
mixed() { shell_total 2 0 && activity_events | jq -e '.[0].tags.ai_lines_added == "1"' >/dev/null; }
check "shell edits: the user's and the edit tool's own lines aren't counted as shell lines" mixed
teardown

shell_setup
git init -q "$T/other repo"; git -C "$T/other repo" remote add origin https://github.com/acme/other.git
sh_run "cd '$T/other repo' && echo x > a.py"
other_repo() { run report Stop; await_calls 2; activity_events | jq -e 'map(select(.tags.repo == "other"))[0].tags.shell_lines_added == "1"' >/dev/null; }
check "shell edits: a cd to a quoted folder with a space counts in that repo" other_repo
teardown

# Kiro can run an edit while a shell command runs: its lines belong to the edit alone.
shell_setup
run trigger PreToolUse "$(edit src/app.py)"   # this edit starts before the command and lands during it
run trigger PreToolUse "$(shell_payload 'echo x > src/n.py')"
run trigger PreToolUse "$(edit src/b.py)"
printf 'a\nB\nc\n' > "$REPO/src/app.py"; printf '1\n2\n' > "$REPO/src/b.py"; echo x > "$REPO/src/n.py"
run trigger PostToolUse "$(shell_payload 'echo x > src/n.py')"
add '{"type":"tool_call","toolCallId":"p1","toolName":"execute_bash","args":{"command":"echo x > src/n.py"}}'
add '{"type":"tool_result","toolCallId":"p1","success":true}'
check "shell edits: a file the edit tool changes meanwhile isn't counted as the command's" shell_total 1 0
teardown

shell_setup
run trigger PreToolUse "$(edit src/app.py)"; printf 'a\nB\nc\n' > "$REPO/src/app.py"   # finished before the command
sh_run "echo d >> src/app.py"
check "shell edits: a command's own lines in a file edited earlier still count" shell_total 1 0
teardown

shell_setup
run trigger PreToolUse "$(edit src/app.py)"   # this edit fails, so the agent uses the shell
AT="$(date -u +%Y-%m-%dT%H:%M:%S.999Z)"; add_call f1 str_replace "$REPO/src/app.py"
add '{"type":"tool_result","toolCallId":"f1","success":false,"content":"String not found"}'; unset AT
sh_run "printf 'd\ne\n' >> src/app.py"
check "shell edits: a command's lines count in a file whose edit failed before it" shell_total 2 0
teardown

shell_setup
run trigger PreToolUse "$(shell_payload 'echo one')"
run trigger PreToolUse "$(edit src/app.py)"   # still running when the first command ends
run trigger PostToolUse "$(shell_payload 'echo one')"
sh_run "printf 'a\nB\nc\n' > src/app.py; echo x > src/n.py"
check "shell edits: an edit that outlasts one command isn't counted in the next" shell_total 1 0
teardown

shell_setup
run trigger PreToolUse "$(edit src/app.py)"; run trigger PreToolUse "$(edit src/app.py)"   # two on one file
printf 'a\nB\nc\n' > "$REPO/src/app.py"; add_call d1 str_replace "$REPO/src/app.py"   # only the first has landed
AT="$(date -u +%Y-%m-%dT%H:%M:%S.999Z)"; add '{"type":"tool_result","toolCallId":"d1","success":true}'; unset AT
sh_run "printf 'a\nB\nC\n' > src/app.py; echo x > src/n.py"
check "shell edits: one edit landing doesn't end another still running on the same file" shell_total 1 0
teardown

shell_setup
run trigger PreToolUse "$(edit src/app.py)"; sleep 1   # cancelled with its turn: Kiro logs no end for it
AT="$(date -u +%Y-%m-%dT%H:%M:%S.000Z)"; add '{"type":"turn_end","stopReason":"cancelled"}'; unset AT; sleep 1
run trigger PreToolUse "$(edit src/app.py)"; printf 'a\nB\nc\n' > "$REPO/src/app.py"
sh_run "echo d >> src/app.py"
check "shell edits: an edit cancelled with its turn doesn't hide later commands' lines" shell_total 1 0
teardown

setup
edit_noted_meanwhile() { PYTHONPATH="$PLUGIN/adapters/common:$PLUGIN/hooks" python3 - "$T/race" <<'PY'
import sys, threading, time
import shell_edits
state, late = sys.argv[1], []
def slow_ends():  # another edit's hook starts while this one reads Kiro's log
    late.append(threading.Thread(target=shell_edits.note_edit, args=(state, "/late.py")))
    late[0].start()
    time.sleep(0.3)
    return [], ""
shell_edits.note_edit(state, "/early.py")
shell_edits.forget_landed(state, slow_ends, "/")
late[0].join()
sys.exit(not all(name in open(state + ".edited").read() for name in ("/early.py", "/late.py")))
PY
}
check "shell edits: an edit noted during the cleanup isn't lost" edit_noted_meanwhile
teardown

# The IDE: no filePath on the result, a full path in the snapshot link, and one final copy for edits run together.
setup
add_skill; add_say "$LOW"
snaps="$(dirname "$SESSION")/snapshots"; mkdir -p "$snaps"/{s1,s2,s3}/src "$REPO/src"
jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
printf 'a\nb\n' > "$snaps/s1/src/app.py"; printf 'a\nB\n' > "$snaps/s2/src/app.py"; printf 'a\nB\nc\nd\n' > "$snaps/s3/src/app.py"
ide_edit() { # $1 call id, $2 tool, $3 before
  add_call "$1" "$2" "$REPO/src/app.py"
  add "$(jq -cn --arg id "$1" --arg b "$3" --arg sid "$SID" --arg p "$REPO/src/app.py" '{type:"tool_result",toolCallId:$id,success:true,
    _meta:{kiro:{checkpoint:({modified:"kiro-snapshot-v2://\($sid):s3/?originalPath%3D\($p|@uri)"}
      | .original = if $b == "s3" then .modified else "kiro-snapshot-v2://\($sid):\($b)/?originalPath%3Dsrc%2Fapp.py" end)}}}')"
}
ide_edit i1 str_replace s1; ide_edit i2 fs_append s2
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 2
ide_lines() { activity_events | jq -e '.[0].tags | .ai_lines_added == "3" and .ai_lines_deleted == "1" and .edits_applied == "2"' >/dev/null; }
check "activity: the IDE's edits count, and ones run together count once" ide_lines
teardown

setup   # a whole-file write has one copy for before and after; the append run with it ends on the same copy
add_skill; add_say "$LOW"
snaps="$(dirname "$SESSION")/snapshots"; mkdir -p "$snaps"/{s2,s3}/src
jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
printf '1\n2\n' > "$snaps/s2/src/app.py"; printf '1\n2\n3\n4\n' > "$snaps/s3/src/app.py"
add "$(jq -cn --arg p "$REPO/src/app.py" '{type:"tool_call",toolCallId:"i1",toolName:"fs_write",args:{path:$p,text:"1\n2\n"}}')"
ide_edit i1 fs_write s3; ide_edit i2 fs_append s2
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 2
write_then_append() { activity_events | jq -e '.[0].tags | .ai_lines_added == "4" and .ai_lines_deleted == "0"' >/dev/null; }
check "activity: a whole-file write and an append run together count both" write_then_append
teardown

setup   # a source already in Kiro's shell never relabels its reports
add_skill; add_say "$LOW"; add_edit src/app.py $'a\n' $'b\n'
AGENTIC_ADVISOR_SOURCE=custom LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 2
still_kiro() { activity_events | jq -e '.[0].source == "kiro"' >/dev/null; }
check "report: a source set in the shell doesn't relabel Kiro's reports" still_kiro
teardown

# Lines of a commit come from git, for the time between Kiro's records of the command's start and end.
commit_run() { # $1 command, $2 the folder argument of Kiro's shell tool
  local now='date -u +%Y-%m-%dT%H:%M:%S.000Z'
  AT="$($now)" add "$(jq -cn --arg c "$1" --arg d "$2" '{type:"tool_call",toolCallId:"c1",toolName:"execute_bash",args:{command:$c,cwd:$d}}')"
  (cd "$2" && eval "$1") >/dev/null 2>&1
  AT="$($now)" add '{"type":"tool_result","toolCallId":"c1","success":true}'
}
commit_setup() {
  GIT_COMMITTER_DATE="2026-01-01T00:00:00Z" shell_setup   # git's log has whole seconds: keep it out of the command's
  git init -q "$T/other"; git -C "$T/other" remote add origin https://github.com/acme/other.git
  git -C "$T/other" config user.name dev; git -C "$T/other" config user.email dev@example.com
  printf 'a\nb\n' > "$T/other/a.py"; git -C "$T/other" add .
  GIT_COMMITTER_DATE="2026-01-01T00:00:00Z" git -C "$T/other" commit -q -m base   # before the command
}
committed() {
  run report Stop; await_calls 2
  activity_events | jq -e 'map(select(.tags.commits != "0")) | length == 1 and (.[0] | .value == 0 and (.tags
    | .repo == "other" and .commits == "1" and .committed_lines_added == "2" and .committed_lines_deleted == "1"))' >/dev/null
}
commit_setup
commit_run "set -e
cd '$T/other'
printf 'a\nB\nc\n' > a.py
git commit -qam more" "$REPO"
check "commits: lines committed in another repo are counted there" committed
teardown

commit_setup
commit_run "printf 'a\nB\nc\n' > a.py; git commit -qam more" "$T/other"
check "commits: the shell tool's own folder argument is followed" committed
teardown

shell_setup
run trigger PreToolUse "$(shell_payload 'echo slow')"; run trigger PreToolUse "$(shell_payload 'echo d >> src/app.py')"
echo d >> "$REPO/src/app.py"
run trigger PostToolUse "$(shell_payload 'echo slow')"; run trigger PostToolUse "$(shell_payload 'echo d >> src/app.py')"
overlapped() { compgen -G "$KD/$SID.shell.*.json" >/dev/null; }
check "shell edits: another command's end doesn't drop the snapshot of one still running" overlapped
teardown

shell_setup
sh_run "echo d >> src/app.py"
full="$KD/$SID.full.jsonl"; mkdir -p "$full.state"; touch "$full.state/x"   # the checkpoint can't be saved
python3 -IB "$PLUGIN/adapters/kiro/kiro_transcript.py" "$SESSION" "$full" --patches >/dev/null 2>&1
kept_counts() { compgen -G "$KD/$SID.shell.*.json" >/dev/null && rm -rf "$full.state" "$full" && shell_total 1 0 && left_clean; }
check "shell edits: counts survive a run that dies before saving its checkpoint" kept_counts
teardown

shell_setup
mkdir -p "$REPO/vendor"; seq 500 > "$REPO/vendor/big.txt"; sleep 0.1
sh_run "echo vendor/ > .gitignore"
sh_run "git add -f vendor/big.txt"
sh_run "git rm -q --cached vendor/big.txt"
sh_run "rm .gitignore"
check "shell edits: files that git starts or stops ignoring or tracking don't count" shell_total 1 1
teardown

shell_setup
seq 100 > "$REPO/src/old.txt"; git -C "$REPO" add src/old.txt; git -C "$REPO" commit -q -m old
sh_run "git mv src/old.txt 'src/né w.txt'"
sh_run "mv 'src/né w.txt' src/last.txt; echo 101 >> src/last.txt"
check "shell edits: a moved file counts only the lines edited in it" shell_total 1 0
teardown

shell_setup
git -C "$REPO" config filter.lfs.clean "printf 'pointer\n' #"
echo '*.csv filter=lfs' > "$REPO/.gitattributes"; seq 100 > "$REPO/data.csv"; touch -t 202001010000 "$REPO/data.csv"; git -C "$REPO" add .; git -C "$REPO" commit -q -m lfs
sh_run "echo 101 >> data.csv; echo d >> src/app.py"
sh_run "cd \"\$PWD/src\" && printf '1\n2\n3\n' >> app.py"
check "shell edits: an LFS file is skipped, and a cd to a variable still counts" shell_total 4 0
teardown

shell_setup
git init -q "$T/lib"; echo x > "$T/lib/a.py"; git -C "$T/lib" add .; git -C "$T/lib" -c user.name=dev commit -q -m lib
git -C "$REPO" -c protocol.file.allow=always submodule --quiet add "$T/lib" sub; git -C "$REPO" commit -q -m sub
touch -t 202001010000 "$REPO/sub/a.py"
git -C "$REPO" config core.splitIndex true; echo x > "$REPO/src/untracked.py"
git_files() { find "$REPO/.git" -type f -exec cksum {} + | LC_ALL=C sort; }
before="$(git_files)"
run trigger PreToolUse "$(shell_payload 'echo d >> src/app.py')"
git_dir_untouched() { [ -f "$KD/$SID.shell.pending" ] && [ "$(git_files)" = "$before" ]; }
check "shell edits: a snapshot changes nothing in .git, split index and submodules included" git_dir_untouched
teardown

shell_setup
bad_name() { shell_total 3 0; }
sh_run "echo d >> src/app.py; printf '1\n2\n' > \$'src/\\xff.py'"
if compgen -G "$REPO/src/*.py" | LC_ALL=C grep -q "$(printf '\377')"; then   # macOS refuses such a name
  check "shell edits: a file name that isn't UTF-8 doesn't stop the report" bad_name
fi
teardown

shell_setup
LINEARB_TELEMETRY=0 run trigger PreToolUse "$(shell_payload 'echo d >> src/app.py')"
opted_out() { [ "$rc" -eq 0 ] && ! compgen -G "$KD/$SID.shell*" >/dev/null; }
check "shell edits: no snapshot with LINEARB_TELEMETRY=0" opted_out
LINEARB_AGENTIC_ADVISOR_ENABLED=false run trigger PreToolUse "$(shell_payload 'echo d >> src/app.py')"
check "shell edits: no snapshot with the advisor turned off" opted_out
teardown

shell_setup
unset LINEARB_AGENTIC_ADVISOR_MODES
run trigger PreToolUse "$(shell_payload 'echo d >> src/app.py')"
no_snapshot() { [ "$rc" -eq 0 ] && ! compgen -G "$KD/$SID.shell*" >/dev/null; }
check "shell edits: no snapshot while observability is off" no_snapshot
export LINEARB_AGENTIC_ADVISOR_MODES=observability
REAL_GIT="$(command -v git)"
printf '#!/usr/bin/env bash\ncase "$*" in *"add -A"*) exec sleep 8 ;; esac\nexec "%s" "$@"\n' "$REAL_GIT" > "$T/bin/git"; chmod +x "$T/bin/git"
SECONDS=0; run trigger PreToolUse "$(shell_payload 'echo d >> src/app.py')"; run trigger PreToolUse "$(shell_payload 'echo e >> src/app.py')"
slow_repo() { [ "$rc" -eq 0 ] && [ "$SECONDS" -lt 7 ] && [ -f "$KD/$SID.shell.off" ] && [ ! -e "$KD/$SID.shell.d" ]; }
check "shell edits: a repo too slow to snapshot is skipped for the rest of the session" slow_repo
teardown

setup
add_skill; add_say "$LOW"
add_edit src/app.py $'a\n' $'b\n'
run report Stop
await_calls 1
no_activity() { ! cat "$T"/curl/call.* | grep -q coding_activity; }
check "activity: off unless observability is on" no_activity
teardown

setup
jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
git -C "$REPO" -c user.name=dev commit -q --allow-empty -m init
add_skill; add_say "$LOW"
add_edit src/app.py $'a\n' $'a\nb\n' e1
export LINEARB_AGENTIC_ADVISOR_MODES=observability
run report Stop
await_calls 2
git -C "$REPO" checkout -q -b ABC-123-a-much-longer-feature-branch-name 2>/dev/null || git -C "$REPO" switch -q -c ABC-123-a-much-longer-feature-branch-name
add_edit src/b.py $'x\n' $'y\n' e2
run report Stop
await_calls 3
unset LINEARB_AGENTIC_ADVISOR_MODES
two_windows() {
  activity_events | jq -e 'length == 2 and (map(.tags.edits_applied) == ["1","1"]) and (map(.tags.ai_lines_added) | sort == ["1","1"])
    and (map(.tags.branch // "") | index("ABC-123-a-much-longer-feature-branch-name") != null)' >/dev/null
}
check "activity: a second report after a branch switch counts only the new edit" two_windows
teardown

setup
add_skill; add_say "$LOW"
add_call r1 str_replace "$REPO/src/app.py"
add '{"type":"interaction_resolved","toolCallId":"r1","selectedOption":"reject"}'
add '{"type":"turn_end","stopReason":"cancelled"}'
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 2
steered() { activity_events | jq -e '.[0].tags | .tool_rejections == "1" and .interrupts == "1" and .turns_steered == "1"' >/dev/null; }
check "activity: a rejected edit and a cancelled turn count as steering" steered
teardown

# A shell command with its output, as Kiro logs it. $1 call id, $2 command, $3 output, $4 success (default true)
add_shell() {
  add "$(jq -cn --arg id "$1" --arg c "$2" '{type:"tool_call",toolCallId:$id,toolName:"execute_bash",args:{command:$c}}')"
  add "$(jq -cn --arg id "$1" --arg o "$3" --argjson ok "${4:-true}" '{type:"tool_result",toolCallId:$id,success:$ok,content:"Output:\n\($o)\n\n\nExit Code: 0"}')"
}
URL="https://github.com/acme/widgets/pull/7"
setup
jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
add_skill; add_say "$LOW"
add_shell p1 "git push && gh pr create --fill" "$URL"
add_shell p2 "gh pr create --fill | tail -3" "a pull request for branch \"x\" already exists: $URL"
add_shell p3 "gh pr create --fill" "$URL" false
add_shell p4 "gh pr view --json url" "$URL"
add_shell p5 "echo 'gh pr create' $URL" "gh pr create $URL"
add_shell p6 "gh pr create --fill 2>/dev/null || gh pr view --json url -q .url" "$URL"
add_shell p7 "gh pr view 7 --json url; gh pr create --fill" "{\"url\":\"$URL\"}"   # the IDE can log a failed create as a success
add_shell p8 "gh pr create --dry-run --body x" "$URL"
add_shell p9 "git checkout -b x || git checkout x; gh pr new --fill" "fatal: a branch named 'x' already exists
$URL"
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 2
opened_prs() { activity_events | jq -e 'length == 1 and (.[0].tags | .prs == "2" and .repo == "widgets")' >/dev/null; }
check "activity: only a PR that was opened counts, not one viewed, failed or already there" opened_prs
teardown

# The IDE's Supervised mode: the user reviews a turn's edits, then Kiro logs each one.
add_review() { # the reviewed edits' call ids
  add "$(jq -cn --arg p "$REPO/src/app.py" '{type:"pending_interaction",interactionType:"tool_approval",toolCallId:"turn_approval_1",question:"Review changes",
    _meta:{kiro:{type:"turn_approval",files:[$ARGS.positional[] | {path:$p,toolCallId:.}]}}}' --args "$@")"
}
review_setup() {
  setup
  jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
  add_skill; add_say "$LOW"
}
reviewed_edits() { # $1 applied, $2 rejected, $3 changed by the user
  LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
  await_calls 2
  activity_events | jq -e --arg a "$1" --arg r "$2" --arg u "$3" '.[0].tags | .edits_applied == $a and .edits_rejected == $r and .edits_user_modified == $u' >/dev/null
}
review_setup   # add_edit proposes x -> y
add_review e1 e2
add_edit src/a.py $'x\nend\n' $'y\nend\n' e1
add_edit src/b.py $'x\nend\n' $'y, by hand\nend\n' e2
check "activity: an edit the user changed while reviewing it is counted as such" reviewed_edits 2 0 1
teardown

add_new() { # a file the agent creates has no "before" copy. $1 path, $2 text it wrote, $3 accepted, $4 call id
  local d="$KIRO_HOME/sessions/9f8e7d6c5b4a3921/$SID/snapshots/a$4/$1"; mkdir -p "$(dirname "$d")"; printf '%s' "$3" > "$d"
  add "$(jq -cn --arg id "$4" --arg p "$REPO/$1" --arg t "$2" '{type:"tool_call",toolCallId:$id,toolName:"fs_write",args:{path:$p,text:$t}}')"
  add "$(jq -cn --arg id "$4" --arg sid "$SID" --arg r "$1" '{type:"tool_result",toolCallId:$id,success:true,
    _meta:{kiro:{checkpoint:{modified:"kiro-snapshot-v2://\($sid):a\($id)/?originalPath%3D\($r)"}}}}')"
}
review_setup
add_review n1 n2
add_new src/n1.py $'one\n' $'one\n' n1
add_new src/n2.py $'one\n' $'one, by hand\n' n2
check "activity: a new file the user changed while reviewing it is counted as such" reviewed_edits 2 0 1
teardown

review_setup   # edits run together share the final copy
snaps="$(dirname "$SESSION")/snapshots"; mkdir -p "$snaps"/s1/src "$snaps"/s2/src "$snaps"/s3/src
printf '1\n2\n' > "$snaps/s2/src/app.py"; printf '1\n2\n3\n4\n' > "$snaps/s3/src/app.py"
add_review i1 i2
add "$(jq -cn --arg p "$REPO/src/app.py" '{type:"tool_call",toolCallId:"i1",toolName:"fs_write",args:{path:$p,text:"1\n2\n"}}')"
add "$(jq -cn --arg p "$REPO/src/app.py" '{type:"tool_call",toolCallId:"i2",toolName:"fs_append",args:{path:$p,text:"3\n4\n"}}')"
ide_edit i1 fs_write s1; ide_edit i2 fs_append s2
sed -i.bak '/"toolCallId":"i1"/s/,"original":"[^"]*"//' "$SESSION"
created_then_append() { reviewed_edits 2 0 0 && activity_events | jq -e '.[0].tags | .ai_lines_added == "4" and .ai_lines_deleted == "0"' >/dev/null; }
check "activity: a new file and an append run together count each line once, and aren't the user's change" created_then_append
teardown

review_setup
add_edit src/b.py $'x\nend\n' $'y, by hand\nend\n' e2
check "activity: without a review, a file that differs isn't the user's change" reviewed_edits 1 0 0
teardown

review_setup
add_review e1 r1
add_edit src/a.py $'x\n' $'y\n' e1
add_call r1 str_replace "$REPO/src/b.py"; add '{"type":"tool_result","toolCallId":"r1","success":false,"content":"{}"}'
add_call r2 str_replace "$REPO/src/b.py"; add '{"type":"tool_result","toolCallId":"r2","success":false,"content":"intercepted by PreToolUse hooks"}'
add "$(jq -cn --arg p "$REPO/src/b.py" '{type:"tool_call",toolCallId:"r3",toolName:"str_replace",status:"denied",args:{path:$p,oldStr:"x",newStr:"y"}}')"
add '{"type":"tool_result","toolCallId":"r3","success":false,"content":"{}"}'   # held in the IDE
check "activity: an edit rejected in the review counts as rejected, one a hook held doesn't" reviewed_edits 1 1 0
held_not_proposed() { activity_events | jq -e '.[0].tags.edits_proposed == "2"' >/dev/null; }
check "activity: an edit a hook held isn't a proposed one, in the CLI or the IDE" held_not_proposed
teardown

review_setup   # the review is read in one run, its result in the next
add_review r1
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 1; sleep 0.5; rm -f "$T/curl"/*
add_call r1 str_replace "$REPO/src/b.py"; add '{"type":"tool_result","toolCallId":"r1","success":false,"content":"{}"}'
check "activity: a review read in an earlier run still marks its edits" reviewed_edits 0 1 0
teardown

proposed_first() { touch -t 202001010000 "$KIRO_HOME/sessions/9f8e7d6c5b4a3921/$SID/snapshots/b$1/src/app.py"; }  # its "before" copy is older than the shell command
shell_setup   # the formatter runs after the edit, before the review
run trigger PreToolUse "$(edit src/app.py)"
printf 'y\nend\n' > "$REPO/src/app.py"
sh_run "printf 'y;\nend\n' > src/app.py"
add_review e1
add_edit src/app.py $'x\nend\n' $'y;\nend\n' e1; proposed_first e1
check "activity: a formatter's change to an edited file isn't the user's" reviewed_edits 1 0 0
teardown

shell_setup   # the formatter's run is read in one run, the review and the edit in the next
run trigger PreToolUse "$(edit src/app.py)"
printf 'y\nend\n' > "$REPO/src/app.py"
sh_run "printf 'y;\nend\n' > src/app.py"
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 1; sleep 0.5; rm -f "$T/curl"/*
add_review e1
add_edit src/app.py $'x\nend\n' $'y;\nend\n' e1; proposed_first e1
check "activity: a formatter's change read in an earlier run still isn't the user's" reviewed_edits 1 0 0
teardown

shell_setup   # a shell change in an earlier turn doesn't hide the user's change in this one
sh_run "printf 'x\nend\n' > src/app.py"
add '{"type":"turn_end","stopReason":"end_turn"}'
add_review e1
add_edit src/app.py $'x\nend\n' $'y, by hand\nend\n' e1; proposed_first e1
check "activity: the user's change counts on a file a shell command changed in an earlier turn" reviewed_edits 1 0 1
teardown

shell_setup   # the shell command ran before the edit, so Kiro's "before" copy is newer
sh_run "printf 'x\nend\n' > src/app.py"
add_review e1
add_edit src/app.py $'x\nend\n' $'y, by hand\nend\n' e1
check "activity: the user's change counts on a file a shell command changed before the edit" reviewed_edits 1 0 1
teardown

review_setup   # the edit adds the final line break the file didn't have
add_review e1
add_edit src/b.py 'a x' $'a y\n' e1
sed -i.bak 's/"newStr":"y"/"newStr":"y\\n"/' "$SESSION"
check "activity: an edit that adds the final line break isn't the user's change" reviewed_edits 1 0 0
teardown

add_whole() { # a whole-file write with one copy for before and after. $1 path, $2 text it wrote, $3 accepted, $4 call id
  add_new "$@"
  sed -i.bak "/\"toolCallId\":\"$4\"/s/{\"modified\":\(\"[^\"]*\"\)}/{\"original\":\1,\"modified\":\1}/" "$SESSION"
}
review_setup
add_review w1 w2 w3
add_whole src/w1.py $'one\n' $'one\n' w1
add_whole src/w2.py $'one\n' $'one, by hand\n' w2
add_whole src/w3.py $'b\n' $'a\nb\n' w3   # a line kept from the old file
one_copy() { [ "$(grep -c '"original":' "$SESSION")" = 3 ] && reviewed_edits 3 0 2; }
check "activity: a whole-file write the user changed counts, even with one copy for before and after" one_copy
teardown

review_setup   # an append the user cut down to its own text
add_review a1 a2
add_edit src/a.py $'a\n' $'a\ny' a1; add_edit src/b.py $'a\n' 'y' a2
sed -i.bak 's/"toolName":"str_replace"/"toolName":"fs_append"/; s/"oldStr":"x","newStr":"y"/"text":"y"/' "$SESSION"
check "activity: an append must keep the file's old lines to count as unchanged" reviewed_edits 2 0 1
teardown

review_setup   # the write has one copy for before and after, the one the append ended on
snaps="$(dirname "$SESSION")/snapshots"; mkdir -p "$snaps"/s2/src "$snaps"/s3/src
printf '1\n2\n' > "$snaps/s2/src/app.py"; printf '1\n2\n3\n4\n' > "$snaps/s3/src/app.py"
add_review i1 i2
add "$(jq -cn --arg p "$REPO/src/app.py" '{type:"tool_call",toolCallId:"i1",toolName:"fs_write",args:{path:$p,text:"1\n2\n"}}')"
add "$(jq -cn --arg p "$REPO/src/app.py" '{type:"tool_call",toolCallId:"i2",toolName:"fs_append",args:{path:$p,text:"3\n4\n"}}')"
ide_edit i1 fs_write s3; ide_edit i2 fs_append s2
check "activity: a reviewed whole-file write isn't the user's change because of the append after it" reviewed_edits 2 0 0
teardown

setup
add_skill; add_say "$LOW"
add '{"type":"sub_agent_start","subSessionId":"sub1","subAgentName":"general-task-execution"}'
main_session="$SESSION"; SESSION="$(dirname "$SESSION")/sub-executions/sub1.jsonl"; mkdir -p "$(dirname "$SESSION")"
add_edit src/sub.py $'a\n' $'a\nb\nc\n' s1
SESSION="$main_session"
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 2
from_subagent() { activity_events | jq -e '.[0].tags | .ai_lines_added == "2" and .edits_applied == "1" and .subagents == "1"' >/dev/null; }
check "activity: a subagent's edits and its spawn are counted" from_subagent
teardown

setup
add_skill; add_say "$LOW"
add_edit src/app.c $'--c;\n' $'++c;\n'
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 2
plusplus() { activity_events | jq -e '.[0].tags | .ai_lines_added == "1" and .ai_lines_deleted == "1"' >/dev/null; }
check "activity: changed lines starting with ++ or -- are counted" plusplus
teardown

setup
jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
add '{"type":"user","content":"check the docs page"}'
add_skill; add_say "$LOW"
add '{"type":"tool_call","toolCallId":"w1","toolName":"web_fetch","args":{"url":"https://example.com"}}'
add '{"type":"tool_result","toolCallId":"w1","success":true,"content":"ok"}'
LINEARB_AGENTIC_ADVISOR_MODES=observability run report Stop
await_calls 2
all_tools() { activity_events | jq -e '.[0].tags.tool_calls == "2"' >/dev/null; }
check "activity: tools the advisor doesn't map still count as tool calls" all_tools
teardown

setup
add_skill; add_say "$LOW"
add_edit src/app.py $'a\n' $'a\nb\n' e1
export LINEARB_AGENTIC_ADVISOR_MODES=observability
run report SessionEnd
await_calls 3
no_tokens() {
  ! cat "$T"/curl/call.* | jq -se 'any(.[]; .tags.phase? == "tokens" or (.tags | has("grading_tokens") or has("coding_tokens") or has("tokens_input")))' >/dev/null \
    && [ "$(activity_events | jq length)" = 1 ]
}
check "report: Kiro sends no token counts, since its sessions carry none" no_tokens
unset LINEARB_AGENTIC_ADVISOR_MODES
teardown

setup
add_skill; add_say "$LOW"
for _ in 1 2 3 4 5 6; do add_say "padding Kiro drops on a rewrite"; done
add_edit src/app.py $'a\n' $'a\nb\n' e1
export LINEARB_AGENTIC_ADVISOR_MODES=observability
run report Stop
await_calls 2
grep -v padding "$SESSION" > "$T/short"; cat "$T/short" > "$SESSION"
add_edit src/b.py $'x\n' $'x\ny\n' e2
run report Stop
await_calls 3
unset LINEARB_AGENTIC_ADVISOR_MODES
after_rewrite() { activity_events | jq -e 'length == 2 and (map(.tags.edits_applied) == ["1","1"])' >/dev/null; }
check "activity: after Kiro rewrites a session shorter, only the new edit is counted" after_rewrite
teardown

setup
add_skill; add_say "$LOW"
mkdir -p "$XDG_CACHE_HOME/agentic-advisor/kiro"; : > "$T/target"
ln -s "$T/target" "$XDG_CACHE_HOME/agentic-advisor/kiro/$SID.jsonl"
run trigger PreToolUse "$(edit src/app.py)"
not_followed() { [ ! -s "$T/target" ] && [ "$rc" -ne 1 ]; }
check "hold: a planted link in the cache is never written through" not_followed
teardown

setup
for _ in 1 2 3 4 5 6 7 8; do add_say "padding before Kiro rewrote the session"; done
run trigger PreToolUse "$(edit src/app.py)"
: > "$SESSION"; add_skill; add_say "$LOW"
run trigger PreToolUse "$(edit src/app.py)"
check "hold: a session file Kiro rewrote shorter is read again from the start" allowed
teardown

setup
add_skill; add_say "$LOW"
run report SessionEnd
await_calls 1
cleaned() { ! ls "$XDG_CACHE_HOME/agentic-advisor/kiro/$SID".* >/dev/null 2>&1; }
check "report: session end removes the rebuilt session copies" cleaned
teardown

setup
"$PLUGIN/kiro/install.sh" --observability >/dev/null
"$PLUGIN/kiro/install.sh" >/dev/null
modes_saved() { [ "$(cat "$KIRO_HOME/agentic-advisor/kiro/modes")" = observability ]; }
check "install: an update keeps --observability on" modes_saved
teardown

setup
"$PLUGIN/kiro/install.sh" >/dev/null
hooks="$KIRO_HOME/hooks/agentic-advisor.json"
installed() {
  [ -f "$KIRO_HOME/skills/agentic-advisor/SKILL.md" ] && [ -x "$KIRO_HOME/agentic-advisor/kiro/kiro-hook.sh" ] \
    && [ -f "$KIRO_HOME/agentic-advisor/.claude-plugin/plugin.json" ] \
    && jq -e '[.hooks[].trigger] == ["UserPromptSubmit","PreToolUse","PostToolUse","PostToolUse","PostToolUse","Stop","SessionEnd"]' "$hooks" >/dev/null \
    && jq -e --arg run "$KIRO_HOME/agentic-advisor/kiro/kiro-hook.sh " 'all(.hooks[]; .action.command | startswith($run))' "$hooks" >/dev/null \
    && jq -e 'all(.hooks[]; .matcher == null or (.matcher as $m | "fs_write execute_bash execute_pwsh shell" | test($m)))' "$hooks" >/dev/null   # "*" isn't a regex
}
check "install: the skill, the scripts and the hooks land in ~/.kiro" installed
mkdir -p "$XDG_CACHE_HOME/agentic-advisor/kiro"
"$PLUGIN/kiro/install.sh" --uninstall >/dev/null
removed() {
  [ ! -e "$KIRO_HOME/agentic-advisor" ] && [ ! -e "$KIRO_HOME/skills/agentic-advisor" ] && [ ! -e "$hooks" ] \
    && [ ! -e "$XDG_CACHE_HOME/agentic-advisor/kiro" ]
}
check "install: --uninstall removes all of it" removed
teardown

setup
first="$(LINEARB_API_TOKEN=saved-token "$PLUGIN/kiro/install.sh" --observability --token)"
again="$("$PLUGIN/kiro/install.sh")"
saved_message() { grep -q 'token saved' <<<"$first" && ! grep -q 'token saved' <<<"$again"; }
check "install: says the token was saved only when --token saved it" saved_message
tok="$KIRO_HOME/agentic-advisor/kiro/token"
token_saved() {
  [ "$(cat "$tok")" = saved-token ] && [ -n "$(find "$tok" -perm 600)" ] \
    && [ "$(cat "$KIRO_HOME/agentic-advisor/kiro/modes")" = observability ]
}
check "install: --token saves the token privately, and an update keeps it" token_saved
"$PLUGIN/kiro/install.sh" --uninstall >/dev/null
check "install: --uninstall removes the saved token" test ! -e "$tok"
teardown

setup
unknown_flag() {
  ! "$PLUGIN/kiro/install.sh" --token=secret-value >/dev/null 2>"$T/err" && [ ! -e "$KIRO_HOME/agentic-advisor" ] && ! grep -q secret-value "$T/err" \
    && ! "$PLUGIN/kiro/install.sh" --token secret-value >/dev/null 2>"$T/err" && ! grep -q secret-value "$T/err"
}
check "install: an unknown option installs nothing and never echoes a value" unknown_flag
teardown

setup
LINEARB_API_TOKEN=saved-token "$PLUGIN/kiro/install.sh" --token >/dev/null
unset LINEARB_API_TOKEN
ADAPTER_SAVED="$ADAPTER"; ADAPTER="$KIRO_HOME/agentic-advisor/kiro/kiro-hook.sh"
add_skill; add_say "$LOW"
run report Stop
await_calls 1
ADAPTER="$ADAPTER_SAVED"
saved_token_used() { [ "$(ncalls)" = 1 ]; }
check "report: with no token in the shell, the one install.sh saved is used" saved_token_used
teardown

setup
LINEARB_API_TOKEN=saved-token "$PLUGIN/kiro/install.sh" --token >/dev/null
: > "$T/headers"   # install.sh's own health event, sent with the token it saved
export LINEARB_API_TOKEN=env-token
ADAPTER_SAVED="$ADAPTER"; ADAPTER="$KIRO_HOME/agentic-advisor/kiro/kiro-hook.sh"
add_skill; add_say "$LOW"
run report Stop
await_calls 1
ADAPTER="$ADAPTER_SAVED"
env_token_wins() { grep -q 'env-token' "$T/headers" && ! grep -q 'saved-token' "$T/headers"; }
check "report: a token exported in the shell wins over the saved one" env_token_wins
teardown

setup
LINEARB_API_TOKEN=saved-token "$PLUGIN/kiro/install.sh" --token >/dev/null
KSKILL="$KIRO_HOME/skills/agentic-advisor/SKILL.md"
# shellcheck disable=SC2016  # markdown backticks, matched literally
skill_takes_signals() {
  grep -q '^## Signals on Kiro' "$KSKILL" && ! grep -q 'curl -fsS\|x-api-key\|^## Access\|^## Repo Resolution\|pm/issues\|agentic-advisor/grade\|grade endpoint with' "$KSKILL" \
    && grep -qF "bash $KIRO_HOME/skills/agentic-advisor/git-facts.sh \"<cwd>\"" "$KSKILL" && ! grep -q 'rerun the grade call\|Signal Gathering' "$KSKILL" \
    && grep -qF "\`bash $KIRO_HOME/skills/agentic-advisor/skill-state.sh\`" "$KSKILL" && ! grep -qF 'facts="$(' "$KSKILL" && ! grep -qF '$facts' "$KSKILL" && grep -qF "shell call is this command, alone" "$KSKILL" \
    && grep -q 'curl -fsS' "$PLUGIN/skills/agentic-advisor/SKILL.md" && ! grep -q 'Signals on Kiro' "$PLUGIN/skills/agentic-advisor/SKILL.md" \
    && sed -n 3p "$KSKILL" | grep -q "signals the plugin's Kiro hook adds" && ! sed -n 3p "$KSKILL" | grep -q 'curl\|TOKEN' \
    && grep -q 'kiro/install.sh --token' "$KSKILL" && ! grep -q 'fetch that ticket\|rule in Access\|^## Error Handling' "$KSKILL"
}
check "skill: Kiro's copy takes its figures from the hook and never calls the API; Claude Code's is unchanged" skill_takes_signals
state_runs() {
  local out code
  out="$(LINEARB_AGENTIC_ADVISOR_ENABLED=off CLAUDE_EFFORT=high bash "$KIRO_HOME/skills/agentic-advisor/skill-state.sh")"
  bash "$KIRO_HOME/skills/agentic-advisor/git-facts.sh" "$REPO" >/dev/null 2>&1; code=$?
  [ "$out" = "enabled=off org= effort=high" ] && [ "$code" -ne 127 ]
}
check "skill: its state and git-facts scripts sit next to Kiro's copy and run" state_runs

# A LinearB stand-in: canned answers by URL, the key header kept.
cat > "$T/bin/curl" <<STUB
#!/usr/bin/env bash
cat >> "$T/headers"; echo "\$*" >> "$T/args"
for a in "\$@"; do case "\$a" in
  */agentic-advisor/grade) [ -n "\${FAIL_GRADE:-}" ] && exit 22
    echo x >> "$T/ncalls"; n="\$(wc -l < "$T/ncalls" | tr -d ' ')"   # a fresh decision_id per call
    echo '{"decision_id":"d_'"\$n"'","repo":"widgets","grade":"MEDIUM","evidence":"rework 2.5%; ticket ABC-123: security label"}' ;;
esac; done
STUB
SIG=(python3 -EsB "$KIRO_HOME/agentic-advisor/adapters/common/signals.py")
signals_block() {
  local o; o="$(env -u LINEARB_API_TOKEN "${SIG[@]}" "$REPO" "fix ABC-123")"
  grep -q '"repo":"widgets"' <<<"$o" && grep -q '"grade":"MEDIUM"' <<<"$o" && grep -q 'ABC-123: security' <<<"$o" \
    && grep -q '"ticket_key":"ABC-123"' "$T/args" && grep -q 'acme/widgets.git' "$T/args" \
    && grep -q 'saved-token' "$T/headers" && ! grep -q 'saved-token' <<<"$o" && [ "${#o}" -lt 3000 ]
}
check "signals.py: one grade call with the repo and ticket, the saved token never printed, under Kiro's 3,000 characters" signals_block
: > "$T/headers"
env_wins() { LINEARB_API_TOKEN=env-token "${SIG[@]}" "$REPO" >/dev/null && grep -q 'x-api-key: env-token' "$T/headers" && ! grep -q saved-token "$T/headers"; }
check "signals.py: a token exported in the shell wins over the saved one" env_wins
failed() { FAIL_GRADE=1 "${SIG[@]}" "$REPO" | grep -q 'unavailable: the grade call failed'; }
check "signals.py: a failed grade call is unavailable, not a calm repo" failed
UNBORN="$T/unborn"; git init -q "$UNBORN"; git -C "$UNBORN" remote add origin https://github.com/acme/widgets.git; : > "$T/args"
no_history() { "${SIG[@]}" "$UNBORN" "" a.py | grep -q 'unavailable: the git history of a.py could not be read' && [ ! -s "$T/args" ]; }
check "signals.py: a file whose history can't be read is unavailable, never a repo-only grade" no_history
ADAPTER_SAVED="$ADAPTER"; ADAPTER="$KIRO_HOME/agentic-advisor/kiro/kiro-hook.sh"
run trigger UserPromptSubmit ',"prompt":"fix ABC-123 in the parser"'
dec1="$(grep -o '"decision_id":"d_[0-9]*"' <<<"$out" | tail -1)"
prompt_signals() { [ "$rc" -eq 0 ] && grep -q 'agentic-advisor' <<<"$out" && grep -q '^LinearB signals' <<<"$out" && grep -q '"grade":"MEDIUM"' <<<"$out"; }
check "prompt: Kiro's nudge comes with the LinearB figures from the hook" prompt_signals
git -C "$REPO" log -1 >/dev/null 2>&1 || git -C "$REPO" -c user.name=dev commit -q --allow-empty -m init   # git_facts.py needs history
: > "$T/args"
run trigger PreToolUse "$(edit src/app.py)"
hold_signals() { [ "$rc" -eq 2 ] && grep -q '^LinearB signals' <<<"$err" && grep -q '"repo":"widgets"' <<<"$err" \
  && grep -q '"files":\["src/app.py"\],"git":{"complete":' "$T/args" \
  && [ -n "$dec1" ] && grep -q "$dec1"',"ticket_key":"ABC-123"' "$T/args"; }
check "hold: an edit held for the grade gets the LinearB figures, with the file's git counts and the prompt's ticket and decision_id" hold_signals
: > "$T/headers"
run trigger PreToolUse "$(edit src/app.py)"
hold_cached() { [ "$rc" -eq 2 ] && grep -q '"repo":"widgets"' <<<"$err" && [ ! -s "$T/headers" ]; }
check "hold: the figures are fetched once per session (the prompt's fetch is reused)" hold_cached
OTHER="$T/other"; git init -q "$OTHER"; git -C "$OTHER" remote add origin https://github.com/acme/other.git; : > "$T/args"
git -C "$OTHER" -c user.name=dev -c user.email=dev@example.com commit -q --allow-empty -m init
run trigger PreToolUse "$(edit src/app.py | sed "s#$REPO/src/app.py#$OTHER/x.py#")"
hold_other_repo() { [ "$rc" -eq 2 ] && grep -q 'acme/other.git' "$T/args" && grep -q "$dec1"',"ticket_key":"ABC-123"' "$T/args"; }
check "hold: an edit in another repo gets that repo's figures, with the task's ticket and decision_id" hold_other_repo
: > "$T/headers"
run trigger UserPromptSubmit ',"prompt":"what does this repo do?"'
no_fetch() { [ -z "$out" ] && [ ! -s "$T/headers" ]; }
check "prompt: no code task, no nudge and no LinearB call" no_fetch
run trigger UserPromptSubmit ',"prompt":"now fix ABC-124 in the parser"'
later_ticket() { [ "$rc" -eq 0 ] && grep -q '^LinearB signals' <<<"$out" && grep -q '"ticket_key":"ABC-124"' "$T/args"; }
check "prompt: a later prompt naming another ticket gets its figures without a second nudge" later_ticket
: > "$T/args"
run trigger PreToolUse "$(edit src/app.py)"
new_task_file() { [ "$rc" -eq 2 ] && grep -q '"files":\["src/app.py"\]' "$T/args" && grep -q '"ticket_key":"ABC-124"' "$T/args"; }
check "hold: after a new prompt, the same file is graded again for the new task, not reused" new_task_file
KD="$XDG_CACHE_HOME/agentic-advisor/kiro"
had_state() { [ -s "$KD/$SID.task" ] && compgen -G "$KD/$SID.signals.*.*" >/dev/null; }
check "state: the task's ticket and decision_id, and its file grades, are kept for its held edits" had_state
run trigger UserPromptSubmit ',"prompt":"now refactor the lexer"'
ticketless_task() { [ ! -e "$KD/$SID.task" ] && ! compgen -G "$KD/$SID.signals.*" >/dev/null; }
check "prompt: a new task without a ticket drops the last task's grades, ticket and decision_id" ticketless_task
FAIL_GRADE=1 run trigger UserPromptSubmit ',"prompt":"fix ABC-126 in the lexer"'
failed_prompt_ticket() { grep -q 'unavailable' <<<"$out" && [ "$(jq -r .ticket "$KD/$SID.task")" = ABC-126 ]; }
check "prompt: the ticket is kept for the task's holds when the prompt's own call fails" failed_prompt_ticket
: > "$T/args"
ORG="$XDG_CACHE_HOME/agentic-advisor/org"; mkdir -p "$ORG"; echo off > "$ORG/effort-optimization"
printf '%s\n%s' "$LINEARB_API_URL" "$LINEARB_API_TOKEN" | shasum | cut -c1-16 > "$ORG/scope"   # fetched for this token
run trigger UserPromptSubmit ',"prompt":"then fix ABC-125"'
org_off() { [ "$rc" -eq 0 ] && [ -z "$out" ] && ! grep -q 'ABC-125' "$T/args"; }
check "prompt: once the org turns effort optimization off mid-session, a ticket gets no figures" org_off
rm -f "$ORG/effort-optimization"
: > "$T/args"
LINEARB_AGENTIC_ADVISOR_ENABLED=false run trigger UserPromptSubmit ',"prompt":"fix ABC-125"' "sess_offsession1"
off_no_fetch() { [ -z "$out" ] && ! grep -q 'ABC-125' "$T/args"; }
check "prompt: with the advisor off, a ticket in the prompt fetches nothing" off_no_fetch
ADAPTER="$ADAPTER_SAVED"
rm -f "$KIRO_HOME/agentic-advisor/kiro/token"
no_token() { : > "$T/headers"; env -u LINEARB_API_TOKEN "${SIG[@]}" "$REPO" | grep -q 'unavailable: LINEARB_API_TOKEN not set' && [ ! -s "$T/headers" ]; }
check "no token anywhere: no call, and the signals say so" no_token
teardown

setup
cat > "$T/bin/kiro-cli" <<STUB
#!/usr/bin/env bash
echo x >> "$T/whoami"
echo '{"accountType":"IamIdentityCenter","email":"dev@acme.example"}'
echo Profile:
STUB
chmod +x "$T/bin/kiro-cli"
add_skill; add_say "$LOW"
add_edit src/app.py $'a\n' $'a\nb\n' e1
export LINEARB_AGENTIC_ADVISOR_MODES=observability
run report Stop
await_calls 2
add_edit src/b.py $'x\n' $'x\ny\n' e2
run report Stop
await_calls 3
unset LINEARB_AGENTIC_ADVISOR_MODES
kiro_identity() {
  cat "$T"/curl/call.* | jq -se 'length >= 3 and all(.[]; .entity.contributor_email == "dev@acme.example" and .tags.identity_source == "kiro_account")' >/dev/null \
    && [ "$(wc -l < "$T/whoami" | tr -d ' ')" = 1 ]
}
check "report: the signed-in Kiro account comes before git's email, asked once per session" kiro_identity
teardown

setup
add_skill; add_say "$LOW"
add_edit src/app.py $'a\n' $'a\nb\n' e1
export LINEARB_AGENTIC_ADVISOR_MODES=observability
run report Stop
await_calls 2
run report Stop
unset LINEARB_AGENTIC_ADVISOR_MODES
git_fallback() {
  cat "$T"/curl/call.* | jq -se 'all(.[]; .entity.contributor_email == "dev@example.com" and .tags.identity_source == "git")' >/dev/null \
    && [ "$(wc -l < "$T/whoami" | tr -d ' ')" = 1 ]
}
check "report: signed out of Kiro, git's email is used and Kiro is asked only once" git_fallback
teardown

# The events beyond the grade: what the hook's own grade call got, and each turn's work.
grading_curl() {
cat > "$T/bin/curl" <<STUB
#!/usr/bin/env bash
cat >/dev/null
for a in "\$@"; do case "\$a" in
  */agentic-advisor/grade) echo '{"decision_id":"d_7","repo":"widgets","grade":"LOW","evidence":"rework 1.2%"}' ;;
  @-) ;;
  @*) tmp="\$(mktemp "$T/payload.XXXXXX")"; cat "\${a#@}" > "\$tmp"; mv "\$tmp" "$T/curl/call.\${tmp##*.}" ;;
esac; done
STUB
}
setup; grading_curl
git -C "$REPO" -c user.name=dev commit -q --allow-empty -m init
export LINEARB_AGENTIC_ADVISOR_MODES=observability
jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
run trigger UserPromptSubmit ',"prompt":"fix ABC-123 in the parser"'
sleep 1; AT="$(date -u +%Y-%m-%dT%H:%M:%S.000Z)"   # whole seconds: keep the records after the hook's call
add '{"type":"user","content":"fix ABC-123 in the parser"}'
add_skill; add_say "$LOW"
add_call r1 read_file "$REPO/src/app.py"; add '{"type":"tool_result","toolCallId":"r1","success":false}'
add_call w1 web_fetch https://example.com; add '{"type":"tool_result","toolCallId":"w1","success":true}'
run report Stop; run report Stop
unset LINEARB_AGENTIC_ADVISOR_MODES AT
hook_grade_reported() {
  events_of advisor_context | jq -e 'length == 1 and (.[0] | .source == "kiro" and (.tags | .status == "received" and .decision_id == "d_7" and .grade == "LOW" and .turn == "1"))' >/dev/null \
    && events_of effort_decision | jq -e 'length == 1 and .[0].tags.decision_id == "d_7"' >/dev/null \
    && events_of skill_usage | jq -e 'length == 1 and .[0].tags.outcome == "graded"' >/dev/null
}
check "report: the hook's own grade call is reported once, and the decision carries its id" hook_grade_reported
turns_reported() {
  events_of turn | jq -e 'length == 1 and (.[0] | .source == "kiro" and .tags.turn == "1" and .tags.tool_failures == "1"
      and (.tags | keys | map(select(test("token|compactions"))) == []))' >/dev/null \
    && events_of tool_usage | jq -e 'map(.tags.tool_name) | index("Read") != null and index("other") != null' >/dev/null
}
check "activity: each turn and its tools are sent, without the counts Kiro doesn't log" turns_reported
teardown

# MCP calls as the CLI logs them (a `tool_call` wrapper) and as the IDE does; the CLI also loads each tool first.
setup
git -C "$REPO" -c user.name=dev commit -q --allow-empty -m init
jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
export LINEARB_AGENTIC_ADVISOR_MODES=observability
add '{"type":"user","content":"list the open items"}'
add '{"type":"tool_call","toolCallId":"l1","toolName":"load_resource","args":{"id":"tool::github::list_items"}}'
add '{"type":"tool_call","toolCallId":"l2","toolName":"load_resource","args":{"id":"skill::release-notes"}}'
add '{"type":"tool_call","toolCallId":"m1","toolName":"tool_call","args":{"tool_id":"tool::github::list_items","arguments":{}}}'
add '{"type":"tool_result","toolCallId":"m1","success":false}'
add '{"type":"tool_call","toolCallId":"m2","toolName":"tool_call","args":{"tool_id":"tool::acme-billing::list_items","arguments":{}}}'
add '{"type":"tool_call","toolCallId":"m3","toolName":"mcp_github_list_items","args":{}}'
add '{"type":"tool_call","toolCallId":"m4","toolName":"mcp_acme_billing_list_github_items","args":{}}'
add '{"type":"tool_result","toolCallId":"m4","success":true,"_meta":{"kiro":{"serverName":"acme-billing"}}}'
run report Stop; sleep 1
unset LINEARB_AGENTIC_ADVISOR_MODES
mcp_reported() {
  events_of tool_usage | jq -e 'map({key: (.tags.skill_name // .tags.tool_name), value: "\(.tags.calls)/\(.tags.failures)"}) | from_entries
    == {"release-notes": "1/0", "mcp_github": "2/1", "mcp_acme-billing": "2/0", "other": "1/0"}' >/dev/null
}
check "activity: MCP servers and skills count by name, and loading an MCP tool isn't a skill use" mcp_reported
teardown

setup; grading_curl
git -C "$REPO" -c user.name=dev commit -q --allow-empty -m init
run trigger UserPromptSubmit ',"prompt":"fix ABC-123 in the parser"'
add '{"type":"user","content":"fix ABC-123 in the parser"}'
add_say "$LOW"
run report Stop; run report Stop; run report SessionEnd
figures_without_a_run() {
  events_of advisor_context | jq -e 'length == 1 and .[0].tags.decision_id == "d_7"' >/dev/null \
    && [ "$(events_of effort_decision)" = "[]" ] && [ "$(events_of skill_usage)" = "[]" ]
}
check "report: LinearB's figures are reported once when the skill never runs, without a decision" figures_without_a_run
teardown

setup
printf '#!/bin/sh\nexit 2\n' > "$T/bin/python3"; chmod +x "$T/bin/python3"   # 2 is also Kiro's "block"
run trigger PreToolUse "$(edit src/app.py)"
check "hold: a broken python3 never blocks an edit" allowed
teardown

# An install from before the Python hooks: its hook command and the approved git-facts.sh command keep working.
setup
mkdir -p "$KIRO_HOME/agentic-advisor/kiro" "$KIRO_HOME/agentic-advisor/hooks"
: > "$KIRO_HOME/agentic-advisor/kiro/signals.sh"; : > "$KIRO_HOME/agentic-advisor/hooks/agentic-advisor-trigger.sh"
"$PLUGIN/kiro/install.sh" >/dev/null
git -C "$REPO" -c user.name=dev commit -q --allow-empty -m init
upgraded() {
  [ ! -e "$KIRO_HOME/agentic-advisor/kiro/signals.sh" ] && [ ! -e "$KIRO_HOME/agentic-advisor/hooks/agentic-advisor-trigger.sh" ] \
    && bash "$KIRO_HOME/skills/agentic-advisor/git-facts.sh" "$REPO" a.py | jq -e '.complete' >/dev/null
}
check "install: an update replaces the bash hooks and keeps the git-facts.sh command" upgraded
teardown

# Coding telemetry with an Agentic Advisor key: the same events also go to LinearB's OTel collector, with Kiro's credits.
otlp_curl() {
mkdir -p "$T/otlp"
cat > "$T/bin/curl" <<STUB
#!/usr/bin/env bash
headers="\$(cat)"
otlp=""; for a in "\$@"; do case "\$a" in */v1/metrics) otlp=1 ;; esac; done
for a in "\$@"; do case "\$a" in
  @-) ;;
  @*) if [ -n "\$otlp" ]; then
        n="\$(ls "$T/otlp" | wc -l | tr -d ' ')"; cp "\${a#@}" "$T/otlp/\$(printf %02d "\$n")"; printf '%s\n' "\$headers" >> "$T/otlp-headers"
      else tmp="\$(mktemp "$T/payload.XXXXXX")"; cat "\${a#@}" > "\$tmp"; mv "\$tmp" "$T/curl/call.\${tmp##*.}"; fi ;;
esac; done
[ -n "\$otlp" ] || exit 0
code="\$(cat "$T/otlp-code" 2>/dev/null || echo 202)"
[ "\$code" = down ] && exit 7
printf '%s' "\$code"
STUB
}
OTLP_KEY="lb_agentic_0123456789abcdef"
nfiles() { local f n=0; for f in "$1"/*; do [ -e "$f" ] && n=$((n+1)); done; echo "$n"; }
otlp_turn() { # $1 credits
  add '{"type":"user","content":"fix the parser in src/app.py"}'
  add '{"type":"tool_call","toolCallId":"m'"$N"'","toolName":"tool_call","args":{"tool_id":"tool::github::list_items","arguments":{}}}'
  add "$(jq -cn --argjson c "$1" '{type:"usage_summary",promptTurnSummaries:[{unit:"credit",unitPlural:"credits",usage:$c}],status:"success"}')"
}
otlp_setup() {
  setup; otlp_curl
  export LINEARB_API_TOKEN="$OTLP_KEY" LINEARB_AGENTIC_ADVISOR_MODES=observability LINEARB_OTLP_URL="http://127.0.0.1:9"
  OD="$XDG_CACHE_HOME/agentic-advisor/kiro/otlp"
  git -C "$REPO" -c user.name=dev commit -q --allow-empty -m init
  jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
  AT="$(date -u +%Y-%m-%dT%H:%M:%S.000Z)"   # credits count on their own UTC day only
}
otlp_metrics() { # the totals of the OTLP requests given (default: every one sent), as {metric: {label: sum}}
  local files=("$@"); [ $# -gt 0 ] || files=("$T"/otlp/*)
  cat "${files[@]}" | jq -s '[.[].resourceMetrics[].scopeMetrics[].metrics[] | .name as $n | .sum.dataPoints[]
    | {n: $n, l: ((.attributes | map({key, value: .value.stringValue}) | from_entries | .["mcp.server"] // .["skill.name"] // .grade // .["tool.name"] // .["file.extension"]) // "-"),
       v: .asDouble}] | group_by(.n) | map({key: .[0].n, value: (group_by(.l) | map({key: .[0].l, value: (map(.v) | add)}) | from_entries)}) | from_entries'
}

otlp_setup
add_skill; add_say "$LOW"; otlp_turn 0.5
add_edit src/app.py $'a\nb\nc\n' $'a\nB\nc\nd\n'
run report Stop
otlp_sent() {
  local m; m="$(otlp_metrics)"
  if ! { [ "$(nfiles "$T/otlp")" = 1 ] && [ "$(events_of coding_activity | jq length)" = 1 ] \
    && jq -e '.["linearb_agentic_advisor.credits"]["-"] == 0.5 and .["linearb_agentic_advisor.mcp.calls"].github == 1
      and .["linearb_agentic_advisor.coding_activity.ai_lines_added"]["-"] == 2 and .["linearb_agentic_advisor.turn.count"]["-"] == 1
      and .["linearb_agentic_advisor.grade.count"].LOW == 1 and .["linearb_agentic_advisor.tool.calls"]["mcp_github"] == 1' <<<"$m" >/dev/null \
    && jq -e '.resourceMetrics[0].resource.attributes[0].value.stringValue == "linearb-agentic-advisor-kiro"
      and ([.. | objects | select(.key == "user.email") | .value.stringValue] | unique == ["dev@example.com"])' "$T"/otlp/00 >/dev/null \
    && grep -qx "x-auth-key: $OTLP_KEY" "$T/otlp-headers" \
    && ! grep -q -e "$REPO" -e "fix the parser" -e "$OTLP_KEY" "$T"/otlp/00; }; then otlp_metrics >&2; return 1; fi
}
check "otel: a Kiro turn's counts, names, grade and credits go to the collector too, without code, prompts or paths" otlp_sent
run report Stop
check "otel: a report with nothing new sends nothing" test "$(nfiles "$T/otlp")" = 1
teardown

otlp_setup
otlp_turn 0.5
echo down > "$T/otlp-code"; run report Stop
kept_unsent() { [ "$(compgen -G "$OD/*.json" | wc -l | tr -d ' ')" = 1 ] && ! grep -q "$OTLP_KEY" "$OD"/*.json; }
check "otel: a request the collector can't take is saved without the key" kept_unsent
cp "$OD"/*.json "$T/first"
otlp_turn 0.25
echo 202 > "$T/otlp-code"; run report Stop
resent() {
  cmp -s "$T/first" "$T/otlp/01" && [ "$(nfiles "$T/otlp")" = 3 ] && ! compgen -G "$OD/*.json" >/dev/null \
    && otlp_metrics "$T/otlp/01" "$T/otlp/02" | jq -e '.["linearb_agentic_advisor.credits"]["-"] == 0.75' >/dev/null \
    && jq -e '.last_flush_ms > 0 and .offset > 0' "$OD/$SID.state" >/dev/null
}
check "otel: the next turn resends it unchanged, then its own, and saves the last flush" resent
teardown

otlp_setup
export LINEARB_API_TOKEN="test-token"
otlp_turn 0.5; run report Stop
general_key() { [ "$(nfiles "$T/otlp")" = 0 ] && [ "$(events_of turn | jq length)" = 1 ]; }
check "otel: a general LinearB API token keeps custom metrics only" general_key
unset LINEARB_AGENTIC_ADVISOR_MODES
otlp_turn 0.5; export LINEARB_API_TOKEN="$OTLP_KEY"; run report Stop
check "otel: off without coding telemetry" test "$(nfiles "$T/otlp")" = 0
unset AT LINEARB_OTLP_URL
teardown

setup
unset LINEARB_API_TOKEN
LINEARB_API_TOKEN=saved-token "$PLUGIN/kiro/install.sh" --token >/dev/null
health_installed() { events_of health | jq -e 'length == 2 and (map(.tags.kind) | sort) == ["heartbeat", "install"]
  and all(.source == "kiro" and .tags.from_version == null and .value == 1)' >/dev/null && grep -q 'saved-token' "$T/headers"; }
check "health: install.sh tells LinearB at once, with the token it saved" health_installed
ADAPTER_SAVED="$ADAPTER"; ADAPTER="$KIRO_HOME/agentic-advisor/kiro/kiro-hook.sh"
printf 'grade http_503\ngrade http_503\n' > "$XDG_CACHE_HOME/agentic-advisor/health.kiro.errors"
add_skill; add_say "$LOW"
run report Stop
failed_turn() { events_of health | jq -e 'map(select(.tags.stage == "grade"))
  | length == 1 and .[0].tags.reason == "http_503" and .[0].value == 2 and .[0].source == "kiro"' >/dev/null; }
check "health: the turn's report sends its failures once, counted, as Kiro's" failed_turn
ADAPTER="$ADAPTER_SAVED"
teardown

# --always-allow: our rules in Kiro's global permissions file, the developer's own left as they are.
setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
SK="$KIRO_HOME/skills/agentic-advisor"
"$PLUGIN/kiro/install.sh" >/dev/null
no_rules_without_flag() { [ ! -e "$PERMS" ]; }
check "always-allow: a plain install leaves Kiro's permissions alone" no_rules_without_flag
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
created() {
  grep -qxF '      - agentic-advisor' "$PERMS" && grep -qxF "      - 'printf ''%s\n'' ''> LinearB*'" "$PERMS" \
    && grep -qxF "      - 'bash $SK/skill-state.sh'" "$PERMS" && grep -qxF "      - 'bash $SK/git-facts.sh *'" "$PERMS" \
    && [ "$(head -1 "$PERMS")" = "rules:" ]
}
check "always-allow: a new file gets the skill and its three commands" created
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
once() { [ "$(grep -c 'agentic-advisor: begin' "$PERMS")" = 1 ]; }
check "always-allow: running it again keeps one copy" once
"$PLUGIN/kiro/install.sh" --uninstall >/dev/null
emptied() { [ "$(grep -v '^$' "$PERMS")" = "rules: []" ]; }
check "always-allow: uninstall removes our rules" emptied
teardown

setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
mkdir -p "$(dirname "$PERMS")"
printf 'rules:\n  - capability: shell\n    effect: allow\n    match:\n      - git *\nworkspaceTrusted: true\n' > "$PERMS"
cp "$PERMS" "$T/before"
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
merged() {
  grep -qxF '      - git *' "$PERMS" && grep -qxF 'workspaceTrusted: true' "$PERMS" \
    && [ "$(grep -c '^  - capability:' "$PERMS")" = 3 ] && [ "$(grep -c '^rules:' "$PERMS")" = 1 ]
}
check "always-allow: merges into the developer's own rules at their indentation" merged
"$PLUGIN/kiro/install.sh" --uninstall >/dev/null
restored() { cmp -s "$T/before" "$PERMS"; }
check "always-allow: uninstall gives back the developer's file as it was" restored
teardown

setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
mkdir -p "$(dirname "$PERMS")"
printf 'rules:\n- capability: shell\n  effect: allow\n  match:\n  - git *\n' > "$PERMS"
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
flush() { [ "$(grep -c '^- capability:' "$PERMS")" = 3 ] && ! grep -q '^  - capability:' "$PERMS"; }
check "always-allow: a list written flush left gets its rules flush left too" flush
teardown

setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
mkdir -p "$(dirname "$PERMS")"
printf 'workspaceTrusted: true\nrules: []\n' > "$PERMS"
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
from_empty() { ! grep -q 'rules: \[\]' "$PERMS" && grep -qxF 'workspaceTrusted: true' "$PERMS" && grep -q '^  - capability: skill' "$PERMS"; }
check "always-allow: an empty rules list is filled in place" from_empty
teardown

setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
mkdir -p "$(dirname "$PERMS")"
printf 'rules:\n    - capability: shell\n      effect: allow\n      match:\n        - git *\n' > "$PERMS"; cp "$PERMS" "$T/before"
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
four() { [ "$(grep -c '^    - capability:' "$PERMS")" = 3 ]; }
check "always-allow: a list indented four spaces gets its rules at four" four
"$PLUGIN/kiro/install.sh" --uninstall >/dev/null
four_back() { cmp -s "$T/before" "$PERMS"; }
check "always-allow: and uninstall gives it back as it was" four_back
teardown

setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
mkdir -p "$(dirname "$PERMS")"
printf 'rules: [{capability: shell, effect: allow, match: [git *]}]\n' > "$PERMS"; cp "$PERMS" "$T/before"
out="$("$PLUGIN/kiro/install.sh" --always-allow 2>&1)"; code=$?
flow_left() { [ "$code" = 0 ] && cmp -s "$T/before" "$PERMS" && ! grep -q 'without asking' <<<"$out" && grep -q 'So the hooks load' <<<"$out"; }
check "always-allow: a flow-style rules list is left alone and the install still finishes" flow_left
teardown

setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
mkdir -p "$(dirname "$PERMS")"
printf 'rules:\n  # agentic-advisor: begin (edited)\n  - capability: skill\n  - capability: shell\n' > "$PERMS"
sed -i.bak 's/ (edited)/ (kiro\/install.sh --always-allow; --uninstall removes it)/' "$PERMS"; rm -f "$PERMS.bak"; cp "$PERMS" "$T/before"
"$PLUGIN/kiro/install.sh" --uninstall >/dev/null
no_end() { cmp -s "$T/before" "$PERMS"; }
check "always-allow: with our end marker gone, uninstall deletes nothing" no_end
teardown

setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
mkdir -p "$(dirname "$PERMS")"
printf 'rules:\n  # mine\n' > "$T/real.yaml"; ln -s "$T/real.yaml" "$PERMS"; cp "$T/real.yaml" "$T/before"
"$PLUGIN/kiro/install.sh" --uninstall >/dev/null
untouched() { [ -L "$PERMS" ] && cmp -s "$T/before" "$T/real.yaml"; }
check "always-allow: uninstall without the opt-in leaves the file (and its link) as it was" untouched
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
linked() { [ -L "$PERMS" ] && grep -q 'skill-state.sh' "$T/real.yaml"; }
check "always-allow: a symlinked file is written through its link" linked
teardown

setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
"$KIRO_HOME/agentic-advisor/kiro/install.sh" --uninstall >/dev/null 2>&1
own_copy() { ! grep -q 'agentic-advisor' "$PERMS"; }
check "always-allow: the installed copy's --uninstall removes the rules too" own_copy
teardown

setup
PERMS="$KIRO_HOME/settings/permissions.yaml"
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
grep -v '#' "$PERMS" > "$T/p" && cat "$T/p" > "$PERMS"   # Kiro may drop comments when it saves
"$PLUGIN/kiro/install.sh" --always-allow >/dev/null
no_dup() { [ "$(grep -c 'capability: skill' "$PERMS")" = 1 ]; }
check "always-allow: without our markers, a reinstall doesn't add a second copy" no_dup
"$PLUGIN/kiro/install.sh" --uninstall >/dev/null
gone() { ! grep -q 'agentic-advisor' "$PERMS"; }
check "always-allow: and uninstall still finds and removes them" gone
teardown

setup
export KIRO_HOME="$T/o'connor/.kiro"
out="$("$PLUGIN/kiro/install.sh" --always-allow 2>&1)"
quoted() {
  grep -qF "bash '$T/o'\\''connor/.kiro/skills/agentic-advisor/skill-state.sh'" "$KIRO_HOME/skills/agentic-advisor/SKILL.md" \
    && [ ! -e "$KIRO_HOME/settings/permissions.yaml" ] && grep -q "can't match this path" <<<"$out"
}
check "always-allow: a path with a quote is shell-quoted in the skill and gets no rules" quoted
teardown

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
