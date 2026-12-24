#!/usr/bin/env bash
# Every agent end to end: install the plugin as a user does, play one coding session through the installed hooks, and
# compare with golden/<agent>.json. After a change you meant to make: UPDATE_GOLDEN=1 tests/agentic-advisor/e2e_test.sh
exec python3 -EsB "$(dirname "$0")/e2e_cases.py"
