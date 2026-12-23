#!/usr/bin/env bash
# Saves the LinearB key where the Copilot hooks read it, for an editor that doesn't get your shell's variables.
#   save-key.sh            $LINEARB_API_TOKEN, else asked for; keeps $LINEARB_API_URL with it when set
#   save-key.sh --remove   delete the saved key and what the Copilot hooks keep on this machine
set -euo pipefail

file="${HOME:?}/.config/linearb/agentic-advisor.env"
case "${1:-}" in
  "") ;;
  --remove)
    cache="${XDG_CACHE_HOME:-$HOME/.cache}/agentic-advisor"
    rm -rf "$file" "$cache/copilot" "$cache"/health.copilot.*
    echo "Removed the saved LinearB key."
    exit 0 ;;
  *) echo "Unknown option (use no option, or --remove)" >&2; exit 1 ;;   # never echo it: may be a token
esac

# From the environment or a hidden prompt, never the command line (process lists, history).
token="${LINEARB_API_TOKEN:-}"
if [ -z "$token" ] && { : </dev/tty; } 2>/dev/null; then
  printf 'LinearB API key: ' >/dev/tty; IFS= read -rs token </dev/tty || true; printf '\n' >/dev/tty
fi
[ -n "$token" ] || { echo "Set LINEARB_API_TOKEN or run it in a terminal to type the key." >&2; exit 1; }

umask 077
mkdir -p "$(dirname "$file")"
{ # other settings in the file stay
  [ ! -f "$file" ] || grep -v -e '^LINEARB_API_TOKEN=' ${LINEARB_API_URL:+-e '^LINEARB_API_URL='} "$file" || true
  printf 'LINEARB_API_TOKEN=%s\n' "$token"
  [ -z "${LINEARB_API_URL:-}" ] || printf 'LINEARB_API_URL=%s\n' "$LINEARB_API_URL"
} > "$file.new"
mv "$file.new" "$file"
echo "Saved the LinearB key for Copilot in $file. Start a new Copilot session to use it."
[ ! -e /etc/linearb/agentic-advisor.env ] || echo "Your company's key in /etc/linearb/agentic-advisor.env wins over it: ask your admin to change that one."
