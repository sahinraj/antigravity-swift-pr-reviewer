#!/usr/bin/env bash
set -euo pipefail

# Headless runner for macOS launchd (no desktop Antigravity App required).
CONFIG_ENV="${HOME}/.config/swift-pr-reviewer/config.env"
PLUGIN_DIR="${HOME}/.gemini/config/plugins/swift-pr-reviewer"

if [ -f "$CONFIG_ENV" ]; then
  set -a
  # shellcheck source=/dev/null
  source "$CONFIG_ENV"
  set +a
fi

exec python3 "$PLUGIN_DIR/sidecars/pr-watcher/watch_prs.py" --mode headless "$@"
