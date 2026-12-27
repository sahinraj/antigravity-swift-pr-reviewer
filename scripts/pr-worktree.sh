#!/usr/bin/env bash
set -euo pipefail

# Manage isolated bare mirrors, detached git worktrees, and per-PR DerivedData.
# Usage:
#   pr-worktree.sh prepare <github_host> <owner/repo> <pr_number> [cache_root]
#   pr-worktree.sh cleanup <owner/repo> <pr_number> [cache_root]

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
WATCHER_DIR="${SCRIPT_DIR}/../sidecars/pr-watcher"
ACTION="${1:-}"

require_arg() {
  local val="$1"
  local label="$2"
  if [ -z "$val" ]; then
    echo "Error: missing required argument: ${label}" >&2
    exit 2
  fi
}

default_cache_root() {
  python3 - "$WATCHER_DIR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify
print(notify.resolve_cache_root())
PY
}

validate_inputs() {
  python3 - "$WATCHER_DIR" "$@" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import validators

mode = sys.argv[2]
if mode == "prepare":
    validators.validate_github_host(sys.argv[3])
    validators.validate_repo(sys.argv[4])
    validators.validate_pr_number(sys.argv[5])
else:
    validators.validate_repo(sys.argv[3])
    validators.validate_pr_number(sys.argv[4])
PY
}

fetch_base_ref() {
  python3 - "$WATCHER_DIR" "$1" "$2" "$3" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import validators

data = validators.fetch_pr_metadata(sys.argv[2], sys.argv[3], sys.argv[4], fields="baseRefName,headRefOid")
print(validators.validate_git_ref(str(data.get("baseRefName", ""))))
PY
}

case "$ACTION" in
  prepare)
    GITHUB_HOST="${2:-}"
    REPO="${3:-}"
    PR_NUMBER="${4:-}"
    CACHE_ROOT="${5:-}"

    require_arg "$GITHUB_HOST" "github_host"
    require_arg "$REPO" "owner/repo"
    require_arg "$PR_NUMBER" "pr_number"
    validate_inputs prepare "$GITHUB_HOST" "$REPO" "$PR_NUMBER"

    if [ -z "$CACHE_ROOT" ]; then
      CACHE_ROOT="$(default_cache_root)"
    fi

    BASE_REF="$(fetch_base_ref "$GITHUB_HOST" "$REPO" "$PR_NUMBER")"
    REPO_SLUG="${REPO//\//__}"
    BARE_DIR="${CACHE_ROOT}/bare/${REPO_SLUG}.git"
    WORKTREE_DIR="${CACHE_ROOT}/worktrees/${REPO_SLUG}-pr-${PR_NUMBER}"

    mkdir -p "${CACHE_ROOT}/bare" "${CACHE_ROOT}/worktrees"

    export GH_HOST="$GITHUB_HOST"
    if [ ! -d "$BARE_DIR" ]; then
      gh repo clone "${GITHUB_HOST}/${REPO}" "$BARE_DIR" -- --bare >&2
    fi

    git -C "$BARE_DIR" fetch --force origin -- "pull/${PR_NUMBER}/head:refs/remotes/pr/${PR_NUMBER}" >&2
    git -C "$BARE_DIR" fetch --force origin -- "+refs/heads/${BASE_REF}:refs/remotes/origin/${BASE_REF}" >&2
    git -C "$BARE_DIR" worktree remove "$WORKTREE_DIR" --force >&2 2>/dev/null || true
    git -C "$BARE_DIR" worktree add --quiet --detach "$WORKTREE_DIR" "refs/remotes/pr/${PR_NUMBER}" >&2

    echo "$WORKTREE_DIR"
    ;;
  cleanup)
    REPO="${2:-}"
    PR_NUMBER="${3:-}"
    CACHE_ROOT="${4:-}"

    require_arg "$REPO" "owner/repo"
    require_arg "$PR_NUMBER" "pr_number"
    validate_inputs cleanup "$REPO" "$PR_NUMBER"

    if [ -z "$CACHE_ROOT" ]; then
      CACHE_ROOT="$(default_cache_root)"
    fi

    REPO_SLUG="${REPO//\//__}"
    BARE_DIR="${CACHE_ROOT}/bare/${REPO_SLUG}.git"
    WORKTREE_DIR="${CACHE_ROOT}/worktrees/${REPO_SLUG}-pr-${PR_NUMBER}"
    DERIVED_DATA_DIR="${CACHE_ROOT}/DerivedData/${REPO_SLUG}-pr-${PR_NUMBER}"

    if [ -d "$BARE_DIR" ]; then
      git -C "$BARE_DIR" worktree remove "$WORKTREE_DIR" --force 2>/dev/null || true
      git -C "$BARE_DIR" worktree prune 2>/dev/null || true
    fi
    rm -rf "$WORKTREE_DIR" "$DERIVED_DATA_DIR"
    ;;
  *)
    echo "Usage:" >&2
    echo "  $0 prepare <github_host> <owner/repo> <pr_number> [cache_root]" >&2
    echo "  $0 cleanup <owner/repo> <pr_number> [cache_root]" >&2
    exit 2
    ;;
esac
