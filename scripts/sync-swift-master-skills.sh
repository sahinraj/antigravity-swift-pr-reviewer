#!/usr/bin/env bash
set -euo pipefail

# Optionally sync the 9 Swift 6.4 / SwiftUI / SwiftData skills from
# https://github.com/sahinraj/ios-swift-master-copilot into this plugin's skills/ directory.

PLUGIN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_SKILLS="$PLUGIN_ROOT/skills"
UPSTREAM_REPO="${IOS_SWIFT_MASTER_REPO:-sahinraj/ios-swift-master-copilot}"
# Pinned upstream commit. To update:
#   git ls-remote https://github.com/sahinraj/ios-swift-master-copilot.git HEAD
# then update PINNED_REF below (or pass IOS_SWIFT_MASTER_REF=<sha> for a one-off sync).
PINNED_REF="070557e4eee020772faf12a293f5464cf6f9c127"
UPSTREAM_REF="${IOS_SWIFT_MASTER_REF:-$PINNED_REF}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "Syncing skills from https://github.com/${UPSTREAM_REPO} @ ${UPSTREAM_REF} ..."
git init -q "$TMP_DIR/upstream"
git -C "$TMP_DIR/upstream" remote add origin "https://github.com/${UPSTREAM_REPO}.git"
git -C "$TMP_DIR/upstream" fetch --depth 1 origin "$UPSTREAM_REF"
git -C "$TMP_DIR/upstream" checkout --quiet --detach FETCH_HEAD
ACTUAL_SHA="$(git -C "$TMP_DIR/upstream" rev-parse HEAD)"
if [ "$UPSTREAM_REF" = "$PINNED_REF" ] && [ "$ACTUAL_SHA" != "$PINNED_REF" ]; then
  echo "Error: fetched commit ${ACTUAL_SHA} does not match pinned commit ${PINNED_REF}." >&2
  exit 1
fi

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
