#!/usr/bin/env bash
# The org settings: which value wins, the saved copy and its refresh, with a stubbed curl.
exec python3 -EsB "$(dirname "$0")/org_settings_cases.py"
