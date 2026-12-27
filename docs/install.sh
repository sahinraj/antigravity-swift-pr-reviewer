#!/usr/bin/env bash
set -euo pipefail

# Bootstrap installer served via GitHub Pages:
#   curl -fsSL https://sahinraj.github.io/antigravity-swift-pr-reviewer/install.sh | bash
# Pass installer flags after `--`, e.g.:
#   curl -fsSL https://sahinraj.github.io/antigravity-swift-pr-reviewer/install.sh | bash -s -- --with-swift-master

REPO_URL="${SWIFT_PR_REVIEWER_REPO_URL:-https://github.com/sahinraj/antigravity-swift-pr-reviewer.git}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

git clone --depth 1 "$REPO_URL" "$TMP_DIR/repo"
exec bash "$TMP_DIR/repo/install.sh" "$@"
