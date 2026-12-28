#!/usr/bin/env python3
"""Bundled build and test runner for Swift PR Auto-Reviewer.

Verifies PR repository trust and worktree HEAD before inspecting schemes,
resolving packages, or running builds and unit tests.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

WATCHER_DIR = Path(__file__).resolve().parents[1] / "sidecars" / "pr-watcher"
if str(WATCHER_DIR) not in sys.path:
    sys.path.insert(0, str(WATCHER_DIR))

import notify  # noqa: E402
import validators  # noqa: E402
import watch_prs  # noqa: E402

DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 900


def _safe_git_cmd(git_bin: str, worktree_dir: Path, *args: str) -> list[str]:
    return [git_bin, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-C", str(worktree_dir), *args]


def _reset_worktree(git_bin: str, worktree_dir: Path, commit_sha: str) -> tuple[bool, str]:
    """Reset worktree to the expected PR commit and remove untracked/ignored files from prior commands."""
    reset_proc = subprocess.run(
        _safe_git_cmd(git_bin, worktree_dir, "reset", "--hard", commit_sha),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if reset_proc.returncode != 0:
        return False, f"Could not reset worktree to PR HEAD: {reset_proc.stderr.strip()}"

    clean_proc = subprocess.run(
        _safe_git_cmd(git_bin, worktree_dir, "clean", "-fdx"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if clean_proc.returncode != 0:
        return False, f"Could not clean worktree: {clean_proc.stderr.strip()}"
    return True, ""


def _run_with_heartbeat(
    cmd: list[str],
    *,
    heartbeat_fn: Callable[[], None] | None = None,
    interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
) -> int:
    """Run a build/test subprocess while periodically refreshing pending review state."""
    stop_event = threading.Event()
    thread: threading.Thread | None = None

    def _beat_loop() -> None:
        assert heartbeat_fn is not None
        while not stop_event.wait(max(0.01, interval_seconds)):
            try:
                heartbeat_fn()
            except Exception as exc:  # pragma: no cover - defensive guard
                print(f"[pr-build] Heartbeat warning: {exc}", file=sys.stderr)

    proc = subprocess.Popen(cmd)
    try:
        if heartbeat_fn is not None:
            thread = threading.Thread(target=_beat_loop, name="pr-build-heartbeat", daemon=True)
            thread.start()
        return proc.wait()
    finally:
        stop_event.set()
        if thread is not None:
            thread.join(timeout=5.0)


def verify_build_allowed(
    host: str,
    repo: str,
    pr_number: str,
    expected_sha: str,
    *,
    cache_root: Path | None = None,
    trusted_authors: set[str] | None = None,
    check_configured_target: bool = True,
    reset_worktree: bool = False,
) -> tuple[bool, str, Path, dict[str, Any]]:
    """Validate identifiers, confirm worktree is clean at PR HEAD, and check trust."""
    try:
        if check_configured_target:
            clean_host, clean_repo = notify.validate_configured_target(host, repo, check_host=True)
        else:
            clean_host = validators.validate_github_host(host)
            clean_repo = validators.validate_repo(repo)
        clean_pr = validators.validate_pr_number(pr_number)
        clean_sha = validators.validate_sha(expected_sha)
    except ValueError as exc:
        return False, str(exc), Path(), {}

    root = cache_root if cache_root is not None else notify.resolve_cache_root()
    worktree_dir = validators.resolve_worktree_dir(root, clean_repo, clean_pr)
    if not worktree_dir.is_dir():
        return False, f"Worktree directory not found: {worktree_dir}", worktree_dir, {}

    try:
        pr_data = validators.fetch_pr_metadata(
            clean_host,
            clean_repo,
            clean_pr,
            fields="number,headRefOid,isCrossRepository,author,state",
        )
    except RuntimeError as exc:
        return False, f"Could not verify PR metadata: {exc}", worktree_dir, {}

    remote_sha_raw = pr_data.get("headRefOid")
    if not isinstance(remote_sha_raw, str):
        return False, "PR metadata missing headRefOid", worktree_dir, pr_data
    try:
        remote_sha = validators.validate_sha(remote_sha_raw)
    except ValueError:
        return False, "PR metadata contains invalid headRefOid", worktree_dir, pr_data

    if len(clean_sha) == len(remote_sha):
        if clean_sha.lower() != remote_sha.lower():
            return False, f"Requested SHA {clean_sha[:7]} does not match PR HEAD {remote_sha[:7]}", worktree_dir, pr_data
    elif not remote_sha.lower().startswith(clean_sha.lower()):
        return False, f"Requested SHA {clean_sha[:7]} does not match PR HEAD {remote_sha[:7]}", worktree_dir, pr_data

    git_bin = shutil.which("git")
    if not git_bin:
        return False, "git not found on PATH", worktree_dir, pr_data
    proc = subprocess.run(
        _safe_git_cmd(git_bin, worktree_dir, "rev-parse", "HEAD"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if proc.returncode != 0:
        return False, f"Could not read worktree HEAD: {proc.stderr.strip()}", worktree_dir, pr_data
    local_head = proc.stdout.strip()
    if local_head.lower() != remote_sha.lower():
        return (
            False,
            f"Worktree HEAD {local_head[:7]} does not match PR HEAD {remote_sha[:7]}",
            worktree_dir,
            pr_data,
        )

    authors = trusted_authors if trusted_authors is not None else notify.load_trusted_authors()
    trusted, reason = validators.is_trusted_pr(pr_data, authors)
    if not trusted:
        return False, f"Refusing build/test (diff-only review): {reason}", worktree_dir, pr_data

    if reset_worktree:
        reset_ok, reset_err = _reset_worktree(git_bin, worktree_dir, remote_sha)
        if not reset_ok:
            return False, reset_err, worktree_dir, pr_data

    status_proc = subprocess.run(
        _safe_git_cmd(git_bin, worktree_dir, "status", "--porcelain", "--ignored", "--untracked-files=all"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if status_proc.returncode != 0:
        return False, f"Could not verify worktree cleanliness: {status_proc.stderr.strip()}", worktree_dir, pr_data
    if status_proc.stdout.strip():
        return False, "Refusing build/test: worktree contains modified, untracked, or ignored files.", worktree_dir, pr_data

    return True, f"Trusted PR ({reason})", worktree_dir, pr_data


_SKIP_DIRS = frozenset({".git", ".build", "DerivedData", "Pods", "Carthage", "SourcePackages"})


def _validate_project_path(worktree_dir: Path, raw_path: str) -> tuple[str, Path]:
    root = worktree_dir.resolve()
    candidate = (root / raw_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"--project-path must stay inside the worktree: {raw_path!r}") from exc
    if candidate.name == "Package.swift" and candidate.is_file():
        return "spm", candidate
    if candidate.suffix == ".xcworkspace" and candidate.is_dir():
        return "workspace", candidate
    if candidate.suffix == ".xcodeproj" and candidate.is_dir():
        return "project", candidate
    raise ValueError(f"--project-path must point to Package.swift, *.xcworkspace, or *.xcodeproj: {raw_path!r}")


def _detect_project(worktree_dir: Path, project_path_override: str = "") -> tuple[str, Path | None]:
    if project_path_override:
        return _validate_project_path(worktree_dir, project_path_override)

    if (worktree_dir / "Package.swift").is_file():
        return "spm", worktree_dir / "Package.swift"

    workspaces: list[tuple[int, str, Path]] = []
    projects: list[tuple[int, str, Path]] = []
    packages: list[tuple[int, str, Path]] = []
    root = worktree_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        rel_parts = current.relative_to(root).parts
        depth = len(rel_parts)
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            if name in _SKIP_DIRS:
                continue
            full = current / name
            if name.endswith(".xcworkspace"):
                # Skip internal workspace embedded inside an .xcodeproj bundle.
                if current.suffix != ".xcodeproj":
                    workspaces.append((depth, str(full.relative_to(root)), full))
                continue
            if name.endswith(".xcodeproj"):
                projects.append((depth, str(full.relative_to(root)), full))
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        if "Package.swift" in filenames:
            packages.append((depth, str((current / "Package.swift").relative_to(root)), current / "Package.swift"))

    if workspaces:
        workspaces.sort()
        return "workspace", workspaces[0][2]
    if projects:
        projects.sort()
        return "project", projects[0][2]
    if packages:
        packages.sort()
        return "spm", packages[0][2]
    return "none", None


def _pick_ios_simulator(xcrun: str) -> str:
    proc = subprocess.run(
        [xcrun, "simctl", "list", "devices", "available", "-j"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if proc.returncode != 0:
        return ""
    try:
        data = json.loads(proc.stdout or "{}")
    except (json.JSONDecodeError, ValueError):
        return ""
    devices_map = data.get("devices")
    if not isinstance(devices_map, dict):
        return ""
    for runtime in sorted(devices_map.keys(), reverse=True):
        if "iOS" not in runtime:
            continue
        entries = devices_map.get(runtime)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and entry.get("isAvailable") and entry.get("name"):
                name = str(entry["name"])
                if "iPhone" in name:
                    return name
        for entry in entries:
            if isinstance(entry, dict) and entry.get("isAvailable") and entry.get("name"):
                return str(entry["name"])
    return ""


def _xcode_list_json(xcodebuild: str, kind: str, target: Path) -> dict[str, Any]:
    flag = "-workspace" if kind == "workspace" else "-project"
    proc = subprocess.run(
        [xcodebuild, "-list", "-json", flag, str(target)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"xcodebuild -list failed: {proc.stderr.strip()}")
    data = json.loads(proc.stdout or "{}")
    return data if isinstance(data, dict) else {}


def _run_list(kind: str, target: Path | None) -> int:
    if kind == "spm":
        print(json.dumps({"type": "spm", "path": str(target), "schemes": []}))
        return 0
    if kind == "none" or target is None:
        print(json.dumps({"type": "none", "path": "", "schemes": []}))
        return 0
    xcodebuild = shutil.which("xcodebuild")
    if not xcodebuild:
        print("xcodebuild not found on PATH", file=sys.stderr)
        return 127
    data = _xcode_list_json(xcodebuild, kind, target)
    root_obj = data.get("workspace") if kind == "workspace" else data.get("project")
    schemes = root_obj.get("schemes", []) if isinstance(root_obj, dict) else []
    print(json.dumps({"type": kind, "path": str(target), "schemes": schemes}))
    return 0


def _make_heartbeat_fn(data_dir: Path | None, repo: str, pr_number: str, head_sha: str, lock_owner: str) -> Callable[[], None] | None:
    if data_dir is None:
        return None
    pr_key = f"{repo}#{pr_number}"
    review_timeout_min = watch_prs._parse_positive_int(
        notify.load_setting("REVIEW_TIMEOUT_MINUTES", str(watch_prs.DEFAULT_REVIEW_TIMEOUT_MINUTES)),
        watch_prs.DEFAULT_REVIEW_TIMEOUT_MINUTES,
    )
    ttl_seconds = max(watch_prs.DEFAULT_STALE_LOCK_SECONDS, review_timeout_min * 60 + 600)

    def _beat() -> None:
        watch_prs.heartbeat(
            data_dir,
            pr_key,
            head_sha,
            lock_owner=lock_owner,
            ttl_seconds=ttl_seconds,
        )

    return _beat


def _run_test(
    kind: str,
    target: Path | None,
    *,
    worktree_dir: Path,
    cache_root: Path,
    repo: str,
    pr_number: str,
    head_sha: str,
    scheme_override: str,
    data_dir: Path | None = None,
    lock_owner: str = "",
    heartbeat_interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
) -> int:
    if kind == "none" or target is None:
        print("No Package.swift, .xcworkspace, or .xcodeproj found in worktree.", file=sys.stderr)
        return 2

    heartbeat_fn = _make_heartbeat_fn(data_dir, repo, pr_number, head_sha, lock_owner)

    if kind == "spm":
        swift_bin = shutil.which("swift")
        if not swift_bin:
            print("swift not found on PATH", file=sys.stderr)
            return 127
        pkg_dir = target.parent if target.name == "Package.swift" else worktree_dir
        scratch_dir = validators.resolve_derived_data_dir(cache_root, repo, pr_number) / "swiftpm"
        scratch_dir.mkdir(parents=True, exist_ok=True)
        cmd = [swift_bin, "test", "--package-path", str(pkg_dir), "--scratch-path", str(scratch_dir)]
        print(f"[pr-build] Running: {' '.join(cmd)}", file=sys.stderr)
        return _run_with_heartbeat(cmd, heartbeat_fn=heartbeat_fn, interval_seconds=heartbeat_interval_seconds)

    xcodebuild = shutil.which("xcodebuild")
    simctl = shutil.which("xcrun")
    if not xcodebuild or not simctl:
        print("xcodebuild or xcrun not found on PATH", file=sys.stderr)
        return 127

    scheme = scheme_override
    if not scheme:
        scheme = notify.load_setting("XCODE_SCHEME", "").strip()
    if scheme:
        try:
            scheme = validators.validate_scheme(scheme)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        info = _xcode_list_json(xcodebuild, kind, target)
        root_obj = info.get("workspace") if kind == "workspace" else info.get("project")
        schemes = root_obj.get("schemes", []) if isinstance(root_obj, dict) else []
        if not schemes:
            print("No Xcode schemes found.", file=sys.stderr)
            return 2
        scheme = str(schemes[0])

    sim_name = _pick_ios_simulator(simctl)
    if not sim_name:
        print("No available iOS Simulator found.", file=sys.stderr)
        return 2

    derived_data = validators.resolve_derived_data_dir(cache_root, repo, pr_number)
    logs_dir = cache_root / "logs"
    derived_data.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    slug = validators.repo_slug(repo)
    result_bundle = logs_dir / f"{slug}-pr-{pr_number}-{head_sha[:7]}-{ts}.xcresult"

    flag = "-workspace" if kind == "workspace" else "-project"
    cmd = [
        xcodebuild,
        "test",
        flag,
        str(target),
        "-scheme",
        scheme,
        "-destination",
        f"platform=iOS Simulator,name={sim_name}",
        "-derivedDataPath",
        str(derived_data),
        "-resultBundlePath",
        str(result_bundle),
        "CODE_SIGNING_ALLOWED=NO",
    ]
    print(f"[pr-build] Running: {' '.join(cmd)}", file=sys.stderr)
    return _run_with_heartbeat(cmd, heartbeat_fn=heartbeat_fn, interval_seconds=heartbeat_interval_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Trust-gated build and test helper for Swift PR Auto-Reviewer.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("list", "test"):
        sp = subparsers.add_parser(name)
        sp.add_argument("host", help="GitHub hostname")
        sp.add_argument("repo", help="Repository in owner/repo format")
        sp.add_argument("pr_number", help="Pull request number")
        sp.add_argument("--sha", required=True, help="Expected PR HEAD commit SHA")
        sp.add_argument("--project-path", default="", help="Optional path relative to worktree root")
        if name == "test":
            sp.add_argument("--scheme", default="", help="Optional Xcode scheme override")
            sp.add_argument("--data-dir", default="", help="Optional watcher state directory for periodic heartbeats")
            sp.add_argument("--lock-owner", default="", help="Optional lock owner ID for periodic heartbeats")

    args = parser.parse_args(argv)
    try:
        cache_root = notify.resolve_cache_root()
        allowed, reason, worktree_dir, pr_data = verify_build_allowed(
            args.host,
            args.repo,
            args.pr_number,
            args.sha,
            cache_root=cache_root,
            reset_worktree=True,
        )
        if not allowed:
            print(f"[pr-build] {reason}", file=sys.stderr)
            return 4

        kind, target = _detect_project(worktree_dir, args.project_path)
        if args.command == "list":
            return _run_list(kind, target)
        data_dir = Path(args.data_dir).expanduser() if args.data_dir else notify.resolve_state_dir()
        return _run_test(
            kind,
            target,
            worktree_dir=worktree_dir,
            cache_root=cache_root,
            repo=args.repo,
            pr_number=args.pr_number,
            head_sha=str(pr_data.get("headRefOid") or args.sha),
            scheme_override=args.scheme,
            data_dir=data_dir,
            lock_owner=args.lock_owner,
        )
    except (RuntimeError, json.JSONDecodeError, subprocess.TimeoutExpired, OSError) as exc:
        print(f"[pr-build] Error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"[pr-build] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
