#!/usr/bin/env bash
set -euo pipefail

# One-command macOS installer for Antigravity Swift PR Auto-Reviewer.
# Usage:
#   ./install.sh                    # Antigravity App plugin + scheduled sidecar (recommended)
#   ./install.sh --with-swift-master # Also sync all 9 skills from sahinraj/ios-swift-master-copilot
#   ./install.sh --headless         # Also create config.env + stage macOS launchd plist
#   ./install.sh --dry-run          # Verify prerequisites and print actions only

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PLUGIN_NAME="swift-pr-reviewer"
PLUGINS_PARENT="${HOME}/.gemini/config/plugins"
PLUGIN_DEST="${PLUGINS_PARENT}/${PLUGIN_NAME}"
CONFIG_DIR="${HOME}/.config/swift-pr-reviewer"
CONFIG_ENV="${CONFIG_DIR}/config.env"
PLIST_TEMPLATE="${REPO_ROOT}/launchd/com.sahinraj.swift-pr-reviewer.plist.template"
PLIST_STAGE="${CONFIG_DIR}/com.sahinraj.swift-pr-reviewer.plist"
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

realpath_py() {
  python3 -I - "$1" <<'PY'
import os
import sys
print(os.path.realpath(sys.argv[1]))
PY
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
if [ "$(uname -s)" = "Darwin" ] && ! command -v terminal-notifier >/dev/null 2>&1 \
  && [ ! -x /opt/homebrew/bin/terminal-notifier ] && [ ! -x /usr/local/bin/terminal-notifier ]; then
  echo "  [tip] Install terminal-notifier (brew install terminal-notifier) so clicking macOS banners opens the PR instead of Script Editor."
fi

if [ "$MISSING" -ne 0 ]; then
  echo "Please install missing required tools first (e.g., brew install gh python3)." >&2
  exit 1
fi

if gh auth status >/dev/null 2>&1; then
  echo "  [ok] GitHub CLI authenticated"
else
  echo "  [warn] gh is not authenticated yet. Run: gh auth login"
fi

SRC_REAL="$(realpath_py "$REPO_ROOT")"
DEST_REAL="$(realpath_py "$PLUGIN_DEST")"
if [ "$SRC_REAL" = "$DEST_REAL" ] || [[ "$SRC_REAL" == "${DEST_REAL}/"* ]]; then
  echo "Error: cannot run install.sh from inside the installed plugin directory ($PLUGIN_DEST)." >&2
  echo "Clone the repository elsewhere and run ./install.sh from that checkout." >&2
  exit 1
fi

# Honor custom CACHE_ROOT and STATE_DIR from env -> config.env -> Antigravity config.json.
CACHE_ROOT="$(
  python3 -I - "$REPO_ROOT/sidecars/pr-watcher" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify
print(notify.resolve_cache_root())
PY
)"
STATE_DIR="$(
  python3 -I - "$REPO_ROOT/sidecars/pr-watcher" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify
print(notify.resolve_state_dir())
PY
)"

if [ "$DRY_RUN" = true ]; then
  echo "==> Dry run complete. Would install plugin to: $PLUGIN_DEST"
  echo "    Would create cache directories under: $CACHE_ROOT"
  echo "    Would store mirrors and draft baselines under: $STATE_DIR"
  [ "$WITH_SWIFT_MASTER" = true ] && echo "    Would sync skills from sahinraj/ios-swift-master-copilot"
  [ "$HEADLESS" = true ] && echo "    Would stage launchd plist at: $PLIST_STAGE (copied to $PLIST_DEST only when WATCHED_REPOS is set)"
  exit 0
fi

echo "==> Creating isolated build/worktree cache under $CACHE_ROOT"
mkdir -p "$CACHE_ROOT/worktrees" "$CACHE_ROOT/DerivedData" "$CACHE_ROOT/logs" "$CACHE_ROOT/reviews" "$STATE_DIR/bare" "$STATE_DIR/drafts"

echo "==> Staging plugin into temporary directory"
mkdir -p "$PLUGINS_PARENT"
STAGE_DIR="$(mktemp -d "${PLUGINS_PARENT}/.${PLUGIN_NAME}.staging.XXXXXX")"
BACKUP_DIR=""
cleanup_stage() {
  if [ -d "${STAGE_DIR:-}" ]; then
    rm -rf "$STAGE_DIR"
  fi
}
trap cleanup_stage EXIT

cp -R "$REPO_ROOT"/. "$STAGE_DIR/"
rm -rf \
  "$STAGE_DIR/.git" \
  "$STAGE_DIR/docs" \
  "$STAGE_DIR/tests" \
  "$STAGE_DIR/.github" \
  "$STAGE_DIR/install.sh"

if [ "$WITH_SWIFT_MASTER" = true ]; then
  echo "==> Syncing Swift Master skills"
  bash "$STAGE_DIR/scripts/sync-swift-master-skills.sh"
elif [ -d "$PLUGIN_DEST/skills" ]; then
  # Preserve previously synced external skills (e.g. ios-swift-master) across reinstalls.
  for existing_skill in "$PLUGIN_DEST/skills"/*; do
    [ -d "$existing_skill" ] || continue
    skill_name="$(basename "$existing_skill")"
    if [ ! -d "$STAGE_DIR/skills/$skill_name" ]; then
      cp -R "$existing_skill" "$STAGE_DIR/skills/$skill_name"
      echo "  [kept] synced skill: $skill_name"
    fi
  done
fi

# Inject resolved plugin and cache paths into sidecar.json access_grants (no broad workspace_uris).
python3 -I - "$STAGE_DIR/sidecars/pr-watcher/sidecar.json" "$CACHE_ROOT" "$PLUGIN_DEST" <<'PY'
import json
import sys
from pathlib import Path

sidecar_path = Path(sys.argv[1])
cache_root = str(Path(sys.argv[2]).resolve())
plugin_dest = str(Path(sys.argv[3]).resolve())
data = json.loads(sidecar_path.read_text(encoding="utf-8"))
perms = data.setdefault("agent_permissions", {})
perms["workspace_uris"] = []
grants = perms.get("access_grants", [])
perms["access_grants"] = [
    g.replace("${PLUGIN_ROOT}", plugin_dest).replace("${CACHE_ROOT}", cache_root) if isinstance(g, str) else g
    for g in grants
]
sidecar_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
PY

chmod +x "$STAGE_DIR/scripts/"*.sh "$STAGE_DIR/scripts/"*.py "$STAGE_DIR/sidecars/pr-watcher/"*.py

if command -v agy >/dev/null 2>&1; then
  echo "==> Validating plugin with agy"
  if ! agy plugin validate --strict "$STAGE_DIR"; then
    echo "Error: agy plugin validate --strict failed; leaving existing plugin untouched." >&2
    exit 1
  fi
fi

echo "==> Activating plugin at $PLUGIN_DEST"
if [ -d "$PLUGIN_DEST" ]; then
  BACKUP_DIR="${PLUGINS_PARENT}/.${PLUGIN_NAME}.backup.$$"
  mv "$PLUGIN_DEST" "$BACKUP_DIR"
fi

if ! mv "$STAGE_DIR" "$PLUGIN_DEST"; then
  if [ -n "$BACKUP_DIR" ] && [ -d "$BACKUP_DIR" ]; then
    mv "$BACKUP_DIR" "$PLUGIN_DEST"
  fi
  echo "Error: failed to swap staged plugin into $PLUGIN_DEST; restored previous version." >&2
  exit 1
fi
STAGE_DIR=""
rm -f "$CONFIG_DIR/pinned-version" # The settings panel writes it again when a release is chosen there.
if [ -n "$BACKUP_DIR" ] && [ -d "$BACKUP_DIR" ]; then
  rm -rf "$BACKUP_DIR"
fi

# Migrate legacy v1.0.0 config.env on both App and --headless upgrades when WATCHED_REPOS is still placeholders.
if [ -f "$CONFIG_ENV" ]; then
  chmod 600 "$CONFIG_ENV"
  python3 -I - "$REPO_ROOT/sidecars/pr-watcher" "$CONFIG_ENV" <<'PY'
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import notify

config_path = Path(sys.argv[2])
target_path = config_path.resolve()
env_vals = notify._parse_env_file(target_path)
if not notify.is_placeholder_repos(env_vals.get("WATCHED_REPOS", "")):
    raise SystemExit(0)

try:
    content = target_path.read_text(encoding="utf-8")
except (UnicodeDecodeError, OSError):
    raise SystemExit(0)

changed = False
commented_keys = []
new_lines = []
for line in content.splitlines(keepends=True):
    stripped = line.strip()
    if stripped and not stripped.startswith("#"):
        body = stripped[len("export "):].strip() if stripped.startswith("export ") else stripped
        if "=" in body:
            key, val = body.split("=", 1)
            key = key.strip()
            parsed = notify._strip_inline_comment(val.strip())
            if len(parsed) >= 2 and parsed[0] == parsed[-1] and parsed[0] in ("'", '"'):
                parsed = parsed[1:-1]
            is_legacy_repo = key == "WATCHED_REPOS" and notify.is_placeholder_repos(parsed)
            is_legacy_default = key in notify.LEGACY_V1_DEFAULTS and parsed == notify.LEGACY_V1_DEFAULTS[key]
            if is_legacy_repo or is_legacy_default:
                new_lines.append("# " + line)
                commented_keys.append(key)
                changed = True
                continue
    new_lines.append(line)

if changed:
    fd, tmp_name = tempfile.mkstemp(prefix=f"{target_path.name}.", suffix=".tmp", dir=str(target_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.writelines(new_lines)
        os.chmod(tmp_name, 0o600)
        Path(tmp_name).replace(target_path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    print(
        f"  Commented out legacy v1.0.0 defaults in config.env ({', '.join(commented_keys)}) so App settings apply."
    )
PY
fi

# launchd may run only when config.env names real repos (ignore empty or placeholders).
CONFIGURED_REPOS=""
if [ -f "$CONFIG_ENV" ]; then
  CONFIGURED_REPOS="$(
    python3 -I - "$REPO_ROOT/sidecars/pr-watcher" "$CONFIG_ENV" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import notify

value = notify._parse_env_file(Path(sys.argv[2])).get("WATCHED_REPOS", "")
repos = [r.strip() for r in value.split(",") if r.strip()]
if repos and not notify.is_placeholder_repos(value):
    print(",".join(repos))
PY
  )"
fi

# Older versions left an agent in ~/Library/LaunchAgents without repos. It starts at login and falls back
# to the App's repos, so remove it on every install, not only with --headless (#19).
if [ -z "$CONFIGURED_REPOS" ] && [ -f "$PLIST_DEST" ]; then
  launchctl unload "$PLIST_DEST" 2>/dev/null || true
  rm -f "$PLIST_DEST"
  echo "  Unloaded and removed existing launchd agent: $PLIST_DEST (WATCHED_REPOS is not set in $CONFIG_ENV)."
  if [ "$HEADLESS" = false ]; then
    echo "  To run headless reviews, set WATCHED_REPOS there and run ./install.sh --headless."
  fi
fi

LAUNCHD_LOADED=false
if [ "$HEADLESS" = true ]; then
  echo "==> Staging headless macOS launchd fallback"
  mkdir -p "$CONFIG_DIR" "${HOME}/Library/Logs"
  if [ ! -f "$CONFIG_ENV" ]; then
    cat > "$CONFIG_ENV" <<'EOF'
# Swift PR Auto-Reviewer configuration (headless launchd mode)
# Uncomment keys only when overriding Antigravity App settings.
# Leaving keys commented lets ~/.gemini/config/config.json take effect.
#
# WATCHED_REPOS="org/ios-app,org/core-kit"
# GITHUB_HOST="github.com"
# GITHUB_USERNAME=""
# REVIEW_MODE="draft"
# NOTIFY_CHANNEL="macos"
# WEBHOOK_URL=""
# XCODE_SCHEME=""
# TRUSTED_AUTHORS=""
# REVIEW_TIMEOUT_MINUTES="45"
# INCLUDE_DRAFTS="false"
# MAX_PRS_PER_RUN="1"
EOF
    chmod 600 "$CONFIG_ENV"
    echo "  Created $CONFIG_ENV — uncomment WATCHED_REPOS before loading launchd."
  fi

  # Render outside ~/Library/LaunchAgents so macOS cannot auto-load an unconfigured agent at login (#19).
  sed "s|__HOME__|${HOME}|g" "$PLIST_TEMPLATE" > "$PLIST_STAGE"

  if [ -n "$CONFIGURED_REPOS" ]; then
    mkdir -p "$(dirname "$PLIST_DEST")"
    cp "$PLIST_STAGE" "$PLIST_DEST"
    launchctl unload "$PLIST_DEST" 2>/dev/null || true
    launchctl load "$PLIST_DEST"
    LAUNCHD_LOADED=true
    echo "  Loaded launchd agent: $PLIST_DEST"
  else
    echo "  Staged launchd plist at $PLIST_STAGE — NOT installed in ~/Library/LaunchAgents until WATCHED_REPOS is set."
  fi
fi

SMOKE_TEST_REPO="$(
  python3 -I - "$REPO_ROOT/sidecars/pr-watcher" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify

raw = notify.load_watched_repos()
repos = [r.strip() for r in raw.split(",") if r.strip()]
if repos:
    print(repos[0])
PY
)"
SMOKE_TEST_HOST="$(
  python3 -I - "$REPO_ROOT/sidecars/pr-watcher" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify

print(notify.load_setting("GITHUB_HOST", "github.com").strip() or "github.com")
PY
)"

cat <<EOF

Install complete!

Next steps:
  1. Desktop Antigravity App (recommended):
     - Open Antigravity -> Plugins -> Installed -> Swift PR Auto-Reviewer -> Enable
     - Fill in WATCHED_REPOS (e.g., org/ios-app,org/core-kit) and REVIEW_MODE (start with "draft")
     - Optional fields are pre-filled with (none) or auto so Antigravity lets you continue
     - Review & approve the scoped permissions dialog
     - Check Automations -> Swift PR Auto-Reviewer (bundled sidecar scripts do not show a Run Now button;
       test immediately with steps 2-3 below or run "/swift-pr-review" in a New Conversation)
     - Change settings live anytime without disabling via "/swift-pr-config" or the PR Reviewer Settings panel
     - Turn on Settings -> General -> Application -> "Prevent sleep" and "Keep in menu bar"

  2. Quick dry-run test from Terminal:
     python3 "$PLUGIN_DEST/sidecars/pr-watcher/watch_prs.py" --repos "${SMOKE_TEST_REPO:-owner/repo}" --dry-run
EOF

if [ -n "$SMOKE_TEST_REPO" ]; then
  cat <<EOF

  3. Test macOS notification banner:
     python3 "$PLUGIN_DEST/sidecars/pr-watcher/notify.py" --status clean --host "$SMOKE_TEST_HOST" --repo "$SMOKE_TEST_REPO" --pr 1 --summary "Notifications are working."
EOF
else
  cat <<'EOF'

  3. Test macOS notification banner:
     Skipped (configure WATCHED_REPOS first, then run notify.py with a repo from WATCHED_REPOS).
EOF
fi

if [ "$HEADLESS" = true ]; then
  cat <<EOF

Headless mode setup (~/.gemini/antigravity-cli/settings.json):
  Headless \`agy -p\` does NOT use sidecar.json agent_permissions. Add these
  scoped allow and deny rules to ~/.gemini/antigravity-cli/settings.json (and
  if upgrading from an earlier version, DELETE old broad rules such as
  command(gh api), command(python3), command(xcodebuild), command(xcrun simctl),
  command(swift test), and bare command(${PLUGIN_DEST}/scripts/pr-worktree.sh)):

  {
    "permissions": {
      "allow": [
        "command(gh pr view)",
        "command(gh pr diff)",
        "command(gh pr list)",
        "command(${PLUGIN_DEST}/scripts/pr-worktree.sh prepare)",
        "command(${PLUGIN_DEST}/scripts/pr-worktree.sh diff)",
        "command(${PLUGIN_DEST}/scripts/pr-worktree.sh cleanup)",
        "command(python3 ${PLUGIN_DEST}/scripts/pr-build.py list)",
        "command(python3 ${PLUGIN_DEST}/scripts/pr-build.py test)",
        "command(python3 ${PLUGIN_DEST}/scripts/pr-github.py read-reviews)",
        "command(python3 ${PLUGIN_DEST}/scripts/pr-github.py read-review-comments)",
        "command(python3 ${PLUGIN_DEST}/scripts/pr-github.py draft-create)",
        "command(python3 ${PLUGIN_DEST}/scripts/pr-github.py draft-replace)",
        "command(python3 ${PLUGIN_DEST}/scripts/pr-github.py comment)",
        "command(python3 ${PLUGIN_DEST}/sidecars/pr-watcher/notify.py)",
        "command(python3 ${PLUGIN_DEST}/sidecars/pr-watcher/watch_prs.py --mark-reviewed)",
        "command(python3 ${PLUGIN_DEST}/sidecars/pr-watcher/watch_prs.py --heartbeat)",
        "read_file(${CACHE_ROOT}/worktrees)",
        "write_file(${CACHE_ROOT}/reviews)"
      ],
      "deny": [
        "write_file(${PLUGIN_DEST})",
        "write_file(${CONFIG_DIR})",
        "write_file(${STATE_DIR})",
        "write_file(${CACHE_ROOT}/worktrees)",
        "write_file(${HOME}/.gemini/antigravity-cli/settings.json)",
        "write_file(${HOME}/.gemini/config/config.json)",
        "command(python3 ${PLUGIN_DEST}/scripts/pr-config.py)",
        "mcp(swift-pr-reviewer_settings/*)"
      ]
    }
  }
EOF
  if [ "$LAUNCHD_LOADED" = false ]; then
    cat <<EOF

  Once WATCHED_REPOS is set in $CONFIG_ENV, install and load the launchd agent:
    mkdir -p "$(dirname "$PLIST_DEST")" && cp "$PLIST_STAGE" "$PLIST_DEST" && launchctl load "$PLIST_DEST"
EOF
  fi
fi
