#!/usr/bin/env bash
set -euo pipefail

# Manage isolated bare mirrors and detached git worktrees for PR reviews.
# Usage:
#   pr-worktree.sh prepare <github_host> <owner/repo> <pr_number> <base_ref> [cache_root]
#   pr-worktree.sh cleanup <owner/repo> <pr_number> [cache_root]

ACTION="${1:-}"

require_arg() {
  local val="$1"
  local label="$2"
  if [ -z "$val" ]; then
    echo "Error: missing required argument: ${label}" >&2
    exit 2
  fi
}

case "$ACTION" in
  prepare)
    GITHUB_HOST="${2:-}"
    REPO="${3:-}"
    PR_NUMBER="${4:-}"
    BASE_REF="${5:-}"
    CACHE_ROOT="${6:-${CACHE_ROOT:-$HOME/Library/Caches/agy-pr-reviewer}}"

    require_arg "$GITHUB_HOST" "github_host"
    require_arg "$REPO" "owner/repo"
    require_arg "$PR_NUMBER" "pr_number"
    require_arg "$BASE_REF" "base_ref"

    REPO_SLUG="${REPO//\//__}"
    BARE_DIR="${CACHE_ROOT}/bare/${REPO_SLUG}.git"
    WORKTREE_DIR="${CACHE_ROOT}/worktrees/${REPO_SLUG}-pr-${PR_NUMBER}"

    mkdir -p "${CACHE_ROOT}/bare" "${CACHE_ROOT}/worktrees"

    export GH_HOST="$GITHUB_HOST"
    if [ ! -d "$BARE_DIR" ]; then
      gh repo clone "${GITHUB_HOST}/${REPO}" "$BARE_DIR" -- --bare >&2
    fi

    git -C "$BARE_DIR" fetch origin "pull/${PR_NUMBER}/head:refs/remotes/pr/${PR_NUMBER}" --force >&2
    git -C "$BARE_DIR" fetch origin "+refs/heads/${BASE_REF}:refs/remotes/origin/${BASE_REF}" --force >&2
    git -C "$BARE_DIR" worktree remove "$WORKTREE_DIR" --force >&2 2>/dev/null || true
    git -C "$BARE_DIR" worktree add --quiet --detach "$WORKTREE_DIR" "refs/remotes/pr/${PR_NUMBER}" >&2

    echo "$WORKTREE_DIR"
    ;;
  cleanup)
    REPO="${2:-}"
    PR_NUMBER="${3:-}"
    CACHE_ROOT="${4:-${CACHE_ROOT:-$HOME/Library/Caches/agy-pr-reviewer}}"

    require_arg "$REPO" "owner/repo"
    require_arg "$PR_NUMBER" "pr_number"

    REPO_SLUG="${REPO//\//__}"
    BARE_DIR="${CACHE_ROOT}/bare/${REPO_SLUG}.git"
    WORKTREE_DIR="${CACHE_ROOT}/worktrees/${REPO_SLUG}-pr-${PR_NUMBER}"

    if [ -d "$BARE_DIR" ]; then
      git -C "$BARE_DIR" worktree remove "$WORKTREE_DIR" --force 2>/dev/null || true
      git -C "$BARE_DIR" worktree prune 2>/dev/null || true
    fi
    rm -rf "$WORKTREE_DIR"
    ;;
  *)
    echo "Usage:" >&2
    echo "  $0 prepare <github_host> <owner/repo> <pr_number> <base_ref> [cache_root]" >&2
    echo "  $0 cleanup <owner/repo> <pr_number> [cache_root]" >&2
    exit 2
    ;;
esac
