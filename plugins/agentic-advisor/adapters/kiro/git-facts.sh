#!/usr/bin/env bash
# install.sh puts this next to Kiro's copy of the skill: its command line stays the one users already approved.
exec python3 -EsB "$(dirname "${BASH_SOURCE[0]}")/git_facts.py" "$@"
