#!/usr/bin/env bash
set -euo pipefail

# One-command macOS installer for Antigravity Swift PR Auto-Reviewer.
# Usage:
#   ./install.sh                    # Antigravity App plugin + scheduled sidecar (recommended)
#   ./install.sh --with-swift-master # Also sync all 9 skills from sahinraj/ios-swift-master-copilot
#   ./install.sh --headless         # Also create config.env + install macOS launchd agent
#   ./install.sh --dry-run          # Verify prerequisites and print actions only

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_NAME="swift-pr-reviewer"
PLUGIN_DEST="${HOME}/.gemini/config/plugins/${PLUGIN_NAME}"
CACHE_ROOT="${HOME}/Library/Caches/agy-pr-reviewer"
CONFIG_DIR="${HOME}/.config/swift-pr-reviewer"
CONFIG_ENV="${CONFIG_DIR}/config.env"
PLIST_TEMPLATE="${REPO_ROOT}/launchd/com.sahinraj.swift-pr-reviewer.plist.template"
PLIST_DEST="${HOME}/Library/LaunchAgents/com.sahinraj.swift-pr-reviewer.plist"

WITH_SWIFT_MASTER=false
HEADLESS=false
DRY_RUN=false

for arg in "$@"; do
  case "$arg" in
    --with-swift-master) WITH_SWIFT_MASTER=true ;;
    --headless) HEADLESS=true ;;
    --dry-run) DRY_RUN=true ;;
    -h|--help)
      sed -n '3,9p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

check_cmd() {
  local cmd="$1"
  local required="$2"
  if command -v "$cmd" >/dev/null 2>&1; then
    echo "  [ok] $cmd -> $(command -v "$cmd")"
  elif [ "$required" = "required" ]; then
    echo "  [missing] $cmd (required)" >&2
    MISSING=1
  else
    echo "  [optional] $cmd not found"
  fi
}

echo "==> Checking prerequisites"
MISSING=0
check_cmd python3 required
check_cmd git required
check_cmd gh required
check_cmd agy optional
check_cmd xcodebuild optional
check_cmd swift optional
check_cmd terminal-notifier optional

if [ "$MISSING" -ne 0 ]; then
  echo "Please install missing required tools first (e.g., brew install gh python3)." >&2
  exit 1
fi

if gh auth status >/dev/null 2>&1; then
  echo "  [ok] GitHub CLI authenticated"
else
  echo "  [warn] gh is not authenticated yet. Run: gh auth login"
fi

if [ "$DRY_RUN" = true ]; then
  echo "==> Dry run complete. Would install plugin to: $PLUGIN_DEST"
  echo "    Would create cache directories under: $CACHE_ROOT"
  [ "$WITH_SWIFT_MASTER" = true ] && echo "    Would sync skills from sahinraj/ios-swift-master-copilot"
  [ "$HEADLESS" = true ] && echo "    Would configure launchd agent at: $PLIST_DEST"
  exit 0
fi

echo "==> Creating isolated build/worktree cache under $CACHE_ROOT"
mkdir -p "$CACHE_ROOT/bare" "$CACHE_ROOT/worktrees" "$CACHE_ROOT/DerivedData" "$CACHE_ROOT/logs" "$CACHE_ROOT/reviews"

echo "==> Staging plugin to $PLUGIN_DEST"
mkdir -p "$(dirname "$PLUGIN_DEST")"
rm -rf "$PLUGIN_DEST"
cp -R "$REPO_ROOT" "$PLUGIN_DEST"
rm -rf "$PLUGIN_DEST/.git" "$PLUGIN_DEST/docs" "$PLUGIN_DEST/tests" "$PLUGIN_DEST/.github"

if [ "$WITH_SWIFT_MASTER" = true ]; then
  echo "==> Syncing Swift Master skills"
  bash "$PLUGIN_DEST/scripts/sync-swift-master-skills.sh"
fi

# Inject the user's actual cache workspace URI into the installed sidecar.json.
python3 - "$PLUGIN_DEST/sidecars/pr-watcher/sidecar.json" "$CACHE_ROOT" <<'PY'
import json
import sys
from pathlib import Path

sidecar_path = Path(sys.argv[1])
cache_root = Path(sys.argv[2]).resolve()
data = json.loads(sidecar_path.read_text(encoding="utf-8"))
perms = data.setdefault("agent_permissions", {})
perms["workspace_uris"] = [cache_root.as_uri()]
sidecar_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
PY

chmod +x "$PLUGIN_DEST/scripts/"*.sh "$PLUGIN_DEST/sidecars/pr-watcher/"*.py

if command -v agy >/dev/null 2>&1; then
  echo "==> Validating plugin with agy"
  agy plugin validate --strict "$PLUGIN_DEST" || true
fi

if [ "$HEADLESS" = true ]; then
  echo "==> Configuring headless macOS launchd fallback"
  mkdir -p "$CONFIG_DIR" "$(dirname "$PLIST_DEST")" "${HOME}/Library/Logs"
  if [ ! -f "$CONFIG_ENV" ]; then
    cat > "$CONFIG_ENV" <<'EOF'
# Swift PR Auto-Reviewer configuration (headless launchd mode)
WATCHED_REPOS="owner/repo-one,owner/repo-two"
GITHUB_HOST="github.com"
GITHUB_USERNAME=""
REVIEW_MODE="draft"
NOTIFY_CHANNEL="macos"
WEBHOOK_URL=""
XCODE_SCHEME=""
INCLUDE_DRAFTS="false"
MAX_PRS_PER_RUN="1"
EOF
    echo "  Created $CONFIG_ENV — edit WATCHED_REPOS before your first run."
  fi
  sed "s|__HOME__|${HOME}|g" "$PLIST_TEMPLATE" > "$PLIST_DEST"
  launchctl unload "$PLIST_DEST" 2>/dev/null || true
  launchctl load "$PLIST_DEST"
  echo "  Loaded launchd agent: $PLIST_DEST"
fi

cat <<EOF

Install complete!

Next steps:
  1. Desktop Antigravity App (recommended):
     - Open Antigravity -> Plugins -> Installed -> Swift PR Auto-Reviewer -> Enable
     - Fill in WATCHED_REPOS (e.g., org/ios-app-a,org/ios-app-b) and REVIEW_MODE (start with "draft")
     - Review & approve the scoped permissions dialog
     - Open Automations -> Swift PR Auto-Reviewer -> click "Run Now" once to verify
     - Turn on Settings -> General -> Application -> "Prevent sleep" and "Keep in menu bar"

  2. Quick dry-run test from Terminal:
     python3 "$PLUGIN_DEST/sidecars/pr-watcher/watch_prs.py" --repos "owner/repo" --dry-run

  3. Test macOS notification banner:
     python3 "$PLUGIN_DEST/sidecars/pr-watcher/notify.py" --status clean --repo "owner/repo" --pr 1 --title "Smoke Test" --summary "Notifications are working."
EOF
