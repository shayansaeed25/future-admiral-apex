#!/usr/bin/env bash
# Offline preview with synthetic data (isolated state, your real journal is never touched).
exec "$(dirname "$0")/start_terminal.sh" --demo-data "$@"
