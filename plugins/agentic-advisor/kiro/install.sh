#!/usr/bin/env bash
# The path our setup instructions give: the installer itself is in adapters/kiro/.
exec bash "$(dirname "${BASH_SOURCE[0]}")/../adapters/kiro/install.sh" "$@"
