#!/usr/bin/env bash
set -euo pipefail

PLIST_DEST="${HOME}/Library/LaunchAgents/com.sahinraj.swift-pr-reviewer.plist"
PLUGIN_NAME="swift-pr-reviewer"
PLUGIN_DEST="${HOME}/.gemini/config/plugins/${PLUGIN_NAME}"
CONFIG_DIR="${HOME}/.config/swift-pr-reviewer"
CONFIG_ENV="${CONFIG_DIR}/config.env"
STATE_DIR="${STATE_DIR:-${HOME}/.local/state/swift-pr-reviewer}"
SIDECAR_DATA_DIR="${HOME}/.gemini/antigravity/sidecar_data/${PLUGIN_NAME}"
LOG_OUT="${HOME}/Library/Logs/swift-pr-reviewer.log"
LOG_ERR="${HOME}/Library/Logs/swift-pr-reviewer.err.log"

# Honor custom CACHE_ROOT before removing the plugin directory.
WATCHER_DIR="${PLUGIN_DEST}/sidecars/pr-watcher"
if [ ! -d "$WATCHER_DIR" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  WATCHER_DIR="${SCRIPT_DIR}/../sidecars/pr-watcher"
fi
if [ -f "${WATCHER_DIR}/notify.py" ]; then
  CACHE_ROOT="$(
    python3 - "$WATCHER_DIR" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import notify
print(Path(notify.load_setting("CACHE_ROOT", str(Path.home() / "Library" / "Caches" / "agy-pr-reviewer"))).expanduser())
PY
  )"
else
  CACHE_ROOT="${CACHE_ROOT:-${HOME}/Library/Caches/agy-pr-reviewer}"
fi

if [ -f "$PLIST_DEST" ]; then
  launchctl unload "$PLIST_DEST" 2>/dev/null || true
  rm -f "$PLIST_DEST"
  echo "Removed launchd agent: $PLIST_DEST"
fi

if command -v agy >/dev/null 2>&1; then
  agy plugin uninstall "$PLUGIN_NAME" || true
fi

rm -rf "$PLUGIN_DEST"
echo "Removed plugin directory: $PLUGIN_DEST"

if [ "${1:-}" = "--purge-cache" ]; then
  rm -rf "$CACHE_ROOT" "$STATE_DIR" "$SIDECAR_DATA_DIR" "$LOG_OUT" "$LOG_ERR"
  echo "Removed cache directory: $CACHE_ROOT"
  echo "Removed state/sidecar data and logs."
  if [ -f "$CONFIG_ENV" ]; then
    rm -f "$CONFIG_ENV"
    echo "Removed config file: $CONFIG_ENV"
  fi
  rmdir "$CONFIG_DIR" 2>/dev/null || true
else
  echo "Kept cache ($CACHE_ROOT), state ($STATE_DIR), logs, and config ($CONFIG_ENV). Pass --purge-cache to remove everything."
fi
