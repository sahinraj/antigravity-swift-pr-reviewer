#!/usr/bin/env bash
set -euo pipefail

# Headless runner for macOS launchd (no desktop Antigravity App required).
# config.env is parsed as data by watch_prs.py and helper scripts; do not source it here.
PLUGIN_DIR="${HOME}/.gemini/config/plugins/swift-pr-reviewer"

exec python3 "$PLUGIN_DIR/sidecars/pr-watcher/watch_prs.py" --mode headless "$@"
