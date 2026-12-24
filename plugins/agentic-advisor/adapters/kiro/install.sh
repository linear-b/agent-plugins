#!/usr/bin/env bash
# Installs Agentic Advisor for Kiro CLI (V3 engine) and the Kiro IDE: the skill, plus global hooks that run this
# plugin's scripts through the Kiro adapter. Run it from a checkout of this repo.
#
#   install.sh                  install or update
#   install.sh --observability  also report coding activity (lines, edits, turns) from every session
#   install.sh --token          save the LinearB API token for Kiro: $LINEARB_API_TOKEN, else asked for
#   install.sh --always-allow   let the skill's own commands run without asking (rules in ~/.kiro/settings/permissions.yaml)
#   install.sh --uninstall      remove everything it installed
# Flags combine, e.g. `install.sh --observability --token`.
set -euo pipefail

src="$(cd -P "$(dirname "${BASH_SOURCE[0]:-$0}")/../.." && pwd)"   # this plugin's folder
kiro="${KIRO_HOME:-${HOME:?}/.kiro}"
dest="$kiro/agentic-advisor"
skill="$kiro/skills/agentic-advisor"
hooks="$kiro/hooks/agentic-advisor.json"
permissions="$kiro/settings/permissions.yaml"

observability=""; save_token=""; uninstall=""; always_allow=""
for arg in "$@"; do
  case "$arg" in
    --observability) observability=1 ;;
    --token) save_token=1 ;;
    --uninstall) uninstall=1 ;;
    --always-allow) always_allow=1 ;;
    *) echo "Unknown option (use --observability, --token, --always-allow or --uninstall)" >&2; exit 1 ;;   # never echo it: may be a token
  esac
done

if [ -n "$uninstall" ]; then
  cache="${XDG_CACHE_HOME:-$HOME/.cache}/agentic-advisor"
  python3 -EsB "$src/adapters/kiro/permissions.py" remove "$permissions" \
    || echo "Couldn't remove the allow rules from $permissions; delete the agentic-advisor ones by hand." >&2   # before $dest goes: it may be $src
  rm -rf "$dest" "$skill" "$cache/kiro" "$cache"/health.kiro.*   # the rebuilt session copies, the health state
  rm -f "$hooks"
  echo "Removed LinearB Agentic Advisor from $kiro."
  exit 0
fi

for cmd in jq git curl python3; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "LinearB Agentic Advisor needs '$cmd' on PATH." >&2; exit 1; }
done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "LinearB Agentic Advisor needs Python 3.9 or newer (python3 on PATH)." >&2; exit 1; }

# The token comes from the environment or a hidden prompt, never the command line (process lists, history).
token=""
if [ -n "$save_token" ]; then
  token="${LINEARB_API_TOKEN:-}"
  if [ -z "$token" ] && { : </dev/tty; } 2>/dev/null; then   # empty answer keeps a saved token
    printf 'LinearB API token: ' >/dev/tty; IFS= read -rs token </dev/tty || true; printf '\n' >/dev/tty
  fi
  [ -n "$token" ] || [ -s "$dest/kiro/token" ] || { echo "--token: set LINEARB_API_TOKEN or run it in a terminal to type the token." >&2; exit 1; }
fi

# The plugin's scripts, staged first so a failed copy leaves the old install in place.
mkdir -p "$kiro/skills" "$kiro/hooks"
rm -rf "$dest.new"
mkdir -p "$dest.new/.claude-plugin" "$dest.new/adapters"
cp -R "$src/hooks" "$src/skills" "$dest.new/"
cp -R "$src/adapters/common" "$src/adapters/kiro" "$dest.new/adapters/"
ln -s adapters/kiro "$dest.new/kiro"   # the path Kiro's hooks, the token and older versions use: never changes
cp "$src/.claude-plugin/plugin.json" "$dest.new/.claude-plugin/"   # the reporter reads the version from it
# Kiro doesn't read Claude Code's managed settings, so the observability mode is saved with the scripts.
# An update without the flag keeps the mode it was installed with.
if [ -n "$observability" ]; then echo observability > "$dest.new/kiro/modes"
elif [ -f "$dest/kiro/modes" ]; then cp "$dest/kiro/modes" "$dest.new/kiro/modes"; fi
# Same for the token, which Kiro has no settings file for: private to the user, kept across updates.
if [ -n "$token" ]; then (umask 077; printf '%s\n' "$token" > "$dest.new/kiro/token")
elif [ -f "$dest/kiro/token" ]; then (umask 077; cp "$dest/kiro/token" "$dest.new/kiro/token"); fi
rm -rf "$dest"
mv "$dest.new" "$dest"

rm -rf "$skill"
# The command users already approved in Kiro runs git-facts.sh: keep that name in its copies.
cp "$dest/kiro/git-facts.sh" "$dest/kiro/skill-state.sh" "$dest/skills/agentic-advisor/"
cp -R "$dest/skills/agentic-advisor" "$skill"
# Kiro's copy of the skill takes its LinearB figures from the prompt hook (signals.py), which holds the token:
# Kiro's approve-for-me check refuses a skill that calls an API with one. Claude Code's copy is unchanged.
awk -v ins="$dest/kiro/skill-signals.md" '
  function rep(s, a, b,   i) { while ((i = index(s, a)) > 0) s = substr(s, 1, i - 1) b substr(s, i + length(a)); return s }
  /^## Access/ { while ((getline l < ins) > 0) print l; skip = 1; next }
  /^## Repo Resolution/ { skip = 1; next }
  /^## Error Handling/ { exit }   # API failure cases: Signals on Kiro covers them
  /^## (Before Gathering|Effort Level)/ { skip = 0 }
  skip { next }
  { $0 = rep($0, "python3 \"<skill base directory>/git_facts.py\"", "bash \"<skill base directory>/git-facts.sh\""); $0 = rep($0, "git_facts.py", "git-facts.sh") }
  /^```bash$/ { buf = $0; inblock = 1; next }
  inblock { if ($0 ~ /rerun the grade call/) $0 = "# then grade the files from these counts as Signals on Kiro says"; buf = buf "\n" $0; if ($0 == "```") { inblock = 0; if (buf !~ /pm\/issues|agentic-advisor\/grade/) print buf }; next }
  {
    $0 = rep($0, "directly via curl with a LINEARB_API_TOKEN (no MCP connector needed); degrades to MEDIUM effort when the token is missing or the API is unavailable", "from the signals the plugin'"'"'s Kiro hook adds to the context; degrades to MEDIUM effort when they are unavailable")
    $0 = rep($0, "If you sent them in the first grade call (files named in the prompt), you'"'"'re done: don'"'"'t call again. Otherwise send them now in the grade call from Signal Gathering, adding the stage-1 `decision_id` (skip the call when LinearB already failed or the token is unset):", "Then grade them as Signals on Kiro says:")
    $0 = rep($0, "The ticket key you send is graded by LinearB in the same call", "The ticket named in the prompt or branch is graded by LinearB in the hook'"'"'s call")
    $0 = rep($0, "run `git-facts.sh` first and send its counts in the **one** grade call", "run `git-facts.sh` first and grade its counts with the hook'"'"'s grade")
    $0 = rep($0, "send its counts in the same grade call and include", "grade its counts with the hook'"'"'s grade and include")
    $0 = rep($0, "The moment the **grade call** returns", "The moment you have the hook'"'"'s grade")
    print
  }
' "$dest/skills/agentic-advisor/SKILL.md" > "$skill/SKILL.md"
# Its scripts by absolute path, unquoted: the only form a Kiro allow rule matches (a quoted path or `x="$(…)"` never does).
python3 -EsB - "$skill/SKILL.md" "$skill" <<'PY'
import sys
path, skill = sys.argv[1], sys.argv[2]
import re
plain = re.fullmatch(r"[\w/.+@-]+", skill)  # any other path is quoted: it runs, but Kiro asks for it
run, quote = (f"bash {skill}", "") if plain else ("bash '" + skill.replace("'", "'\\''"), "'")
text = open(path).read()
for old, new in (
    ('printf \'enabled=%s org=%s effort=%s\\n\' "${LINEARB_AGENTIC_ADVISOR_ENABLED:-}" "$(cat "${XDG_CACHE_HOME:-$HOME/.cache}'
     '/agentic-advisor/org/effort-optimization" 2>/dev/null)" "${CLAUDE_EFFORT:-}"', f"{run}/skill-state.sh{quote}"),
    ('facts="$(bash "<skill base directory>/git-facts.sh" "<cwd>" <paths relative to the repo root>)"',
     f'{run}/git-facts.sh{quote} "<cwd>" <paths relative to the repo root>'),
    ("`$facts`", "its output"),
    ("Your first Bash call starts with `", "Your first shell call is this command, alone (an allow rule covers it only on its own): `"),
):
    text = text.replace(old, new)
open(path, "w").write(text)
PY
# The hook's nudge names the bundled copy: make it Kiro's too, so no copy that calls the API is left.
cp "$skill/SKILL.md" "$dest/skills/agentic-advisor/SKILL.md"

# Global hooks (V3). PreToolUse matches every tool (the IDE reads the matcher as a regex, so not "*"):
# the adapter drops the ones that don't matter.
# PostToolUse only counts shell edits, so it runs for Kiro's shell tools alone.
run="$(printf '%q' "$dest/kiro/kiro-hook.sh")"   # Kiro runs the command through a shell
jq -n --arg t "$run trigger" --arg r "$run report" '{version: "v1", hooks: [
  {name: "agentic-advisor-prompt", trigger: "UserPromptSubmit", action: {type: "command", command: $t}, timeout: 10},
  {name: "agentic-advisor-hold", trigger: "PreToolUse", matcher: ".*", action: {type: "command", command: $t}, timeout: 10},
  {name: "agentic-advisor-shell", trigger: "PostToolUse", matcher: "execute_bash", action: {type: "command", command: $t}, timeout: 10},
  {name: "agentic-advisor-shell-pwsh", trigger: "PostToolUse", matcher: "execute_pwsh", action: {type: "command", command: $t}, timeout: 10},
  {name: "agentic-advisor-shell-tool", trigger: "PostToolUse", matcher: "shell", action: {type: "command", command: $t}, timeout: 10},
  {name: "agentic-advisor-report", trigger: "Stop", action: {type: "command", command: $r}, timeout: 30},
  {name: "agentic-advisor-report-end", trigger: "SessionEnd", action: {type: "command", command: $r}, timeout: 30}
]}' > "$hooks.new"
mv "$hooks.new" "$hooks"

# Tells LinearB this machine has it (agentic_advisor.health); quiet, and never fails the install.
key="${token:-${LINEARB_API_TOKEN:-}}"
[ -n "$key" ] || key="$(cat "$dest/kiro/token" 2>/dev/null || true)"
if [ -n "$key" ]; then
  LINEARB_API_TOKEN="$key" AGENTIC_ADVISOR_SOURCE=kiro AGENTIC_ADVISOR_POST_WAIT=1 \
    LINEARB_AGENTIC_ADVISOR_MODES="${LINEARB_AGENTIC_ADVISOR_MODES:-$(cat "$dest/kiro/modes" 2>/dev/null || true)}" \
    python3 -EsB "$dest/hooks/health.py" --install </dev/null >/dev/null 2>&1 || true
fi

if [ -n "$always_allow" ]; then
  case "$skill" in
    *[!A-Za-z0-9_/.+@-]*) echo "Kiro allow rules can't match this path ($skill); Kiro will keep asking." >&2; always_allow="" ;;
    *) python3 -EsB "$dest/kiro/permissions.py" add "$permissions" "$skill" \
         || { echo "Couldn't update $permissions; the skill still works, Kiro will ask." >&2; always_allow=""; } ;;
  esac
fi

version="$(jq -r '.version // "?"' "$dest/.claude-plugin/plugin.json")"
echo "Installed LinearB Agentic Advisor $version for Kiro (CLI and IDE) in $kiro."
[ -f "$dest/kiro/modes" ] && echo "Coding observability is on."
[ -n "$token" ] && echo "LinearB API token saved."
[ -n "$always_allow" ] && echo "Kiro runs the skill and its commands without asking (rules added to $permissions)."
[ -f "$dest/kiro/token" ] || [ -n "${LINEARB_API_TOKEN:-}" ] \
  || echo "Next: run it again with --token, or export LINEARB_API_TOKEN in the shell you start Kiro from."
echo "So the hooks load: start the CLI with the V3 engine (kiro-cli --v3); in the IDE, trust the folder and reopen its window."
