#!/usr/bin/env bash
set -euo pipefail

# Optionally sync the 9 Swift 6.4 / SwiftUI / SwiftData skills from
# https://github.com/sahinraj/ios-swift-master-copilot into this plugin's skills/ directory.

PLUGIN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_SKILLS="$PLUGIN_ROOT/skills"
UPSTREAM_REPO="${IOS_SWIFT_MASTER_REPO:-sahinraj/ios-swift-master-copilot}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "Syncing skills from https://github.com/${UPSTREAM_REPO} ..."
git clone --depth 1 "https://github.com/${UPSTREAM_REPO}.git" "$TMP_DIR/upstream" >/dev/null 2>&1

if [ ! -d "$TMP_DIR/upstream/skills" ]; then
  echo "Error: upstream skills/ directory not found in ${UPSTREAM_REPO}." >&2
  exit 1
fi

mkdir -p "$TARGET_SKILLS"
synced=0
for skill_dir in "$TMP_DIR/upstream/skills"/*; do
  [ -d "$skill_dir" ] || continue
  skill_name="$(basename "$skill_dir")"
  rm -rf "${TARGET_SKILLS:?}/${skill_name}"
  cp -R "$skill_dir" "$TARGET_SKILLS/$skill_name"
  synced=$((synced + 1))
done

echo "Synced ${synced} skills into $TARGET_SKILLS."
