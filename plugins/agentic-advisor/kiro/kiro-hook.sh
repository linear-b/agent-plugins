#!/usr/bin/env bash
# Kiro CLI (V3) adapter: runs this plugin's Claude Code hook scripts, unchanged, on Kiro hook events.
# Kiro passes no transcript, so kiro_transcript.py rebuilds a Claude-shaped one from the Kiro session;
# this renames Kiro's tools to Claude's and turns the script's answer into Kiro's (stdout = context, exit 2 = block).
#
# Usage (from ~/.kiro/hooks/agentic-advisor.json): kiro-hook.sh trigger|report
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || exit 0
case "${1:-}" in
  trigger) target="$here/../hooks/agentic-advisor-trigger.sh" ;;
  report)  target="$here/../hooks/agentic-advisor-report.sh" ;;
  *) exit 0 ;;
esac
command -v jq >/dev/null 2>&1 || exit 0
input="$(cat)"

# Kiro tool name -> the Claude one the scripts check; "" = a tool they ignore. Same map as kiro_transcript.py.
CTOOL='def ctool: if . == "read_file" or . == "fs_read" then "Read"
  elif . == "grep_search" or . == "grep" then "Grep"
  elif . == "file_search" or . == "glob" or . == "list_directory" then "Glob"
  elif . == "execute_bash" or . == "execute_pwsh" or . == "shell" then "Bash"
  elif . == "str_replace" or . == "fs_append" then "Edit"
  elif . == "fs_write" or . == "write_file" then "Write"
  elif . == "invoke_sub_agent" or . == "use_subagent" or . == "subagent" then "Agent"
  elif . == "load_resource" or . == "disclose_context" then "Skill"
  else "" end;'

event="$(jq -r '.hook_event_name // empty' <<<"$input" 2>/dev/null)"
tool="$(jq -r "$CTOOL"' .tool_name // "" | ctool' <<<"$input" 2>/dev/null)"
# Tools the trigger never acts on: skip before reading the session.
[ "$event" = "PreToolUse" ] && [ -z "$tool" ] && exit 0

# The Kiro session this event belongs to (sessions/<workspace hash>/<session id>/messages.jsonl).
transcript=""; out=""
sid="$(jq -r '.session_id // empty' <<<"$input" 2>/dev/null)"
case "$sid" in sess_*[!A-Za-z0-9_-]*|"") sid="" ;; sess_*) ;; *) sid="" ;; esac
src=""
if [ -n "$sid" ]; then
  for f in "${KIRO_HOME:-${HOME:-}/.kiro}"/sessions/*/"$sid"/messages.jsonl; do [ -f "$f" ] && { src="$f"; break; }; done
fi

# Rebuild it as a Claude transcript in the scripts' private state folder. The report also needs each
# edit's line diff (coding activity), so it gets its own fuller copy.
dir="${XDG_CACHE_HOME:-${HOME:-}/.cache}/agentic-advisor/kiro"
# Private like log.sh: owned real folders made 0700, and never write through a planted link or file.
safe_dir() { [ ! -L "$1" ] && [ -d "$1" ] && [ -O "$1" ] && chmod 700 "$1" 2>/dev/null; }
safe_file() { [ ! -L "$1" ] && { [ ! -e "$1" ] || { [ -f "$1" ] && [ -O "$1" ]; }; }; }
if [ -n "$src" ] && command -v python3 >/dev/null 2>&1 && (umask 077; mkdir -p "$dir") 2>/dev/null \
   && safe_dir "$(dirname "$dir")" && safe_dir "$dir"; then
  if [ "$1" = "report" ]; then out="$dir/$sid.full.jsonl"; extra=--patches; else out="$dir/$sid.jsonl"; extra=""; fi
  safe_file "$out" && safe_file "$out.lock" && safe_file "$out.state" || out=""
fi
# Kiro logs no diff for a shell command's edits: coding activity counts them around the command, if it's on.
# Kiro doesn't read Claude Code's managed settings: install.sh --observability saves the mode here.
shs="$dir/$sid.shell"
[ -n "${LINEARB_AGENTIC_ADVISOR_MODES:-}" ] || LINEARB_AGENTIC_ADVISOR_MODES="$(cat "$here/modes" 2>/dev/null)"
shell_edits() { # $1 = mark|settle
  case ",$(printf '%s' "$LINEARB_AGENTIC_ADVISOR_MODES" | tr '[:upper:]' '[:lower:]' | tr -d ' ')," in *,observability,*|*,all,*) ;; *) return 0 ;; esac
  # The report's off switches: nothing to count for a report that won't be sent.
  case "$(printf '%s' "${LINEARB_AGENTIC_ADVISOR_ENABLED:-1}" | tr '[:upper:]' '[:lower:]')" in 0|false|off|no) return 0 ;; esac
  case "$(printf '%s' "${LINEARB_TELEMETRY:-1}" | tr '[:upper:]' '[:lower:]')" in 0|false|off|no) return 0 ;; esac
  [ -n "$out" ] && safe_file "$shs.pending" && safe_file "$shs.off" && [ ! -L "$shs.d" ] || return 0
  python3 -I "$here/shell_edits.py" "$1" "$shs" <<<"$input" >/dev/null 2>&1
}
if [ "$event" = "PostToolUse" ]; then [ "$tool" != "Bash" ] || shell_edits settle; exit 0; fi
if [ -n "$out" ]; then
  # shellcheck disable=SC2086  # $extra is one flag or nothing
  (umask 077; python3 -I "$here/kiro_transcript.py" "$src" "$out" $extra) 2>/dev/null && transcript="$out"
fi

# The payload the scripts expect: Claude tool names, file_path, and the rebuilt transcript.
payload="$(jq -c --arg t "$tool" --arg tp "$transcript" '
  (if $tp != "" then .transcript_path = $tp else . end)
  | if $t != "" then .tool_name = $t
      | .tool_input = ((.tool_input // {}) as $i | $i + (if ($i.path // null) != null then {file_path: $i.path} else {} end))
    else . end' <<<"$input" 2>/dev/null)" || exit 0

if [ "$1" = "report" ]; then
  # The token from install.sh --token; one exported in the shell still wins.
  [ -n "${LINEARB_API_TOKEN:-}" ] || LINEARB_API_TOKEN="$(cat "$here/token" 2>/dev/null)"
  # The signed-in Kiro account (IAM Identity Center or Builder ID): the reports' email, ahead of git's.
  # kiro-cli takes ~1s, so it's asked once per session (a miss is remembered too), and only if a report can go out.
  email=""; ef="$dir/$sid.email"
  if [ -n "$out" ] && [ -n "$LINEARB_API_TOKEN" ] && safe_file "$ef"; then
    if [ -e "$ef" ]; then email="$(cat "$ef" 2>/dev/null)"
    elif command -v kiro-cli >/dev/null 2>&1; then
      email="$(kiro-cli whoami --format json 2>/dev/null | head -1 | jq -r '.email // empty' 2>/dev/null)"
      case "$email" in *@*) ;; *) email="" ;; esac
      (umask 077; printf '%s' "$email" > "$ef")
    fi
  fi
  # Kiro kills what a hook leaves running once Kiro exits: send the reports before returning.
  export LINEARB_AGENTIC_ADVISOR_MODES LINEARB_API_TOKEN AGENTIC_ADVISOR_SOURCE=kiro AGENTIC_ADVISOR_ACCOUNT_EMAIL="$email" AGENTIC_ADVISOR_POST_WAIT=1
  bash "$target" <<<"$payload" >/dev/null 2>&1
  bash "$here/../hooks/agentic-advisor-activity.sh" <<<"$payload" >/dev/null 2>&1
  # The rebuilt copies hold prompts and code: drop them when the session ends, and any left behind after a week.
  if [ "$event" = "SessionEnd" ] && [ -n "$sid" ]; then rm -rf "$shs.d"; rm -f "$dir/$sid".*; fi
  find "$dir" -mindepth 1 \( -type f -o -type d -empty \) -mtime +7 -delete 2>/dev/null
  exit 0
fi

# The LinearB figures for this repo: the hook holds the token, never the model. A prompt fetches them
# (its ticket may differ) and saves them for this session's holds; a held edit also sends its file's git counts.
signals() { # $1 = fetch|cached, $2 = prompt
  local cwd sf fp at r rel="" tk="" dec=""; cwd="$(jq -r '.cwd // "."' <<<"$input" 2>/dev/null)"; at="$cwd"
  # A held edit is graded for the edited file's repo, which may not be the session's.
  fp="$(jq -r '.tool_input.file_path // empty' <<<"$payload" 2>/dev/null)"
  if [ -n "$fp" ]; then
    case "$fp" in /*) ;; *) fp="$cwd/$fp" ;; esac
    at="$(dirname "$fp")"
    while [ ! -d "$at" ] && [ "$at" != / ] && [ "$at" != . ]; do at="$(dirname "$at")"; done   # a new file's folder may not exist yet
  fi
  r="$(git -C "$at" rev-parse --show-toplevel 2>/dev/null)" && cwd="$r"
  sf="$dir/$sid.signals.$(printf '%s' "$cwd" | cksum | cut -d' ' -f1)"
  # A held edit's file is graded too, from its local git counts; saved per file, so a repeated hold reuses it.
  # git gives the path inside the repo, so a symlinked folder (macOS /var) still matches
  if [ -n "$fp" ] && [ -n "$r" ] && [ "${fp#"$at"/}" != "$fp" ]; then
    rel="$(git -C "$at" rev-parse --show-prefix 2>/dev/null)${fp#"$at"/}"
    sf="$sf.$(printf '%s' "$rel" | cksum | cut -d' ' -f1)"
  fi
  if [ "$1" = cached ] && [ -n "$out" ] && safe_file "$sf" && [ -s "$sf" ]; then cat "$sf"; return; fi
  [ -z "$out" ] || ! safe_file "$dir/$sid.nudged" || (umask 077; : > "$dir/$sid.nudged")
  # A hold's call keeps the current task's ticket and decision_id, in any repo
  if [ -n "$out" ] && safe_file "$task" && [ -s "$task" ]; then
    tk="$(jq -r '.ticket // empty' "$task" 2>/dev/null)"; dec="$(jq -r '.decision_id // empty' "$task" 2>/dev/null)"
  fi
  bash "$here/signals.sh" "$cwd" "${2:-}" "$rel" "$tk" "$dec" 2>/dev/null | { if [ -n "$out" ] && safe_file "$sf"; then (umask 077; tee "$sf"); else cat; fi; }
  # The prompt's figures name the task for its holds; without them its own ticket still stands
  if [ "$1" = fetch ] && [ -n "$out" ] && safe_file "$sf" && safe_file "$task"; then
    tk="$(tail -1 "$sf" | jq -c 'select(type == "object") | {ticket, decision_id}' 2>/dev/null)"
    [ -z "$tk" ] || (umask 077; printf '%s\n' "$tk" > "$task")
  fi
}
task="$dir/$sid.task"
res="$(bash "$target" <<<"$payload" 2>/dev/null)"
# A hold becomes Kiro's block: the reason goes to the model on stderr.
reason="$(jq -r 'select(.hookSpecificOutput.permissionDecision? == "deny") | .hookSpecificOutput.permissionDecisionReason // empty' <<<"$res" 2>/dev/null)"
if [ -n "$reason" ]; then
  printf '%s\n' "$reason" >&2
  # A hold that comes before any prompt nudge (no code-task words) still gets the figures to grade from.
  printf '\n' >&2; signals cached >&2
  exit 2
fi
# Kiro adds a prompt hook's stdout to the model's context; its other hooks have no context channel.
if [ "$event" = "UserPromptSubmit" ]; then
  ctx="$(jq -r '.hookSpecificOutput.additionalContext // empty' <<<"$res" 2>/dev/null)"
  prompt="$(jq -r '.prompt // empty' <<<"$input")"
  # Every prompt is a new task: no grade, ticket or decision_id carries over from the last one
  if [ -n "$out" ]; then
    rm -f "$task" "$dir/$sid".signals.*
    tk="$(grep -oE '[A-Z][A-Z0-9]+-[0-9]+' <<<"$prompt" | head -1)"
    [ -z "$tk" ] || (umask 077; printf '{"ticket":"%s"}\n' "$tk" > "$task")
  fi
  # The nudge comes once per session; a later prompt naming a ticket still gets that ticket's figures,
  # but only if this session got figures before: off and baseline sessions never are.
  [ -n "$ctx" ] || { grep -qE '[A-Z][A-Z0-9]+-[0-9]+' <<<"$prompt" && [ -n "$out" ] && [ -f "$dir/$sid.nudged" ]; } || exit 0
  [ -z "$ctx" ] || printf '%s\n\n' "$ctx"
  # With the nudge, the LinearB figures themselves: the hook holds the token, so the model never does.
  signals fetch "$prompt"
fi
# Last, so a slow snapshot never costs a hold
if [ "$event" = "PreToolUse" ] && [ "$tool" = "Bash" ]; then shell_edits mark; fi
exit 0
