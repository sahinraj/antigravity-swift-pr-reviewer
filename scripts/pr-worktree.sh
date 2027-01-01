#!/usr/bin/env bash
set -euo pipefail

# Manage isolated bare mirrors (under STATE_DIR), detached worktrees, and per-PR DerivedData.
# Usage:
#   pr-worktree.sh prepare <github_host> <owner/repo> <pr_number>
#   pr-worktree.sh cleanup <owner/repo> <pr_number>

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
WATCHER_DIR="${SCRIPT_DIR}/../sidecars/pr-watcher"
cd /

ACTION="${1:-}"
LOCK_WAIT_SECONDS=1800
GIT_SAFE=(git -c core.hooksPath=/dev/null -c core.fsmonitor=false)

require_arg() {
  local val="$1"
  local label="$2"
  if [ -z "$val" ]; then
    echo "Error: missing required argument: ${label}" >&2
    exit 2
  fi
}

resolve_dir() {
  python3 -I - "$WATCHER_DIR" "$1" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify
print({"cache": notify.resolve_cache_root, "state": notify.resolve_state_dir}[sys.argv[2]]())
PY
}

validate_inputs() {
  python3 -I - "$WATCHER_DIR" "$@" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify
import validators

mode = sys.argv[2]
try:
    if mode == "prepare":
        notify.validate_configured_target(sys.argv[3], sys.argv[4], check_host=True)
        validators.validate_pr_number(sys.argv[5])
    else:
        notify.validate_configured_target("", sys.argv[3], check_host=False)
        validators.validate_pr_number(sys.argv[4])
except ValueError as exc:
    print(f"Error: {exc}", file=sys.stderr)
    raise SystemExit(2)
PY
}

fetch_base_ref() {
  python3 -I - "$WATCHER_DIR" "$1" "$2" "$3" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import validators

try:
    data = validators.fetch_pr_metadata(sys.argv[2], sys.argv[3], sys.argv[4], fields="baseRefName,headRefOid")
    print(validators.validate_git_ref(str(data.get("baseRefName", ""))))
except (RuntimeError, ValueError) as exc:
    print(f"Error: {exc}", file=sys.stderr)
    raise SystemExit(1)
PY
}

# Hold an exclusive per-repo lock on fd 9 until this script exits. macOS has no flock(1), so Python
# takes the lock on the descriptor it shares with this shell.
lock_repo() {
  exec 9>"${RESOLVED_STATE_DIR}/bare/.${REPO_SLUG}.lock"
  python3 -I - 9 "$LOCK_WAIT_SECONDS" <<'PY'
import fcntl
import sys
import time

fd = int(sys.argv[1])
deadline = time.monotonic() + int(sys.argv[2])
waiting = False
while True:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except BlockingIOError:
        if time.monotonic() >= deadline:
            print("Error: timed out waiting for another run to finish with this repo's mirror.", file=sys.stderr)
            raise SystemExit(1)
        if not waiting:
            print("Waiting for another run to finish with this repo's mirror...", file=sys.stderr)
            waiting = True
        time.sleep(0.2)
PY
}

# Run git on the bare mirror. Closing fd 9 keeps background helpers (gc, credential cache) from
# holding the repo lock after this script exits. The mirror is named with --git-dir because git
# refuses to find a bare repo through -C when safe.bareRepository=explicit.
mirror_git() {
  "${GIT_SAFE[@]}" --git-dir="$BARE_DIR" "$@" 9>&-
}

CLONE_TMP=""
remove_partial_clone() {
  if [ -n "$CLONE_TMP" ]; then
    rm -rf "$CLONE_TMP"
  fi
}
trap remove_partial_clone EXIT

# Clone into a temporary folder and move it into place, so a failed clone never looks like a mirror.
clone_mirror() {
  rm -rf "${RESOLVED_STATE_DIR}/bare/.${REPO_SLUG}.clone."*
  CLONE_TMP="$(mktemp -d "${RESOLVED_STATE_DIR}/bare/.${REPO_SLUG}.clone.XXXXXX")"
  gh repo clone "${ARG_HOST}/${ARG_REPO}" "$CLONE_TMP" -- --bare >&2 9>&-
  rm -rf "$BARE_DIR"
  mv "$CLONE_TMP" "$BARE_DIR"
  CLONE_TMP=""
}

case "$ACTION" in
  prepare)
    if [ "$#" -ne 4 ]; then
      echo "Usage: $0 prepare <github_host> <owner/repo> <pr_number>" >&2
      exit 2
    fi
    ARG_HOST="${2:-}"
    ARG_REPO="${3:-}"
    ARG_PR_NUMBER="${4:-}"

    require_arg "$ARG_HOST" "github_host"
    require_arg "$ARG_REPO" "owner/repo"
    require_arg "$ARG_PR_NUMBER" "pr_number"
    validate_inputs prepare "$ARG_HOST" "$ARG_REPO" "$ARG_PR_NUMBER"

    RESOLVED_CACHE_ROOT="$(resolve_dir cache)"
    RESOLVED_STATE_DIR="$(resolve_dir state)"

    BASE_REF="$(fetch_base_ref "$ARG_HOST" "$ARG_REPO" "$ARG_PR_NUMBER")"
    REPO_SLUG="${ARG_REPO//\//__}"
    BARE_DIR="${RESOLVED_STATE_DIR}/bare/${REPO_SLUG}.git"
    WORKTREE_DIR="${RESOLVED_CACHE_ROOT}/worktrees/${REPO_SLUG}-pr-${ARG_PR_NUMBER}"

    mkdir -p "${RESOLVED_STATE_DIR}/bare" "${RESOLVED_CACHE_ROOT}/worktrees"

    export GH_HOST="$ARG_HOST"
    lock_repo
    # Rebuild the mirror if it is missing, not a git repo, or has no origin to fetch from.
    # clone_mirror only replaces the old folder after the new clone succeeds.
    if ! "${GIT_SAFE[@]}" --git-dir="$BARE_DIR" remote get-url origin >/dev/null 2>&1 9>&-; then
      clone_mirror
    fi

    mirror_git fetch --force origin -- "pull/${ARG_PR_NUMBER}/head:refs/remotes/pr/${ARG_PR_NUMBER}" >&2
    mirror_git fetch --force origin -- "+refs/heads/${BASE_REF}:refs/remotes/origin/${BASE_REF}" >&2
    mirror_git worktree remove "$WORKTREE_DIR" --force --force >/dev/null 2>&1 || true
    rm -rf "$WORKTREE_DIR"
    mirror_git worktree prune >/dev/null 2>&1 || true
    mirror_git worktree add --quiet --detach "$WORKTREE_DIR" "refs/remotes/pr/${ARG_PR_NUMBER}" >&2
    if [ -f "$WORKTREE_DIR/.gitmodules" ]; then
      echo "Note: .gitmodules detected; trusted builds will initialize and update submodules via pr-build.py." >&2
    fi

    echo "$WORKTREE_DIR"
    ;;
  diff)
    if [ "$#" -ne 4 ]; then
      echo "Usage: $0 diff <github_host> <owner/repo> <pr_number>" >&2
      exit 2
    fi
    ARG_HOST="${2:-}"
    ARG_REPO="${3:-}"
    ARG_PR_NUMBER="${4:-}"

    require_arg "$ARG_HOST" "github_host"
    require_arg "$ARG_REPO" "owner/repo"
    require_arg "$ARG_PR_NUMBER" "pr_number"
    validate_inputs prepare "$ARG_HOST" "$ARG_REPO" "$ARG_PR_NUMBER"

    RESOLVED_CACHE_ROOT="$(resolve_dir cache)"
    RESOLVED_STATE_DIR="$(resolve_dir state)"

    BASE_REF="$(fetch_base_ref "$ARG_HOST" "$ARG_REPO" "$ARG_PR_NUMBER")"
    REPO_SLUG="${ARG_REPO//\//__}"
    BARE_DIR="${RESOLVED_STATE_DIR}/bare/${REPO_SLUG}.git"
    DIFF_PATH="${RESOLVED_CACHE_ROOT}/worktrees/${REPO_SLUG}-pr-${ARG_PR_NUMBER}.diff"

    if [ ! -d "$BARE_DIR" ]; then
      echo "Error: bare mirror not found at ${BARE_DIR}; run prepare first." >&2
      exit 2
    fi

    mkdir -p "${RESOLVED_CACHE_ROOT}/worktrees"
    mirror_git diff "refs/remotes/origin/${BASE_REF}...refs/remotes/pr/${ARG_PR_NUMBER}" > "$DIFF_PATH"
    echo "$DIFF_PATH"
    ;;
  cleanup)
    if [ "$#" -ne 3 ]; then
      echo "Usage: $0 cleanup <owner/repo> <pr_number>" >&2
      exit 2
    fi
    ARG_REPO="${2:-}"
    ARG_PR_NUMBER="${3:-}"

    require_arg "$ARG_REPO" "owner/repo"
    require_arg "$ARG_PR_NUMBER" "pr_number"
    validate_inputs cleanup "$ARG_REPO" "$ARG_PR_NUMBER"

    RESOLVED_CACHE_ROOT="$(resolve_dir cache)"
    RESOLVED_STATE_DIR="$(resolve_dir state)"

    REPO_SLUG="${ARG_REPO//\//__}"
    BARE_DIR="${RESOLVED_STATE_DIR}/bare/${REPO_SLUG}.git"
    WORKTREE_DIR="${RESOLVED_CACHE_ROOT}/worktrees/${REPO_SLUG}-pr-${ARG_PR_NUMBER}"
    DIFF_PATH="${RESOLVED_CACHE_ROOT}/worktrees/${REPO_SLUG}-pr-${ARG_PR_NUMBER}.diff"
    DERIVED_DATA_DIR="${RESOLVED_CACHE_ROOT}/DerivedData/${REPO_SLUG}-pr-${ARG_PR_NUMBER}"

    if [ -d "$BARE_DIR" ]; then
      lock_repo
      mirror_git worktree remove "$WORKTREE_DIR" --force --force 2>/dev/null || true
      mirror_git worktree prune 2>/dev/null || true
    fi
    rm -rf "$WORKTREE_DIR" "$DIFF_PATH" "$DERIVED_DATA_DIR" \
      "${RESOLVED_CACHE_ROOT}/logs/${REPO_SLUG}-pr-${ARG_PR_NUMBER}-"*.xcresult
    ;;
  *)
    echo "Usage:" >&2
    echo "  $0 prepare <github_host> <owner/repo> <pr_number>" >&2
    echo "  $0 diff <github_host> <owner/repo> <pr_number>" >&2
    echo "  $0 cleanup <owner/repo> <pr_number>" >&2
    exit 2
    ;;
esac
