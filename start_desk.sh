#!/usr/bin/env bash
# Terminal + Auto Paper Desk (paper money). Use `python3 -m unified desk run` for a headless loop.
exec "$(dirname "$0")/start_terminal.sh" --desk "$@"
