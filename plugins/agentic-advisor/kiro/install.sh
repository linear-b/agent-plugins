#!/usr/bin/env bash
# Installs Agentic Advisor for Kiro CLI (V3 engine): the skill, plus global hooks that run this
# plugin's scripts through the Kiro adapter. Run it from a checkout of this repo.
#
#   install.sh                  install or update
#   install.sh --observability  also report coding activity (lines, edits, turns) from every session
#   install.sh --uninstall      remove everything it installed
set -euo pipefail

src="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"   # this plugin's folder
kiro="${KIRO_HOME:-${HOME:?}/.kiro}"
dest="$kiro/agentic-advisor"
skill="$kiro/skills/agentic-advisor"
hooks="$kiro/hooks/agentic-advisor.json"

if [ "${1:-}" = "--uninstall" ]; then
  rm -rf "$dest" "$skill" "${XDG_CACHE_HOME:-$HOME/.cache}/agentic-advisor/kiro"   # the rebuilt session copies
  rm -f "$hooks"
  echo "Removed Agentic Advisor from $kiro."
  exit 0
fi

for cmd in jq git curl python3; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Agentic Advisor needs '$cmd' on PATH." >&2; exit 1; }
done

# The plugin's scripts, staged first so a failed copy leaves the old install in place.
mkdir -p "$kiro/skills" "$kiro/hooks"
rm -rf "$dest.new"
mkdir -p "$dest.new/.claude-plugin"
cp -R "$src/hooks" "$src/skills" "$src/kiro" "$dest.new/"
cp "$src/.claude-plugin/plugin.json" "$dest.new/.claude-plugin/"   # the reporter reads the version from it
# Kiro doesn't read Claude Code's managed settings, so the observability mode is saved with the scripts.
# An update without the flag keeps the mode it was installed with.
if [ "${1:-}" = "--observability" ]; then echo observability > "$dest.new/kiro/modes"
elif [ -f "$dest/kiro/modes" ]; then cp "$dest/kiro/modes" "$dest.new/kiro/modes"; fi
rm -rf "$dest"
mv "$dest.new" "$dest"

rm -rf "$skill"
cp -R "$dest/skills/agentic-advisor" "$skill"

# Global hooks (V3). PreToolUse matches every tool: the adapter drops the ones that don't matter.
run="$(printf '%q' "$dest/kiro/kiro-hook.sh")"   # Kiro runs the command through a shell
jq -n --arg t "$run trigger" --arg r "$run report" '{version: "v1", hooks: [
  {name: "agentic-advisor-prompt", trigger: "UserPromptSubmit", action: {type: "command", command: $t}, timeout: 10},
  {name: "agentic-advisor-hold", trigger: "PreToolUse", matcher: "*", action: {type: "command", command: $t}, timeout: 10},
  {name: "agentic-advisor-report", trigger: "Stop", action: {type: "command", command: $r}, timeout: 30},
  {name: "agentic-advisor-report-end", trigger: "SessionEnd", action: {type: "command", command: $r}, timeout: 30}
]}' > "$hooks.new"
mv "$hooks.new" "$hooks"

version="$(jq -r '.version // "?"' "$dest/.claude-plugin/plugin.json")"
echo "Installed Agentic Advisor $version for Kiro CLI in $kiro."
[ -f "$dest/kiro/modes" ] && echo "Coding observability is on."
[ -n "${LINEARB_API_TOKEN:-}" ] || echo "Next: export LINEARB_API_TOKEN in the shell you start kiro-cli from."
echo "Start Kiro with the V3 engine (kiro-cli --v3) so the hooks load."
