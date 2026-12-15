#!/usr/bin/env bash
# The report and activity hooks' events, end to end with a stubbed curl.
exec python3 -EsB "$(dirname "$0")/report_cases.py"
