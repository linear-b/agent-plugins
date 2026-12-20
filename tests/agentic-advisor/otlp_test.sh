#!/usr/bin/env bash
# The Kiro OTLP sender's unit cases, with a stubbed curl.
exec python3 -EsB "$(dirname "$0")/otlp_cases.py"
