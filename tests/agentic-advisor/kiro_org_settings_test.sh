#!/usr/bin/env bash
# Kiro and the org's saved settings, end to end: the installed hooks against a stubbed LinearB that answers the settings
# call, records custom metrics and OTLP posts, and grades. Each case is one row of the precedence: the org's saved value,
# then the shell's variable, then the mode install.sh saved, then the default (telemetry off, effort optimization on).
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PLUGIN="$ROOT/plugins/agentic-advisor"
SID="sess_0b5d1a2e-1111-2222-3333-444455556666"
KEY_A="lb_agentic_aaaa0000"
KEY_B="lb_agentic_bbbb1111"
export LINEARB_API_URL="http://127.0.0.1:9" LINEARB_OTLP_URL="http://127.0.0.1:9"   # nothing real is ever reached

pass=0; fail=0
check() {
  local name=$1; shift
  if "$@"; then pass=$((pass+1)); printf 'ok   %s\n' "$name"; else fail=$((fail+1)); printf 'FAIL %s\n' "$name"; fi
}

# A fresh Kiro home per case, installed with install.sh's flags ($@), a git repo, a session with one applied edit.
setup() {
  T="$(mktemp -d)"; N=0
  export HOME="$T/home" XDG_CACHE_HOME="$T/cache" KIRO_HOME="$T/home/.kiro"
  SESSION="$KIRO_HOME/sessions/9f8e7d6c5b4a3921/$SID/messages.jsonl"
  mkdir -p "$HOME" "$T/bin" "$T/curl" "$T/otlp" "$(dirname "$SESSION")"
  : > "$SESSION"; : > "$T/settings-calls"; : > "$T/grade-calls"
  REPO="$T/repo"
  git init -q "$REPO"
  git -C "$REPO" config user.email dev@example.com
  git -C "$REPO" config user.name dev
  git -C "$REPO" remote add origin git@github.com:acme/widgets.git
  git -C "$REPO" commit -q --allow-empty -m init
  jq -n --arg r "$REPO" '{workspacePaths: [$r]}' > "$(dirname "$SESSION")/session.json"
  stub_curl
  printf '#!/usr/bin/env bash\necho "{\\"account\\":null}"\n' > "$T/bin/kiro-cli"; chmod +x "$T/bin/kiro-cli"
  export PATH="$T/bin:$PATH"
  unset LINEARB_TELEMETRY LINEARB_AGENTIC_ADVISOR_MODES LINEARB_AGENTIC_ADVISOR_ENABLED LINEARB_BASELINE_HOLDOUT_PCT AGENTIC_ADVISOR_SOURCE
  export LINEARB_API_TOKEN="$KEY_A"
  "$PLUGIN/kiro/install.sh" "$@" >/dev/null || echo "install failed" >&2
  ADAPTER="$KIRO_HOME/agentic-advisor/kiro/kiro-hook.sh"
  ORG="$XDG_CACHE_HOME/agentic-advisor/org"
  AT="$(date -u +%Y-%m-%dT%H:%M:%S.000Z)"
}
teardown() { rm -rf "$T" 2>/dev/null || { sleep 0.5; rm -rf "$T"; }; }

# The org's answer, per key: $1 observability, $2 effort_optimization (true, false or null), $3 key (default: any).
org_says() { jq -cn --argjson o "$1" --argjson e "$2" '{observability: $o, effort_optimization: $e}' > "$T/settings-body${3:+-$3}"; }
stub_curl() {
  cat > "$T/bin/curl" <<STUB
#!/usr/bin/env bash
headers="\$(cat)"
key="\$(printf '%s\n' "\$headers" | sed -n 's/^x-[a-z]*-key: //p' | head -1)"
case "\$*" in
  */agentic-advisor/settings*)
    echo "\$key" >> "$T/settings-calls"
    [ -e "$T/settings-hang" ] && sleep 10
    code="\$(cat "$T/settings-code" 2>/dev/null || echo 200)"
    case "\$key" in lb_agentic_*) ;; *) code=403 ;; esac
    body="\$(cat "$T/settings-body-\$key" 2>/dev/null || cat "$T/settings-body" 2>/dev/null || echo '{}')"
    printf '%s\n%s' "\$body" "\$code"; exit 0 ;;
  */agentic-advisor/grade*)
    echo "\$*" >> "$T/grade-calls"
    echo '{"decision_id":"d_1","repo":"widgets","grade":"MEDIUM","evidence":"rework 6.5%"}'; exit 0 ;;
esac
for a in "\$@"; do case "\$a" in
  @-) ;;
  @*) case "\$*" in
        */v1/metrics*) cp "\${a#@}" "\$(mktemp "$T/otlp/post.XXXXXX")" ;;
        *) tmp="\$(mktemp "$T/payload.XXXXXX")"; cat "\${a#@}" > "\$tmp"; mv "\$tmp" "$T/curl/call.\${tmp##*.}" ;;
      esac ;;
esac; done
case "\$*" in */v1/metrics*) printf 202 ;; *) printf '\n200' ;; esac
STUB
  chmod +x "$T/bin/curl"
}

# Kiro session records, as Kiro V3 writes them.
add() { N=$((N+1)); printf '{"id":"%s","timestamp":"%s","payload":%s}\n' "$RANDOM" "${AT:-2026-01-01T00:00:00Z}" "$1" >> "$SESSION"; }
add_turn() { # a prompt, one applied edit of src/app.py ($1 its new text), Kiro's credits
  local id="e$N" snaps="$KIRO_HOME/sessions/9f8e7d6c5b4a3921/$SID/snapshots"
  local before; before="$(cat "$REPO/src/app.py" 2>/dev/null || printf 'a\nb\n')"
  add '{"type":"user","content":"fix the parser in src/app.py"}'
  mkdir -p "$snaps/b$id/src" "$snaps/a$id/src" "$REPO/src"
  printf '%s' "$before" > "$snaps/b$id/src/app.py"; printf '%s' "$1" > "$snaps/a$id/src/app.py"; printf '%s' "$1" > "$REPO/src/app.py"
  add "$(jq -cn --arg id "$id" --arg p "$REPO/src/app.py" '{type:"tool_call",toolCallId:$id,toolName:"str_replace",args:{path:$p,oldStr:"x",newStr:"y"}}')"
  add "$(jq -cn --arg id "$id" --arg p "$REPO/src/app.py" --arg sid "$SID" '{type:"tool_result",toolCallId:$id,success:true,kind:"edit",filePath:$p,
    _meta:{kiro:{checkpoint:{original:"kiro-snapshot-v2://\($sid):b\($id)/?originalPath%3Dsrc/app.py",modified:"kiro-snapshot-v2://\($sid):a\($id)/?originalPath%3Dsrc/app.py"}}}}')"
  add '{"type":"usage_summary","promptTurnSummaries":[{"unit":"credit","unitPlural":"credits","usage":0.5}],"status":"success"}'
}
add_verdict() {
  add '{"type":"tool_call","toolCallId":"t1","toolName":"load_resource","args":{"id":"skill::agentic-advisor"}}'
  add "$(jq -cn --arg t '> LinearB: widgets — Kept effort (medium; rework 6.5%) — focused diff.' '{type:"assistant",operationType:"Say",content:$t}')"
}
payload() { printf '{"hook_event_name":"%s","session_id":"%s","cwd":"%s"%s}' "$1" "$SID" "$REPO" "${2:-}"; }
run() { out="$(payload "$2" "${3:-}" | "$ADAPTER" "$1" 2>"$T/err")"; rc=$?; }
stop() { local start=$SECONDS; run report Stop; took=$((SECONDS - start)); }
stale() { touch -t 202001010000 "$ORG/checked"; }   # the copy is due for a refresh

activity() { cat "$T"/curl/call.* 2>/dev/null | jq -s 'map(select(.metric_name == "agentic_advisor.coding_activity")) | length'; }
decisions() { cat "$T"/curl/call.* 2>/dev/null | jq -s 'map(select(.metric_name == "agentic_advisor.effort_decision")) | length'; }
otlp_posts() { find "$T/otlp" -type f | wc -l | tr -d ' '; }
settings_calls() { wc -l < "$T/settings-calls" | tr -d ' '; }
saved() { cat "$ORG/$1" 2>/dev/null || echo none; }
# What one Stop with a new edit sent, into $got: "<custom activity events> <OTLP posts>", counted from what was there before.
telemetry() {
  local a0 o0; a0="$(activity)"; o0="$(otlp_posts)"
  add_turn "$(printf 'a\nb\n%s\n' "$RANDOM")"; stop
  got="$(( $(activity) - a0 )) $(( $(otlp_posts) - o0 ))"
}
sends() { [ "$rc" -eq 0 ] && [ "$got" = "$1" ]; }
nudged() { [ "$rc" -eq 0 ] && grep -q "agentic-advisor" <<<"$out"; }
prompt() { run trigger UserPromptSubmit ',"prompt":"fix ABC-123 in the parser"'; }

# ---------------------------------------------------------------- coding telemetry: which value wins

setup; org_says null null
telemetry; check "telemetry: nobody chose and nothing set -> off (the default)" sends "0 0"
teardown

setup; org_says null null; export LINEARB_AGENTIC_ADVISOR_MODES=observability
telemetry; check "telemetry: org hasn't chosen, the shell's MODES=observability -> custom metrics and OTLP" sends "1 1"
teardown

setup --observability; org_says null null
telemetry; check "telemetry: org hasn't chosen, install.sh --observability's saved mode -> on" sends "1 1"
teardown

setup; org_says null null; export LINEARB_AGENTIC_ADVISOR_MODES=all LINEARB_AGENTIC_ADVISOR_ENABLED=false
telemetry; check "telemetry: org hasn't chosen, MODES=all but ENABLED=false -> off, as before" sends "0 0"
teardown

setup; org_says true null
telemetry; check "telemetry: org saved on, nothing set on the machine -> on (AC1)" sends "1 1"
teardown

setup; org_says true null; export LINEARB_AGENTIC_ADVISOR_ENABLED=false
telemetry; check "telemetry: org saved on beats the personal ENABLED=false" sends "1 1"
teardown

setup --observability; org_says false null; export LINEARB_AGENTIC_ADVISOR_MODES=all
telemetry; check "telemetry: org saved off beats MODES=all and the saved --observability mode (AC2)" sends "0 0"
teardown

setup; org_says true null; export LINEARB_TELEMETRY=0
telemetry; check "telemetry: LINEARB_TELEMETRY=0 still stops all reporting, whatever the org saved" sends "0 0"
teardown

setup; org_says true null; export LINEARB_AGENTIC_ADVISOR_MODES=observability LINEARB_API_TOKEN=a-general-api-token
telemetry
general_key() { sends "1 0" && [ "$(saved observability)" = none ]; }
check "telemetry: a general API token can't read the org settings (403): the variable decides, custom metrics only" general_key
teardown

# ---------------------------------------------------------------- the saved copy: refresh, change, failure

setup; org_says true null
telemetry; first="$got"
org_says false null; telemetry; still="$got"
stale; telemetry
flips() { [ "$first" = "1 1" ] && [ "$still" = "1 1" ] && sends "0 0" && [ "$(settings_calls)" = 2 ]; }
check "refresh: a fresh copy isn't fetched again; once 3h old, the same Stop fetches and follows the new choice" flips
teardown

setup; org_says true null; export LINEARB_AGENTIC_ADVISOR_MODES=observability
telemetry; org_says null null; stale; telemetry
not_chosen() { sends "1 1" && [ "$(saved observability)" = none ]; }
check "refresh: null from the org means not chosen: the copy goes and the machine's variable decides again" not_chosen
teardown

setup; org_says true null
telemetry; echo 500 > "$T/settings-code"; stale; telemetry
kept() { sends "1 1" && [ "$(saved observability)" = on ] && [ "$(settings_calls)" = 2 ]; }
check "failure: the endpoint fails (500): the last saved value is kept (AC6)" kept
telemetry
check "failure: a failed refresh isn't retried on every Stop" test "$(settings_calls)" = 2
teardown

setup; org_says true null
telemetry; touch "$T/settings-hang"; stale; telemetry
bounded() { sends "1 1" && [ "$took" -le 6 ] && [ "$(saved observability)" = on ]; }
check "failure: a hung endpoint costs the Stop hook ~2.5s at most, and the copy is kept" bounded
teardown

setup; echo 503 > "$T/settings-code"; export LINEARB_AGENTIC_ADVISOR_MODES=observability
telemetry
no_copy() { sends "1 1" && [ "$(saved observability)" = none ]; }
check "failure: no copy yet and the endpoint down -> the machine behaves as before" no_copy
teardown

setup --observability --token; org_says true false; unset LINEARB_API_TOKEN
telemetry
saved_token() { sends "1 1" && [ "$(saved observability)" = on ] && [ "$(head -1 "$T/settings-calls")" = "$KEY_A" ]; }
check "token: the key install.sh --token saved fetches the settings when the shell has none" saved_token
prompt
check "token: and the prompt hook, which gets no token from Kiro, still reads that copy (org says off -> no nudge)" test -z "$out"
teardown

setup; org_says false false "$KEY_A"; org_says true true "$KEY_B"; export LINEARB_AGENTIC_ADVISOR_MODES=observability
telemetry; first="$got"
export LINEARB_API_TOKEN="$KEY_B"; prompt
switched_now() { [ "$first" = "0 0" ] && [ "$(saved observability)" = on ] && [ "$(tail -1 "$T/settings-calls")" = "$KEY_B" ] && nudged; }
check "token switch: the next prompt drops the other org's copy and fetches the new org's settings with its own key" switched_now
telemetry
check "token switch: that same turn already follows the new org's settings" sends "1 1"
teardown

# ---------------------------------------------------------------- effort optimization: which value wins

effort_case() { # $1 org's effort_optimization, $2 ENABLED ("" = unset), $3 want nudge+decision (yes/no), $4 name
  setup; org_says null "$1"
  [ -n "$2" ] && export LINEARB_AGENTIC_ADVISOR_ENABLED="$2"
  stop   # the first Stop fetches the org's settings
  prompt; local n=0; nudged && n=1
  local graded; graded="$(wc -l < "$T/grade-calls" | tr -d ' ')"
  add_verdict; stop
  local d; d="$(decisions)"
  if [ "$3" = yes ]; then check "$4" test "$n $graded $d" = "1 1 1"; else check "$4" test "$n $graded $d" = "0 0 0"; fi
  teardown
}
effort_case null "" yes "effort: nobody chose -> on (the default): nudge, LinearB figures, decision reported"
effort_case null false no "effort: org hasn't chosen, ENABLED=false -> off, as before"
effort_case true false yes "effort: org saved on beats the personal ENABLED=false"
effort_case false "" no "effort: org saved off -> no nudge, no LinearB call, no decision reported"
effort_case false 1 no "effort: org saved off beats ENABLED=1"

setup; org_says true true; stop; prompt; first_nudge="$out"
org_says true false; stale; stop
run trigger UserPromptSubmit ',"prompt":"now fix ABC-124"'
mid_session() { grep -q "agentic-advisor" <<<"$first_nudge" && [ -z "$out" ] && ! grep -q ABC-124 "$T/grade-calls"; }
check "effort: turned off mid-session, a later ticket prompt gets no LinearB figures" mid_session
teardown

setup; org_says false true; export LINEARB_AGENTIC_ADVISOR_MODES=observability
stop; telemetry
independent() { sends "0 0" && [ "$(saved effort-optimization)" = on ]; }
check "settings are independent: telemetry off, effort optimization on" independent
teardown

# ---------------------------------------------------------------- shell edits (counted around the command)

shell_case() { # $1 org's observability, $2 MODES, $3 want counted (yes/no), $4 name, $5 "first" = no Stop before it
  setup; org_says "$1" null; [ -n "$2" ] && export LINEARB_AGENTIC_ADVISOR_MODES="$2"
  mkdir -p "$REPO/src"; printf 'a\nb\n' > "$REPO/src/app.py"; git -C "$REPO" add src; git -C "$REPO" commit -q -m base
  if [ "${5:-}" = first ]; then prompt; else stop; fi
  local cmd='printf "x\ny\n" >> src/app.py' p
  p="$(jq -cn --arg c "$cmd" '{tool_name: "execute_bash", tool_input: {command: $c}} | tojson | .[1:-1] | ",\(.)"' -r)"
  run trigger PreToolUse "$p"; (cd "$REPO" && eval "$cmd"); run trigger PostToolUse "$p"
  add "$(jq -cn --arg c "$cmd" '{type:"tool_call",toolCallId:"s1",toolName:"execute_bash",args:{command:$c}}')"
  add '{"type":"tool_result","toolCallId":"s1","success":true}'
  stop
  local lines; lines="$(cat "$T"/curl/call.* 2>/dev/null | jq -rs 'map(select(.metric_name == "agentic_advisor.coding_activity"))[-1].tags.shell_lines_added // "none"')"
  if [ "$3" = yes ]; then check "$4" test "$lines" = 2; else check "$4" test "$lines" = none; fi
  teardown
}
shell_case true "" yes "shell edits: org saved telemetry on -> a shell command's lines are counted"
shell_case false observability no "shell edits: org saved telemetry off beats MODES -> nothing counted or sent"
shell_case true "" yes "shell edits: the first turn after install counts them (the prompt fetches the settings)" first

echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
