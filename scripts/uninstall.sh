#!/usr/bin/env bash
set -euo pipefail

PLIST_DEST="${HOME}/Library/LaunchAgents/com.sahinraj.swift-pr-reviewer.plist"
PLUGIN_NAME="swift-pr-reviewer"
CACHE_ROOT="${HOME}/Library/Caches/agy-pr-reviewer"
CONFIG_DIR="${HOME}/.config/swift-pr-reviewer"
CONFIG_ENV="${CONFIG_DIR}/config.env"

if [ -f "$PLIST_DEST" ]; then
  launchctl unload "$PLIST_DEST" 2>/dev/null || true
  rm -f "$PLIST_DEST"
  echo "Removed launchd agent: $PLIST_DEST"
fi

if command -v agy >/dev/null 2>&1; then
  agy plugin uninstall "$PLUGIN_NAME" || true
fi

rm -rf "${HOME}/.gemini/config/plugins/${PLUGIN_NAME}"
echo "Removed plugin directory."

if [ "${1:-}" = "--purge-cache" ]; then
  rm -rf "$CACHE_ROOT"
  echo "Removed cache directory: $CACHE_ROOT"
  if [ -f "$CONFIG_ENV" ]; then
    rm -f "$CONFIG_ENV"
    echo "Removed config file: $CONFIG_ENV"
  fi
  rmdir "$CONFIG_DIR" 2>/dev/null || true
else
  echo "Kept worktree/DerivedData cache at $CACHE_ROOT and config at $CONFIG_ENV (pass --purge-cache to delete)."
fi
