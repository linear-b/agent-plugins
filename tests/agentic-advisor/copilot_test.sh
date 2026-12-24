#!/usr/bin/env bash
# The GitHub Copilot adapter: hook payloads and session files as Copilot CLI writes them, with a stubbed curl.
exec python3 -EsB "$(dirname "$0")/copilot_cases.py"
