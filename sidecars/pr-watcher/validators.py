#!/usr/bin/env python3
"""Input validation, trust checks, and metadata encoding helpers.

Stdlib-only and Python 3.9-compatible.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_PR_NUMBER_RE = re.compile(r"^[1-9][0-9]{0,9}$")
_POSITIVE_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")  # GitHub database IDs are 64-bit
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_SCHEME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,127}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]+")
_BAD_REF_CHARS_RE = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


def validate_github_host(host: str) -> str:
    value = str(host or "").strip()
    if not value or len(value) > 253 or ".." in value or not _HOST_RE.match(value):
        raise ValueError(f"Invalid GitHub host: {value!r}")
    return value


def validate_repo(repo: str) -> str:
    value = str(repo or "").strip()
    parts = value.split("/")
    if len(parts) != 2:
        raise ValueError(f"Invalid repository identifier (expected owner/repo): {value!r}")
    for part in parts:
        if not part or part in (".", "..") or not _REPO_SEGMENT_RE.match(part):
            raise ValueError(f"Invalid repository identifier: {value!r}")
    return value


def validate_pr_number(pr_number: str | int) -> str:
    value = str(pr_number if pr_number is not None else "").strip()
    if not _PR_NUMBER_RE.match(value):
        raise ValueError(f"Invalid pull request number: {value!r}")
    return value


def validate_positive_id(value: str | int, label: str = "id") -> str:
    text = str(value if value is not None else "").strip()
    if not _POSITIVE_ID_RE.match(text):
        raise ValueError(f"Invalid {label}: {text!r}")
    return text


def validate_sha(sha: str) -> str:
    value = str(sha or "").strip()
    if not _SHA_RE.match(value):
        raise ValueError(f"Invalid commit SHA: {value!r}")
    return value


def validate_git_ref(ref: str) -> str:
    value = str(ref or "").strip()
    if (
        not value
        or len(value) > 255
        or value.startswith(("-", "/"))
        or value.endswith(("/", ".", ".lock"))
        or ".." in value
        or "@{" in value
        or "//" in value
        or _BAD_REF_CHARS_RE.search(value)
    ):
        raise ValueError(f"Invalid git ref name: {value!r}")
    return value


def validate_scheme(scheme: str) -> str:
    value = str(scheme or "").strip()
    if not value or not _SCHEME_RE.match(value):
        raise ValueError(f"Invalid Xcode scheme name: {value!r}")
    return value


def sanitize_control_chars(value: Any, limit: int = 240) -> str:
    """Replace control and line-separator characters with spaces and truncate."""
    text = _CTRL_RE.sub(" ", str(value or "")).strip()
    return text[:limit]


def encode_prompt_metadata(data: dict[str, Any]) -> str:
    """Encode metadata as ASCII JSON with angle brackets escaped."""
    cleaned: dict[str, Any] = {}
    for key, val in data.items():
        if isinstance(val, str):
            cleaned[str(key)] = sanitize_control_chars(val, limit=300)
        else:
            cleaned[str(key)] = val
    encoded = json.dumps(cleaned, ensure_ascii=True, indent=2, sort_keys=True)
    return encoded.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def validate_allowed_target(
    host: str,
    repo: str,
    *,
    allowed_host: str,
    allowed_repos: list[str] | set[str],
    check_host: bool = True,
) -> tuple[str, str]:
    """Validate host/repo format and confirm they match configured settings."""
    clean_repo = validate_repo(repo)
    normalized_allowed = {validate_repo(r).lower() for r in allowed_repos if r.strip()}
    if not normalized_allowed:
        raise ValueError("WATCHED_REPOS is not configured; refusing repository access.")
    if clean_repo.lower() not in normalized_allowed:
        raise ValueError(f"Repository {clean_repo!r} is not listed in WATCHED_REPOS.")
    clean_host = ""
    if check_host:
        clean_host = validate_github_host(host)
        expected_host = validate_github_host(allowed_host)
        if clean_host.lower() != expected_host.lower():
            raise ValueError(f"Host {clean_host!r} does not match configured GITHUB_HOST {expected_host!r}.")
    return clean_host, clean_repo


def repo_slug(repo: str) -> str:
    return validate_repo(repo).replace("/", "__")


def resolve_worktree_dir(cache_root: Path, repo: str, pr_number: str | int) -> Path:
    slug = repo_slug(repo)
    num = validate_pr_number(pr_number)
    return cache_root / "worktrees" / f"{slug}-pr-{num}"


def resolve_derived_data_dir(cache_root: Path, repo: str, pr_number: str | int) -> Path:
    slug = repo_slug(repo)
    num = validate_pr_number(pr_number)
    return cache_root / "DerivedData" / f"{slug}-pr-{num}"


def resolve_bare_dir(state_dir: Path, repo: str) -> Path:
    return state_dir / "bare" / f"{repo_slug(repo)}.git"


def resolve_drafts_dir(state_dir: Path) -> Path:
    return state_dir / "drafts"


def is_trusted_pr(pr_data: dict[str, Any], trusted_authors: set[str]) -> tuple[bool, str]:
    """Return (trusted, reason) using strict checks on isCrossRepository and author."""
    if not isinstance(pr_data, dict):
        return False, "PR metadata is missing or invalid"
    is_cross = pr_data.get("isCrossRepository")
    if not isinstance(is_cross, bool):
        return False, "PR metadata missing isCrossRepository"
    author_obj = pr_data.get("author")
    login = author_obj.get("login") if isinstance(author_obj, dict) else None
    if not isinstance(login, str) or not login.strip():
        return False, "PR metadata missing author login"
    normalized_login = login.strip().lower()
    if not is_cross:
        return True, f"same-repository branch (@{login.strip()})"
    normalized_trusted = {a.strip().lstrip("@").lower() for a in trusted_authors if a.strip()}
    if normalized_login in normalized_trusted:
        return True, f"trusted author (@{login.strip()})"
    return False, f"cross-repository PR from unlisted author (@{login.strip()})"


def gh_env_for_host(host: str) -> dict[str, str]:
    env = os.environ.copy()
    if host and host != "github.com":
        env["GH_HOST"] = host
    return env


def fetch_pr_metadata(
    host: str,
    repo: str,
    pr_number: str | int,
    *,
    fields: str,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    """Fetch PR metadata via `gh pr view` using validated identifiers."""
    clean_host = validate_github_host(host)
    clean_repo = validate_repo(repo)
    clean_pr = validate_pr_number(pr_number)

    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("gh CLI not found on PATH.")

    cmd = [
        gh,
        "pr",
        "view",
        clean_pr,
        "--repo",
        f"{clean_host}/{clean_repo}",
        "--json",
        fields,
    ]
    try:
        proc = subprocess.run(
            cmd,
            env=gh_env_for_host(clean_host),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"gh pr view timed out after {timeout_seconds}s for {clean_repo}#{clean_pr}") from exc

    if proc.returncode != 0:
        raise RuntimeError(f"gh pr view failed for {clean_repo}#{clean_pr}: {proc.stderr.strip()}")
    try:
        data = json.loads(proc.stdout or "{}")
    except (json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError(f"gh pr view returned invalid JSON for {clean_repo}#{clean_pr}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"gh pr view returned unexpected JSON type for {clean_repo}#{clean_pr}")
    return data
