#!/usr/bin/env bash
set -euo pipefail

PLIST_DEST="${HOME}/Library/LaunchAgents/com.sahinraj.swift-pr-reviewer.plist"
PLUGIN_NAME="swift-pr-reviewer"
PLUGIN_DEST="${HOME}/.gemini/config/plugins/${PLUGIN_NAME}"
CONFIG_DIR="${HOME}/.config/swift-pr-reviewer"
CONFIG_ENV="${CONFIG_DIR}/config.env"
SIDECAR_DATA_DIR="${HOME}/.gemini/antigravity/sidecar_data/${PLUGIN_NAME}"
LOG_OUT="${HOME}/Library/Logs/swift-pr-reviewer.log"
LOG_ERR="${HOME}/Library/Logs/swift-pr-reviewer.err.log"

# Resolve custom CACHE_ROOT and STATE_DIR settings before removing the plugin directory.
WATCHER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../sidecars/pr-watcher" && pwd)"
resolve_dir() {
  python3 -I - "$WATCHER_DIR" "$1" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify
print({"cache": notify.resolve_cache_root, "state": notify.resolve_state_dir}[sys.argv[2]]())
PY
}
CACHE_ROOT="$(resolve_dir cache)"
STATE_DIR="$(resolve_dir state)"

if [ -f "$PLIST_DEST" ]; then
  launchctl unload "$PLIST_DEST" 2>/dev/null || true
  rm -f "$PLIST_DEST"
  echo "Removed launchd agent: $PLIST_DEST"
fi

if command -v agy >/dev/null 2>&1; then
  agy plugin uninstall "$PLUGIN_NAME" || true
fi

rm -rf "$PLUGIN_DEST"
rm -f "$CONFIG_DIR/pinned-version"
echo "Removed plugin directory: $PLUGIN_DEST"

if [ "${1:-}" = "--purge-cache" ]; then
  # CACHE_ROOT always resolves to a dedicated agy-pr-reviewer folder. STATE_DIR can be shared with
  # other files, so remove only the files the watcher writes, then the folder if it is empty.
  rm -rf "$CACHE_ROOT" "$SIDECAR_DATA_DIR" "$LOG_OUT" "$LOG_ERR" "$STATE_DIR/bare" "$STATE_DIR/drafts"
  for name in state.json meta.json review.lock; do
    rm -f "$STATE_DIR/$name" "$STATE_DIR/$name".*
  done
  rmdir "$STATE_DIR" 2>/dev/null || true
  echo "Removed cache directory: $CACHE_ROOT"
  echo "Removed state/sidecar data and logs."
  rm -f "$CONFIG_DIR/com.sahinraj.swift-pr-reviewer.plist"
  if [ -f "$CONFIG_ENV" ]; then
    rm -f "$CONFIG_ENV"
    echo "Removed config file: $CONFIG_ENV"
  fi
  rmdir "$CONFIG_DIR" 2>/dev/null || true
else
  echo "Kept cache ($CACHE_ROOT), state ($STATE_DIR), logs, and config ($CONFIG_ENV). Pass --purge-cache to remove everything."
fi
