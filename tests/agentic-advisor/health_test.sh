#!/usr/bin/env bash
# The health events (install, heartbeat, queued errors), end to end with a stubbed curl.
exec python3 -EsB "$(dirname "$0")/health_cases.py"
