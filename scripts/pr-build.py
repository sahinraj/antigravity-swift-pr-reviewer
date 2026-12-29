#!/usr/bin/env python3
"""Bundled build and test runner for Swift PR Auto-Reviewer.

Verifies PR repository trust and worktree HEAD before inspecting schemes,
resolving packages, or running builds and unit tests.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

WATCHER_DIR = Path(__file__).resolve().parents[1] / "sidecars" / "pr-watcher"
if str(WATCHER_DIR) not in sys.path:
    sys.path.insert(0, str(WATCHER_DIR))

import notify  # noqa: E402
import validators  # noqa: E402
import watch_prs  # noqa: E402

DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 900
DEFAULT_BUILD_TIMEOUT_MINUTES = 180


def _load_build_timeout_seconds() -> float:
    minutes = watch_prs._parse_positive_int(
        notify.load_setting("BUILD_TIMEOUT_MINUTES", str(DEFAULT_BUILD_TIMEOUT_MINUTES)),
        DEFAULT_BUILD_TIMEOUT_MINUTES,
    )
    return float(minutes * 60)


def _safe_git_cmd(git_bin: str, worktree_dir: Path, *args: str) -> list[str]:
    return [git_bin, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-C", str(worktree_dir), *args]


def _clear_index_flags(git_bin: str, worktree_dir: Path) -> tuple[bool, str]:
    """Clear skip-worktree and assume-unchanged flags on tracked files before resetting."""
    ls_proc = subprocess.run(
        _safe_git_cmd(git_bin, worktree_dir, "ls-files", "-z"),
        capture_output=True,
        check=False,
        timeout=30,
    )
    if ls_proc.returncode != 0:
        err = ls_proc.stderr.decode("utf-8", errors="replace").strip()
        return False, f"Could not list tracked files: {err}"
    if not ls_proc.stdout:
        return True, ""

    # Run as separate update-index calls because combining both flags only applies the last one.
    for flag in ("--no-skip-worktree", "--no-assume-unchanged"):
        upd_proc = subprocess.run(
            _safe_git_cmd(git_bin, worktree_dir, "update-index", "-z", flag, "--stdin"),
            input=ls_proc.stdout,
            capture_output=True,
            check=False,
            timeout=30,
        )
        if upd_proc.returncode != 0:
            err = upd_proc.stderr.decode("utf-8", errors="replace").strip()
            return False, f"Could not clear {flag} flags: {err}"
    return True, ""


def _read_submodule_paths(repo_dir: Path, git_bin: str | None = None) -> set[Path]:
    """Return resolved paths declared in .gitmodules that stay inside repo_dir."""
    gitmodules = repo_dir / ".gitmodules"
    if not gitmodules.is_file():
        return set()
    resolved_git = git_bin or shutil.which("git")
    if not resolved_git:
        return set()
    proc = subprocess.run(
        _safe_git_cmd(resolved_git, repo_dir, "config", "-f", str(gitmodules), "--get-regexp", r"^submodule\..*\.path$"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout:
        return set()
    root = repo_dir.resolve()
    paths: set[Path] = set()
    for raw_line in proc.stdout.splitlines():
        parts = raw_line.split(None, 1)
        if len(parts) != 2:
            continue
        rel = parts[1].strip()
        if not rel:
            continue
        candidate = (root / rel).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        if candidate != root:
            paths.add(candidate)
    return paths


def _collect_submodule_dirs(git_bin: str, worktree_dir: Path) -> list[Path]:
    """Collect initialized submodule directories recursively (depth-first, cycle-safe)."""
    collected: list[Path] = []
    visited: set[Path] = {worktree_dir.resolve()}
    stack = sorted(_read_submodule_paths(worktree_dir, git_bin))
    while stack:
        sub_dir = stack.pop(0)
        if sub_dir in visited:
            continue
        visited.add(sub_dir)
        if not sub_dir.is_dir() or not (sub_dir / ".git").exists():
            continue
        collected.append(sub_dir)
        stack.extend(sorted(_read_submodule_paths(sub_dir, git_bin)))
    return collected


def _reset_one_repo(git_bin: str, repo_dir: Path, commit_sha: str, label: str) -> tuple[bool, str]:
    flags_ok, flags_err = _clear_index_flags(git_bin, repo_dir)
    if not flags_ok:
        return False, flags_err

    reset_proc = subprocess.run(
        _safe_git_cmd(git_bin, repo_dir, "reset", "--hard", commit_sha),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if reset_proc.returncode != 0:
        return False, f"Could not reset {label}: {reset_proc.stderr.strip()}"

    clean_proc = subprocess.run(
        _safe_git_cmd(git_bin, repo_dir, "clean", "-ffdx"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if clean_proc.returncode != 0:
        return False, f"Could not clean {label}: {clean_proc.stderr.strip()}"
    return True, ""


def _reset_worktree(git_bin: str, worktree_dir: Path, commit_sha: str) -> tuple[bool, str]:
    """Reset worktree and initialized submodules to clean commits, removing untracked/ignored files."""
    ok, err = _reset_one_repo(git_bin, worktree_dir, commit_sha, "worktree to PR HEAD")
    if not ok:
        return False, err

    # Clean initialized submodules too so leftover build output inside them does not fail the clean check.
    for sub_dir in _collect_submodule_dirs(git_bin, worktree_dir):
        sub_ok, sub_err = _reset_one_repo(git_bin, sub_dir, "HEAD", f"submodule {sub_dir.name}")
        if not sub_ok:
            return False, sub_err
    return True, ""


def _format_timeout(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        return f"{int(seconds // 60)}m"
    return f"{seconds:g}s"


def _run_with_heartbeat(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    heartbeat_fn: Callable[[], None] | None = None,
    interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    timeout_seconds: float | None = None,
) -> int:
    """Run a build/test subprocess with periodic heartbeats, timeout, and SIGTERM/SIGINT forwarding."""
    stop_event = threading.Event()
    thread: threading.Thread | None = None

    def _beat_loop() -> None:
        assert heartbeat_fn is not None
        while not stop_event.wait(max(0.01, interval_seconds)):
            if stop_event.is_set():
                return
            try:
                heartbeat_fn()
            except Exception as exc:  # pragma: no cover - defensive guard
                print(f"[pr-build] Heartbeat warning: {exc}", file=sys.stderr)

    def _stop_heartbeat() -> None:
        nonlocal thread
        stop_event.set()
        if thread is not None:
            thread.join(timeout=5.0)
            thread = None

    with watch_prs.trap_termination_signals() as received:
        proc = subprocess.Popen(cmd, env=env, start_new_session=True)
        timed_out = False
        try:
            if heartbeat_fn is not None:
                thread = threading.Thread(target=_beat_loop, name="pr-build-heartbeat", daemon=True)
                thread.start()
            deadline = (time.monotonic() + max(0.0, timeout_seconds)) if timeout_seconds is not None else None
            while True:
                if received:
                    _stop_heartbeat()
                    # Shorter than watch_prs._terminate_process_group (5s) so child processes
                    # are cleaned up before a parent SIGKILL arrives on headless timeout.
                    watch_prs._terminate_process_group(proc, grace_seconds=2.5)
                    print(
                        f"[pr-build] Build/test terminated by signal {received[0]}; stopped build process group.",
                        file=sys.stderr,
                    )
                    return 128 + received[0]
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    slice_wait = min(0.1, remaining)
                else:
                    slice_wait = 0.1
                try:
                    return proc.wait(timeout=slice_wait)
                except subprocess.TimeoutExpired:
                    continue

            if timed_out:
                _stop_heartbeat()
                label = _format_timeout(timeout_seconds if timeout_seconds is not None else 0.0)
                print(
                    f"[pr-build] Build/test timed out after {label}; terminating build process group.",
                    file=sys.stderr,
                )
                watch_prs._terminate_process_group(proc, grace_seconds=5.0)
                return 124
            return proc.returncode if proc.returncode is not None else 1
        finally:
            _stop_heartbeat()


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


_SKIP_DIRS = frozenset({".git", ".build", "DerivedData", "Pods", "Carthage", "SourcePackages", ".swiftpm"})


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


def _detect_project(
    worktree_dir: Path,
    project_path_override: str = "",
    *,
    prefer_xcode: bool = False,
) -> tuple[str, Path | None]:
    """Find what to build. A root Package.swift wins unless an Xcode scheme is configured (prefer_xcode)."""
    if project_path_override:
        return _validate_project_path(worktree_dir, project_path_override)

    if not prefer_xcode and (worktree_dir / "Package.swift").is_file():
        return "spm", worktree_dir / "Package.swift"

    workspaces: list[tuple[int, str, Path]] = []
    projects: list[tuple[int, str, Path]] = []
    packages: list[tuple[int, str, Path]] = []
    root = worktree_dir.resolve()
    submodule_dirs = _read_submodule_paths(root)
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        rel_parts = current.relative_to(root).parts
        depth = len(rel_parts)
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            if name in _SKIP_DIRS:
                continue
            full = current / name
            if submodule_dirs and full.resolve() in submodule_dirs:
                continue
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


def _runtime_version(runtime: str) -> tuple[int, ...]:
    """Parse `...SimRuntime.iOS-18-2` as (18, 2) so newer runtimes sort correctly."""
    match = re.search(r"iOS-([0-9]+(?:-[0-9]+)*)$", runtime)
    return tuple(int(part) for part in match.group(1).split("-")) if match else ()


def _simulator_specifier(entry: dict[str, Any]) -> str:
    """Prefer the UDID because several runtimes can share one device name."""
    udid = entry.get("udid")
    return f"id={udid}" if udid else f"name={entry['name']}"


def _detect_device_family(xcodebuild: str, kind: str, target: Path, scheme: str) -> str:
    """Return 'ipad' for iPad-only schemes (TARGETED_DEVICE_FAMILY = 2), otherwise 'iphone'."""
    flag = "-workspace" if kind == "workspace" else "-project"
    try:
        proc = subprocess.run(
            [xcodebuild, "-showBuildSettings", flag, str(target), "-scheme", scheme],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=60,
        )
    except (subprocess.TimeoutExpired, OSError):
        return "iphone"
    if proc.returncode != 0:
        return "iphone"

    families: list[set[str]] = []
    for raw_line in (proc.stdout or "").splitlines():
        line = raw_line.strip()
        if not line.startswith("TARGETED_DEVICE_FAMILY"):
            continue
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        if key.strip() != "TARGETED_DEVICE_FAMILY":
            continue
        tokens = {tok.strip().strip('"').strip("'").strip() for tok in val.split(",") if tok.strip()}
        tokens.discard("")
        if tokens:
            families.append(tokens)
    if families and any(f == {"2"} for f in families) and not any(f == {"1"} for f in families):
        return "ipad"
    return "iphone"


def _pick_ios_simulator(
    xcrun: str,
    *,
    preferred_family: str = "iphone",
    simulator_override: str = "",
) -> tuple[str, str]:
    """Return (device name, `-destination` specifier) for the newest matching iOS runtime, or empty strings."""
    wanted_name = ""
    if simulator_override:
        wanted_name = validators.sanitize_control_chars(simulator_override, limit=120).strip()
        if not wanted_name or "," in wanted_name:
            raise ValueError(f"Invalid simulator name: {simulator_override!r}")
    # xcodebuild reports the error itself if an override does not match an installed simulator.
    fallback = (wanted_name, f"name={wanted_name}") if wanted_name else ("", "")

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
        return fallback
    try:
        data = json.loads(proc.stdout or "{}")
    except (json.JSONDecodeError, ValueError):
        return fallback
    devices_map = data.get("devices")
    if not isinstance(devices_map, dict):
        return fallback

    ios_runtimes = [r for r in sorted(devices_map.keys(), key=_runtime_version, reverse=True) if "iOS" in r]
    preferred_token = "iPad" if preferred_family.lower() == "ipad" else "iPhone"
    # Search all iOS runtimes for the preferred device family before falling back to any simulator.
    for runtime in ios_runtimes:
        entries = devices_map.get(runtime)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and entry.get("isAvailable") and entry.get("name"):
                name = str(entry["name"])
                if name == wanted_name if wanted_name else preferred_token in name:
                    return name, _simulator_specifier(entry)
    if wanted_name:
        return fallback
    for runtime in ios_runtimes:
        entries = devices_map.get(runtime)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and entry.get("isAvailable") and entry.get("name"):
                return str(entry["name"]), _simulator_specifier(entry)
    return fallback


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
    simulator_override: str = "",
    device_family_override: str = "",
    data_dir: Path | None = None,
    lock_owner: str = "",
    heartbeat_interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    timeout_seconds: float | None = None,
) -> int:
    if kind == "none" or target is None:
        print("No Package.swift, .xcworkspace, or .xcodeproj found in worktree.", file=sys.stderr)
        return 2

    heartbeat_fn = _make_heartbeat_fn(data_dir, repo, pr_number, head_sha, lock_owner)
    effective_timeout = _load_build_timeout_seconds() if timeout_seconds is None else timeout_seconds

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
        return _run_with_heartbeat(
            cmd,
            heartbeat_fn=heartbeat_fn,
            interval_seconds=heartbeat_interval_seconds,
            timeout_seconds=effective_timeout,
        )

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

    sim_setting = simulator_override or notify.load_setting("SIMULATOR_NAME", "").strip()
    family_setting = (device_family_override or notify.load_setting("DEVICE_FAMILY", "auto")).strip().lower()
    if sim_setting:
        preferred_family = "iphone"
    elif family_setting in ("iphone", "ipad"):
        preferred_family = family_setting
    else:
        preferred_family = _detect_device_family(xcodebuild, kind, target, scheme)
    sim_name, sim_specifier = _pick_ios_simulator(simctl, preferred_family=preferred_family, simulator_override=sim_setting)
    if not sim_name:
        print("No available iOS Simulator found.", file=sys.stderr)
        return 2
    print(f"[pr-build] Selected simulator: {sim_name} [{sim_specifier}] (family: {preferred_family})", file=sys.stderr)

    derived_data = validators.resolve_derived_data_dir(cache_root, repo, pr_number)
    logs_dir = cache_root / "logs"
    derived_data.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    slug = validators.repo_slug(repo)
    result_bundle = logs_dir / f"{slug}-pr-{pr_number}-{head_sha[:7]}-{ts}-{uuid.uuid4().hex[:8]}.xcresult"

    flag = "-workspace" if kind == "workspace" else "-project"
    cmd = [
        xcodebuild,
        "test",
        flag,
        str(target),
        "-scheme",
        scheme,
        "-destination",
        f"platform=iOS Simulator,{sim_specifier}",
        "-derivedDataPath",
        str(derived_data),
        "-resultBundlePath",
        str(result_bundle),
        "CODE_SIGNING_ALLOWED=NO",
    ]
    print(f"[pr-build] Running: {' '.join(cmd)}", file=sys.stderr)
    return _run_with_heartbeat(
        cmd,
        heartbeat_fn=heartbeat_fn,
        interval_seconds=heartbeat_interval_seconds,
        timeout_seconds=effective_timeout,
    )


DEFAULT_SUBMODULE_TIMEOUT_SECONDS = 600.0


def _ensure_submodules(
    worktree_dir: Path,
    *,
    host: str,
    heartbeat_fn: Callable[[], None] | None = None,
    timeout_seconds: float = DEFAULT_SUBMODULE_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    """Initialize and update git submodules recursively for trusted PRs when .gitmodules is present."""
    if not (worktree_dir / ".gitmodules").is_file():
        return True, ""
    git_bin = shutil.which("git")
    if not git_bin:
        return False, "git not found on PATH (required for submodule update)."

    sub_env = os.environ.copy()
    if host:
        sub_env["GH_HOST"] = host
    sub_env["GIT_TERMINAL_PROMPT"] = "0"

    sync_cmd = _safe_git_cmd(git_bin, worktree_dir, "submodule", "sync", "--recursive")
    sync_proc = subprocess.run(
        sync_cmd,
        env=sub_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if sync_proc.returncode != 0:
        detail = sync_proc.stderr.strip() or "git submodule sync failed."
        return False, f"Could not sync submodules: {detail}"

    update_cmd = [
        git_bin,
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "protocol.file.allow=never",
        "-C",
        str(worktree_dir),
        "submodule",
        "update",
        "--init",
        "--recursive",
        "--force",
    ]
    print("[pr-build] Initializing and updating git submodules...", file=sys.stderr)
    rc = _run_with_heartbeat(
        update_cmd,
        env=sub_env,
        heartbeat_fn=heartbeat_fn,
        timeout_seconds=timeout_seconds,
    )
    if rc == 124:
        return False, f"Submodule update timed out after {_format_timeout(timeout_seconds)}."
    if rc != 0:
        return False, f"Could not initialize/update submodules (git exited {rc}). Check submodule access/credentials."
    return True, ""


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
            sp.add_argument("--simulator", default="", help="Optional iOS Simulator name override")
            sp.add_argument(
                "--device-family",
                choices=["auto", "iphone", "ipad"],
                default="",
                help="Optional simulator device family override (auto, iphone, or ipad)",
            )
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

        head_sha = str(pr_data.get("headRefOid") or args.sha)
        data_dir = (
            Path(args.data_dir).expanduser()
            if getattr(args, "data_dir", "")
            else notify.resolve_state_dir()
        )
        lock_owner = getattr(args, "lock_owner", "")
        heartbeat_fn = _make_heartbeat_fn(data_dir, args.repo, args.pr_number, head_sha, lock_owner)
        sub_ok, sub_err = _ensure_submodules(
            worktree_dir,
            host=args.host,
            heartbeat_fn=heartbeat_fn if args.command == "test" else None,
            timeout_seconds=min(_load_build_timeout_seconds(), DEFAULT_SUBMODULE_TIMEOUT_SECONDS),
        )
        if not sub_ok:
            print(f"[pr-build] {sub_err}", file=sys.stderr)
            return 1

        scheme = getattr(args, "scheme", "") or notify.load_setting("XCODE_SCHEME", "").strip()
        kind, target = _detect_project(worktree_dir, args.project_path, prefer_xcode=bool(scheme))
        if args.command == "list":
            return _run_list(kind, target)
        return _run_test(
            kind,
            target,
            worktree_dir=worktree_dir,
            cache_root=cache_root,
            repo=args.repo,
            pr_number=args.pr_number,
            head_sha=head_sha,
            scheme_override=args.scheme,
            simulator_override=args.simulator,
            device_family_override=args.device_family,
            data_dir=data_dir,
            lock_owner=lock_owner,
        )
    except (RuntimeError, json.JSONDecodeError, subprocess.TimeoutExpired, OSError) as exc:
        print(f"[pr-build] Error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"[pr-build] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
