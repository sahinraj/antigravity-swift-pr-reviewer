#!/usr/bin/env python3
"""Validated configuration and state helper for Swift PR Auto-Reviewer.

Reads effective settings from environment -> config.env -> Antigravity config.json,
writes user overrides atomically to config.env (mode 0600, preserving symlinks),
and never prints WEBHOOK_URL values back in output.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

OPEN_PRS_CACHE_FILENAME = "open-prs-cache.json"
OPEN_PRS_LIMIT_PER_REPO = 100
OPEN_PRS_SCAN_WORKERS = 6
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")

WATCHER_DIR = Path(__file__).resolve().parents[1] / "sidecars" / "pr-watcher"
if str(WATCHER_DIR) not in sys.path:
    sys.path.insert(0, str(WATCHER_DIR))

import notify  # noqa: E402
import validators  # noqa: E402
import watch_prs  # noqa: E402

ALLOWED_REVIEW_MODES = ("dry-run", "draft", "comment")
ALLOWED_DEVICE_FAMILIES = ("auto", "iphone", "ipad")
ALLOWED_CHANNELS = ("macos", "slack", "teams")
_GH_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_PR_KEY_RE = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*)$")

SECRET_KEYS = frozenset({"WEBHOOK_URL"})
ALLOWED_KEYS = (
    "REVIEW_MODE",
    "NOTIFY_CHANNEL",
    "WEBHOOK_URL",
    "INCLUDE_DRAFTS",
    "REVIEWER_PAUSED",
    "SCHEDULE_DAYS",
    "SCHEDULE_START",
    "SCHEDULE_END",
    "SCHEDULE_TIMEZONE",
    "WATCHED_REPOS",
    "GITHUB_HOST",
    "GITHUB_USERNAME",
    "TRUSTED_AUTHORS",
    "XCODE_SCHEME",
    "DEVICE_FAMILY",
    "SIMULATOR_NAME",
    "MAX_PRS_PER_RUN",
    "BUILD_TIMEOUT_MINUTES",
    "REVIEW_TIMEOUT_MINUTES",
    "GH_TIMEOUT_SECONDS",
)
ALLOWED_KEYS_SET = frozenset(ALLOWED_KEYS)

# Written to config.env when a setting is cleared, so a value in config.json does not take over again.
CLEARED_VALUES: dict[str, str] = {
    "GITHUB_USERNAME": "(none)",
    "WEBHOOK_URL": "(none)",
    "TRUSTED_AUTHORS": "(none)",
    "XCODE_SCHEME": "auto",
    "SIMULATOR_NAME": "auto",
    "SCHEDULE_TIMEZONE": "local",
}

DEFAULTS: dict[str, str] = {
    "REVIEW_MODE": "draft",
    "NOTIFY_CHANNEL": "macos",
    "WEBHOOK_URL": "",
    "INCLUDE_DRAFTS": "false",
    "REVIEWER_PAUSED": "false",
    "SCHEDULE_DAYS": watch_prs.DEFAULT_SCHEDULE_DAYS,
    "SCHEDULE_START": watch_prs.DEFAULT_SCHEDULE_START,
    "SCHEDULE_END": watch_prs.DEFAULT_SCHEDULE_END,
    "SCHEDULE_TIMEZONE": "",
    "WATCHED_REPOS": "",
    "GITHUB_HOST": "github.com",
    "GITHUB_USERNAME": "",
    "TRUSTED_AUTHORS": "",
    "XCODE_SCHEME": "",
    "DEVICE_FAMILY": "auto",
    "SIMULATOR_NAME": "",
    "MAX_PRS_PER_RUN": "1",
    "BUILD_TIMEOUT_MINUTES": "180",
    "REVIEW_TIMEOUT_MINUTES": "45",
    "GH_TIMEOUT_SECONDS": "60",
}


def _check_safe_value(key: str, value: str) -> None:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{key} must not contain control characters or newlines.")
    if '"' in value:
        # Reject double quotes to keep _parse_env_file round-trips lossless.
        raise ValueError(f"{key} must not contain double quotes.")


def _validate_int_range(key: str, raw: str, *, minimum: int, maximum: int) -> str:
    stripped = raw.strip()
    if not stripped.isdigit():
        raise ValueError(f"{key} must be an integer between {minimum} and {maximum}.")
    num = int(stripped)
    if num < minimum or num > maximum:
        raise ValueError(f"{key} must be between {minimum} and {maximum}.")
    return str(num)


def _validate_login_list(key: str, raw: str, *, single: bool = False) -> str:
    stripped = raw.strip()
    if not stripped or stripped.lower() == "(none)":
        return ""
    items = [stripped] if single else [part.strip() for part in stripped.split(",") if part.strip()]
    cleaned: list[str] = []
    for item in items:
        login = item.lstrip("@").strip()
        if not login or login.lower() == "(none)":
            continue
        if not _GH_LOGIN_RE.match(login):
            raise ValueError(f"{key} contains an invalid GitHub handle: {item!r}.")
        cleaned.append(login)
    return ",".join(cleaned)


def validate_setting(key: str, raw_value: Any) -> str:
    """Validate and normalize one allowed setting key/value pair."""
    norm_key = str(key).strip().upper()
    if norm_key not in ALLOWED_KEYS_SET:
        raise ValueError(f"Unsupported setting key: {key!r}.")
    if raw_value is None:
        raw = ""
    elif isinstance(raw_value, bool):
        raw = "true" if raw_value else "false"
    else:
        raw = str(raw_value)

    _check_safe_value(norm_key, raw)
    stripped = raw.strip()

    if norm_key == "REVIEW_MODE":
        val = stripped.lower()
        if val not in ALLOWED_REVIEW_MODES:
            raise ValueError(f"REVIEW_MODE must be one of: {', '.join(ALLOWED_REVIEW_MODES)}.")
        return val

    if norm_key == "NOTIFY_CHANNEL":
        parts = [p.strip().lower() for p in stripped.split(",") if p.strip()]
        if not parts:
            raise ValueError("NOTIFY_CHANNEL must include at least one of: macos, slack, teams.")
        bad = [p for p in parts if p not in ALLOWED_CHANNELS]
        if bad:
            raise ValueError(f"NOTIFY_CHANNEL contains unsupported channel(s): {', '.join(bad)}.")
        deduped: list[str] = []
        for ch in parts:
            if ch not in deduped:
                deduped.append(ch)
        return ",".join(deduped)

    if norm_key == "WEBHOOK_URL":
        if not stripped or stripped.lower() == "(none)":
            return ""
        if any(ch.isspace() for ch in stripped):
            raise ValueError("WEBHOOK_URL must not contain whitespace.")
        if not stripped.startswith(("https://", "http://")):
            raise ValueError("WEBHOOK_URL must start with https:// or http://.")
        return stripped

    if norm_key in ("INCLUDE_DRAFTS", "REVIEWER_PAUSED"):
        val = stripped.lower()
        if val in ("true", "1", "yes"):
            return "true"
        if val in ("false", "0", "no", ""):
            return "false"
        raise ValueError(f"{norm_key} must be 'true' or 'false'.")

    if norm_key == "SCHEDULE_DAYS":
        return ",".join(watch_prs.parse_schedule_days(stripped))

    if norm_key == "SCHEDULE_START":
        _, norm = watch_prs.parse_schedule_time(stripped, allow_2400=False)
        return norm

    if norm_key == "SCHEDULE_END":
        _, norm = watch_prs.parse_schedule_time(stripped, allow_2400=True)
        return norm

    if norm_key == "SCHEDULE_TIMEZONE":
        if not stripped or stripped.lower() in ("local", "(none)"):
            return ""
        _, label = watch_prs.resolve_schedule_tz(stripped, fallback_to_local=False)
        return label

    if norm_key == "WATCHED_REPOS":
        parts = [p.strip() for p in stripped.split(",") if p.strip()]
        if not parts:
            raise ValueError("WATCHED_REPOS must not be empty. Unset it to use the App's list again.")
        return ",".join(validators.validate_repo(p) for p in parts)

    if norm_key == "GITHUB_HOST":
        return validators.validate_github_host(stripped or "github.com")

    if norm_key == "GITHUB_USERNAME":
        return _validate_login_list(norm_key, stripped, single=True)

    if norm_key == "TRUSTED_AUTHORS":
        return _validate_login_list(norm_key, stripped, single=False)

    if norm_key == "XCODE_SCHEME":
        if not stripped or stripped.lower() in ("auto", "(none)"):
            return ""
        return validators.validate_scheme(stripped)

    if norm_key == "DEVICE_FAMILY":
        val = (stripped or "auto").lower()
        if val not in ALLOWED_DEVICE_FAMILIES:
            raise ValueError(f"DEVICE_FAMILY must be one of: {', '.join(ALLOWED_DEVICE_FAMILIES)}.")
        return val

    if norm_key == "SIMULATOR_NAME":
        if not stripped or stripped.lower() in ("auto", "(none)"):
            return ""
        if "," in stripped or len(stripped) > 120:
            raise ValueError("SIMULATOR_NAME must be a single simulator name up to 120 characters.")
        return stripped

    if norm_key == "MAX_PRS_PER_RUN":
        return _validate_int_range(norm_key, stripped, minimum=1, maximum=10)

    if norm_key in ("BUILD_TIMEOUT_MINUTES", "REVIEW_TIMEOUT_MINUTES"):
        return _validate_int_range(norm_key, stripped, minimum=1, maximum=1440)

    if norm_key == "GH_TIMEOUT_SECONDS":
        return _validate_int_range(norm_key, stripped, minimum=5, maximum=600)

    raise ValueError(f"Unsupported setting key: {key!r}.")


def _resolve_source(key: str, env_vals: dict[str, str], agy_vals: dict[str, str]) -> str:
    if key == "WATCHED_REPOS":
        for src_name, candidate in (
            ("env", os.environ.get(key, "")),
            ("config.env", env_vals.get(key, "")),
            ("config.json", agy_vals.get(key, "")),
        ):
            stripped = candidate.strip()
            if stripped and not notify.is_placeholder_repos(stripped):
                return src_name
        return "default"

    if key in os.environ and os.environ[key] != "":
        return "env"
    legacy_unconfigured = notify.is_placeholder_repos(env_vals.get("WATCHED_REPOS", ""))
    if key in env_vals and env_vals[key] != "":
        if not (legacy_unconfigured and env_vals[key] == notify.LEGACY_V1_DEFAULTS.get(key)):
            return "config.env"
    if key in agy_vals and agy_vals[key] != "" and not notify._is_unset_sentinel(key, agy_vals[key]):
        return "config.json"
    return "default"


def get_snapshot(
    *,
    config_env_path: Path | None = None,
    agy_config_path: Path | None = None,
    state_dir: Path | None = None,
    include_remote_text: bool = True,
) -> dict[str, Any]:
    """Return masked settings, their sources, and tracked PR state entries."""
    env_path = config_env_path if config_env_path is not None else notify.CONFIG_ENV_PATH
    agy_path = agy_config_path if agy_config_path is not None else notify.AGY_CONFIG_PATH
    env_vals = notify._parse_env_file(env_path)
    agy_vals = notify._load_agy_sidecar_args(agy_path)

    orig_env, orig_agy = notify.CONFIG_ENV_PATH, notify.AGY_CONFIG_PATH
    notify.CONFIG_ENV_PATH = env_path
    notify.AGY_CONFIG_PATH = agy_path
    try:
        settings: dict[str, str] = {}
        sources: dict[str, str] = {}
        webhook_configured = False
        for key in ALLOWED_KEYS:
            val = notify.load_setting(key, DEFAULTS[key])
            sources[key] = _resolve_source(key, env_vals, agy_vals)
            if key in SECRET_KEYS:
                webhook_configured = bool(val.strip())
                settings[key] = ""
            else:
                settings[key] = val
        resolved_state_dir = state_dir if state_dir is not None else notify.resolve_state_dir()
    finally:
        notify.CONFIG_ENV_PATH = orig_env
        notify.AGY_CONFIG_PATH = orig_agy

    manual_run_queued, queued_prs = watch_prs._read_manual_triggers(resolved_state_dir / "meta.json")
    state_entries = list_tracked_prs(
        resolved_state_dir,
        github_host=settings.get("GITHUB_HOST", "github.com"),
        queued_prs=queued_prs,
    )
    watched_list = [r.strip() for r in settings.get("WATCHED_REPOS", "").split(",") if r.strip()]
    watched_set = {r.lower() for r in watched_list}
    open_cache = _load_open_prs_cache(resolved_state_dir)
    cache_host = str(open_cache.get("host") or "").lower()
    active_host = str(settings.get("GITHUB_HOST", "github.com") or "github.com").lower()
    same_host = cache_host == active_host
    open_prs_scanned_at = watch_prs._safe_int(open_cache.get("scanned_at"), 0) if same_host else 0
    raw_open_prs = open_cache.get("prs") if (same_host and isinstance(open_cache.get("prs"), list)) else []
    raw_open_errors = (
        open_cache.get("errors") if (same_host and isinstance(open_cache.get("errors"), list)) else []
    )
    raw_truncated = (
        open_cache.get("truncated_repos")
        if (same_host and isinstance(open_cache.get("truncated_repos"), list))
        else []
    )
    open_prs_truncated = [
        str(r) for r in raw_truncated if isinstance(r, str) and (not watched_set or r.lower() in watched_set)
    ]
    if include_remote_text:
        open_errors_out = [
            {"repo": str(e.get("repo", "")), "error": str(e.get("error", ""))}
            for e in raw_open_errors
            if isinstance(e, dict)
        ]
    else:
        open_errors_out = [
            {"repo": str(e.get("repo", ""))}
            for e in raw_open_errors
            if isinstance(e, dict) and e.get("repo")
        ]
    enriched_open_prs = _enrich_open_prs(
        raw_open_prs,
        state_entries,
        watched_repos=watched_list,
        queued_prs=queued_prs,
        github_host=settings.get("GITHUB_HOST", "github.com"),
        scanned_at=open_prs_scanned_at,
        include_remote_text=include_remote_text,
    )
    unified_entries = _merge_dashboard_entries(enriched_open_prs, state_entries)
    dashboard_summary = build_dashboard_summary(unified_entries, watched_repos=watched_list)
    schedule_status = watch_prs.evaluate_schedule(
        paused=settings["REVIEWER_PAUSED"].lower() in ("true", "1", "yes"),
        days_raw=settings["SCHEDULE_DAYS"],
        start_raw=settings["SCHEDULE_START"],
        end_raw=settings["SCHEDULE_END"],
        tz_name=settings["SCHEDULE_TIMEZONE"],
    )
    if watch_prs.find_agentapi():
        run_now_available = "sidecar"
    elif _can_run_headless():
        run_now_available = "headless"
    else:
        run_now_available = "queued"
    return {
        "settings": settings,
        "sources": sources,
        "webhook_configured": webhook_configured,
        "config_env_path": str(env_path),
        "state_dir": str(resolved_state_dir),
        "tracked_prs": state_entries,
        "open_prs": enriched_open_prs,
        "open_prs_scanned_at": open_prs_scanned_at,
        "open_prs_errors": open_errors_out,
        "open_prs_truncated": open_prs_truncated,
        "dashboard_summary": dashboard_summary,
        "schedule_status": schedule_status,
        "manual_run_queued": manual_run_queued,
        "queued_prs": queued_prs,
        "run_now_available": run_now_available,
        "generated_at": int(time.time()),
    }


def _safe_pr_url(github_host: str, repo: str, number: int) -> str:
    try:
        host = validators.validate_github_host(github_host or "github.com")
        clean_repo = validators.validate_repo(repo)
    except ValueError:
        return ""
    if number < 1:
        return ""
    return f"https://{host}/{clean_repo}/pull/{number}"


def _clean_display_text(raw: Any, limit: int = 200) -> str:
    text = str(raw or "")
    cleaned = "".join(ch if (ord(ch) >= 32 and ord(ch) != 127) else " " for ch in text)
    collapsed = " ".join(cleaned.split())
    return collapsed[:limit]


def _parse_iso_epoch(raw: Any) -> int:
    text = str(raw or "").strip()
    if not text:
        return 0
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return 0


def _open_prs_cache_path(state_dir: Path) -> Path:
    return state_dir / OPEN_PRS_CACHE_FILENAME


def _load_open_prs_cache(state_dir: Path) -> dict[str, Any]:
    path = _open_prs_cache_path(state_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _save_open_prs_cache(state_dir: Path, payload: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    target = _open_prs_cache_path(state_dir)
    fd, tmp_name = tempfile.mkstemp(prefix=".open-prs-cache-", suffix=".tmp", dir=str(state_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _gh_env(github_host: str = "") -> dict[str, str]:
    env = dict(os.environ)
    dirs = [d for d in env.get("PATH", "").split(os.pathsep) if d]
    dirs += [d for d in (*EXTRA_PATH, str(Path.home() / ".local" / "bin")) if d not in dirs]
    env["PATH"] = os.pathsep.join(dirs)
    if github_host and github_host != "github.com":
        env["GH_HOST"] = github_host
    return env


def _find_gh(env: dict[str, str] | None = None) -> str | None:
    search_path = env.get("PATH") if isinstance(env, dict) else _gh_env().get("PATH")
    return shutil.which("gh", path=search_path)


def _resolve_current_gh_user(github_host: str, configured_username: str, timeout_seconds: int) -> str:
    clean_cfg = configured_username.strip().lstrip("@")
    if clean_cfg and not notify._is_unset_sentinel("GITHUB_USERNAME", clean_cfg):
        return clean_cfg
    env = _gh_env(github_host)
    gh = _find_gh(env)
    if not gh:
        return ""
    try:
        proc = subprocess.run(
            [gh, "api", "user", "--jq", ".login"],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=min(max(timeout_seconds, 5), 15),
        )
        if proc.returncode == 0:
            login = (proc.stdout or "").strip().lstrip("@")
            if _GH_LOGIN_RE.match(login):
                return login
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def _fetch_requested_pr_numbers(
    gh: str,
    clean_host: str,
    clean_repo: str,
    env: dict[str, str],
    timeout_seconds: int,
) -> set[int]:
    cmd = [
        gh,
        "pr",
        "list",
        "--repo",
        f"{clean_host}/{clean_repo}",
        "--state",
        "open",
        "--search",
        "review-requested:@me",
        "--limit",
        str(OPEN_PRS_LIMIT_PER_REPO),
        "--json",
        "number",
    ]
    try:
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=min(max(timeout_seconds, 5), 30),
        )
        if proc.returncode != 0:
            return set()
        raw = json.loads(proc.stdout or "[]")
        if not isinstance(raw, list):
            return set()
        return {
            watch_prs._safe_int(entry.get("number"), 0)
            for entry in raw
            if isinstance(entry, dict) and watch_prs._safe_int(entry.get("number"), 0) > 0
        }
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return set()


def _fetch_repo_open_prs(
    gh: str,
    github_host: str,
    repo: str,
    *,
    current_user: str,
    timeout_seconds: int,
    scan_ts: int = 0,
) -> tuple[str, list[dict[str, Any]], str, bool]:
    clean_host = validators.validate_github_host(github_host or "github.com")
    clean_repo = validators.validate_repo(repo)
    env = _gh_env(clean_host)
    cmd = [
        gh,
        "pr",
        "list",
        "--repo",
        f"{clean_host}/{clean_repo}",
        "--state",
        "open",
        "--limit",
        str(OPEN_PRS_LIMIT_PER_REPO),
        "--json",
        "number,title,author,url,headRefOid,isDraft,reviewRequests,updatedAt,isCrossRepository",
    ]
    try:
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=min(max(timeout_seconds, 5), 30),
        )
    except subprocess.TimeoutExpired:
        return clean_repo, [], f"Timed out listing open PRs for {clean_repo}.", False
    except OSError as exc:
        return clean_repo, [], f"Could not run gh for {clean_repo}: {exc}", False
    if proc.returncode != 0:
        err_text = _clean_display_text(proc.stderr or f"gh exited {proc.returncode}", limit=200)
        return clean_repo, [], err_text, False
    try:
        raw_list = json.loads(proc.stdout or "[]")
    except (json.JSONDecodeError, ValueError):
        return clean_repo, [], f"Invalid JSON returned for {clean_repo}.", False
    if not isinstance(raw_list, list):
        return clean_repo, [], f"Unexpected response format for {clean_repo}.", False

    truncated = len(raw_list) >= OPEN_PRS_LIMIT_PER_REPO
    user_lower = current_user.lower()
    needs_team_lookup = False
    for pr in raw_list:
        if not isinstance(pr, dict):
            continue
        rr_raw = pr.get("reviewRequests") if isinstance(pr.get("reviewRequests"), list) else []
        for req in rr_raw:
            if not isinstance(req, dict):
                continue
            if not req.get("login") and (req.get("name") or req.get("slug")):
                needs_team_lookup = True
                break
        if needs_team_lookup:
            break
    team_requested_nums: set[int] = set()
    if raw_list and (needs_team_lookup or not user_lower):
        team_requested_nums = _fetch_requested_pr_numbers(gh, clean_host, clean_repo, env, timeout_seconds)

    effective_ts = scan_ts or int(time.time())
    items: list[dict[str, Any]] = []
    for pr in raw_list:
        if not isinstance(pr, dict):
            continue
        number = watch_prs._safe_int(pr.get("number"), 0)
        if number < 1:
            continue
        author_obj = pr.get("author")
        author = _clean_display_text(author_obj.get("login", "") if isinstance(author_obj, dict) else "", limit=80)
        rr_raw = pr.get("reviewRequests") if isinstance(pr.get("reviewRequests"), list) else []
        review_requests: list[str] = []
        requested_me = number in team_requested_nums
        for req in rr_raw:
            if not isinstance(req, dict):
                continue
            label = _clean_display_text(req.get("login") or req.get("slug") or req.get("name") or "", limit=80)
            if label:
                review_requests.append(label)
                if user_lower and label.lower() == user_lower:
                    requested_me = True
        items.append(
            {
                "pr_key": f"{clean_repo}#{number}",
                "repo": clean_repo,
                "number": number,
                "title": _clean_display_text(pr.get("title", ""), limit=200),
                "url": _safe_pr_url(clean_host, clean_repo, number),
                "author": author,
                "head_sha": _clean_display_text(pr.get("headRefOid", ""), limit=64),
                "is_draft": bool(pr.get("isDraft", False)),
                "is_cross_repo": bool(pr.get("isCrossRepository", False)),
                "review_requests": review_requests,
                "has_reviewers": bool(review_requests),
                "requested_me": requested_me,
                "authored_by_me": bool(user_lower and author.lower() == user_lower),
                "updated_at": _parse_iso_epoch(pr.get("updatedAt", "")),
                "scanned_at": effective_ts,
                "pr_state": "OPEN",
            }
        )
    return clean_repo, items, "", truncated


def scan_open_prs(
    *,
    config_env_path: Path | None = None,
    agy_config_path: Path | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """Query GitHub via gh for all open PRs across WATCHED_REPOS and cache the result."""
    gh = _find_gh()
    if not gh:
        raise RuntimeError("gh CLI not found on PATH (checked Homebrew paths too). Install GitHub CLI and run `gh auth login`.")

    env_path = config_env_path if config_env_path is not None else notify.CONFIG_ENV_PATH
    agy_path = agy_config_path if agy_config_path is not None else notify.AGY_CONFIG_PATH
    orig_env, orig_agy = notify.CONFIG_ENV_PATH, notify.AGY_CONFIG_PATH
    notify.CONFIG_ENV_PATH = env_path
    notify.AGY_CONFIG_PATH = agy_path
    try:
        github_host = validators.validate_github_host(notify.load_setting("GITHUB_HOST", "github.com") or "github.com")
        watched_raw = notify.load_watched_repos()
        watched = [validators.validate_repo(r.strip()) for r in watched_raw.split(",") if r.strip()]
        configured_username = notify.load_setting("GITHUB_USERNAME", "")
        gh_timeout = watch_prs._safe_int(notify.load_setting("GH_TIMEOUT_SECONDS", "60"), 60)
        resolved_dir = state_dir if state_dir is not None else notify.resolve_state_dir()
    finally:
        notify.CONFIG_ENV_PATH = orig_env
        notify.AGY_CONFIG_PATH = orig_agy

    now_ts = int(time.time())
    if not watched:
        payload: dict[str, Any] = {
            "scanned_at": now_ts,
            "host": github_host,
            "current_user": "",
            "prs": [],
            "errors": [],
            "truncated_repos": [],
        }
        _save_open_prs_cache(resolved_dir, payload)
        return payload

    # Deduplicate watched repos case-insensitively while preserving order.
    deduped: list[str] = []
    seen: set[str] = set()
    for repo in watched:
        if repo.lower() not in seen:
            seen.add(repo.lower())
            deduped.append(repo)

    prev_cache = _load_open_prs_cache(resolved_dir)
    prev_by_repo: dict[str, list[dict[str, Any]]] = {}
    prev_truncated: set[str] = set()
    if str(prev_cache.get("host") or "").lower() == github_host.lower():
        prev_scanned_at = watch_prs._safe_int(prev_cache.get("scanned_at"), 0)
        if isinstance(prev_cache.get("prs"), list):
            for entry in prev_cache["prs"]:
                if not isinstance(entry, dict):
                    continue
                rname = str(entry.get("repo") or "").lower()
                if not rname:
                    continue
                preserved = dict(entry)
                if not watch_prs._safe_int(preserved.get("scanned_at"), 0) and prev_scanned_at:
                    preserved["scanned_at"] = prev_scanned_at
                prev_by_repo.setdefault(rname, []).append(preserved)
        if isinstance(prev_cache.get("truncated_repos"), list):
            prev_truncated = {str(r).lower() for r in prev_cache["truncated_repos"] if isinstance(r, str)}

    current_user = _resolve_current_gh_user(github_host, configured_username, gh_timeout)
    all_prs: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    truncated_repos: list[str] = []
    max_workers = min(OPEN_PRS_SCAN_WORKERS, max(1, len(deduped)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [
            pool.submit(
                _fetch_repo_open_prs,
                gh,
                github_host,
                repo,
                current_user=current_user,
                timeout_seconds=gh_timeout,
                scan_ts=now_ts,
            )
            for repo in deduped
        ]
        for fut in concurrent.futures.as_completed(futures):
            repo_name, repo_prs, err, is_truncated = fut.result()
            if err:
                errors.append({"repo": repo_name, "error": err})
                all_prs.extend(prev_by_repo.get(repo_name.lower(), []))
                if repo_name.lower() in prev_truncated:
                    truncated_repos.append(repo_name)
            else:
                all_prs.extend(repo_prs)
                if is_truncated:
                    truncated_repos.append(repo_name)

    all_prs.sort(key=lambda item: (-watch_prs._safe_int(item.get("updated_at"), 0), str(item.get("pr_key", ""))))
    errors.sort(key=lambda item: item["repo"].lower())
    truncated_repos.sort(key=str.lower)
    payload = {
        "scanned_at": now_ts,
        "host": github_host,
        "current_user": current_user,
        "prs": all_prs,
        "errors": errors,
        "truncated_repos": truncated_repos,
    }
    _save_open_prs_cache(resolved_dir, payload)
    return payload


def _enrich_open_prs(
    raw_open_prs: list[Any],
    state_entries: list[dict[str, Any]],
    *,
    watched_repos: list[str],
    queued_prs: list[str],
    github_host: str,
    scanned_at: int = 0,
    include_remote_text: bool = True,
) -> list[dict[str, Any]]:
    watched_set = {r.lower() for r in watched_repos if r}
    queued_set = {q.lower() for q in queued_prs}
    state_by_key = {str(item.get("pr_key") or "").lower(): item for item in state_entries}
    enriched: list[dict[str, Any]] = []
    for raw in raw_open_prs:
        if not isinstance(raw, dict):
            continue
        repo = str(raw.get("repo") or "")
        number = watch_prs._safe_int(raw.get("number"), 0)
        if not repo or number < 1:
            continue
        if watched_set and repo.lower() not in watched_set:
            continue
        pr_key = f"{repo}#{number}"
        st_item = state_by_key.get(pr_key.lower())
        item_scanned_at = watch_prs._safe_int(raw.get("scanned_at"), 0) or scanned_at

        # Prefer a newer CLOSED/MERGED lifecycle state from state.json over an older scan.
        if st_item is not None:
            st_lifecycle = str(st_item.get("pr_state") or "OPEN").upper()
            if st_lifecycle in ("CLOSED", "MERGED"):
                closed_ts = max(
                    watch_prs._safe_int(st_item.get("closed_at"), 0),
                    watch_prs._safe_int(st_item.get("updated_at"), 0),
                )
                if closed_ts >= item_scanned_at and closed_ts > 0:
                    continue

        rr_raw = raw.get("review_requests")
        review_requests = [str(r) for r in rr_raw if isinstance(r, str)] if isinstance(rr_raw, list) else []
        has_reviewers = bool(raw.get("has_reviewers", bool(review_requests)))
        raw_sha = _clean_display_text(raw.get("head_sha", ""), limit=64)

        status = ""
        stale_review = False
        last_reviewed_sha = ""
        last_review_status = ""
        attempts = 0
        error_text = ""
        gave_up = False
        state_updated_at = 0
        if st_item is not None:
            st_status = str(st_item.get("status", ""))
            st_sha = _clean_display_text(st_item.get("head_sha", ""), limit=64)
            state_updated_at = watch_prs._safe_int(st_item.get("updated_at"), 0)
            if st_status and raw_sha and st_sha and raw_sha.lower() != st_sha.lower():
                stale_review = True
                last_reviewed_sha = st_sha
                last_review_status = st_status
            else:
                status = st_status
                attempts = watch_prs._safe_int(st_item.get("attempts"), 0)
                error_text = str(st_item.get("error", ""))[:240]
                gave_up = bool(st_item.get("gave_up", False))

        entry: dict[str, Any] = {
            "pr_key": pr_key,
            "repo": repo,
            "number": number,
            "url": _safe_pr_url(github_host, repo, number),
            "head_sha": raw_sha,
            "is_draft": bool(raw.get("is_draft", False)),
            "is_cross_repo": bool(raw.get("is_cross_repo", False)),
            "has_reviewers": has_reviewers,
            "requested_me": bool(raw.get("requested_me", False)),
            "authored_by_me": bool(raw.get("authored_by_me", False)),
            "pr_state": "OPEN",
            "status": status,
            "stale_review": stale_review,
            "last_reviewed_sha": last_reviewed_sha,
            "last_review_status": last_review_status,
            "attempts": attempts,
            "updated_at": watch_prs._safe_int(raw.get("updated_at"), 0) or state_updated_at,
            "state_updated_at": state_updated_at,
            "error": error_text,
            "gave_up": gave_up,
            "queued": pr_key.lower() in queued_set,
            "tracked": st_item is not None,
        }
        if include_remote_text:
            entry["title"] = _clean_display_text(raw.get("title", ""), limit=200)
            entry["author"] = _clean_display_text(raw.get("author", ""), limit=80)
            entry["review_requests"] = review_requests
        enriched.append(entry)
    enriched.sort(key=lambda item: (-watch_prs._safe_int(item.get("updated_at"), 0), item["pr_key"]))
    return enriched


def _merge_dashboard_entries(
    open_prs: list[dict[str, Any]],
    state_entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    seen = {str(item.get("pr_key") or "").lower() for item in open_prs}
    merged = list(open_prs)
    for item in state_entries:
        key = str(item.get("pr_key") or "").lower()
        if key in seen:
            continue
        merged.append({**item, "tracked": True})
    return merged


def build_dashboard_summary(
    entries: list[dict[str, Any]],
    *,
    watched_repos: list[str] | None = None,
) -> dict[str, Any]:
    counts = {
        "total": len(entries),
        "open": 0,
        "requested": 0,
        "pending": 0,
        "clean": 0,
        "attention": 0,
        "queued": 0,
        "closed_merged": 0,
    }
    repos: set[str] = {r for r in (watched_repos or []) if r}
    for item in entries:
        repo = str(item.get("repo") or "")
        if repo:
            repos.add(repo)
        pr_state = str(item.get("pr_state") or "OPEN").upper()
        status = str(item.get("status") or "").lower()
        if item.get("queued"):
            counts["queued"] += 1
        if pr_state in ("CLOSED", "MERGED"):
            counts["closed_merged"] += 1
            continue
        if pr_state == "OPEN":
            counts["open"] += 1
            if item.get("requested_me"):
                counts["requested"] += 1
            if status == "pending":
                counts["pending"] += 1
            elif status == "clean":
                counts["clean"] += 1
            elif status in ("issues", "blocked", "failed"):
                counts["attention"] += 1
    return {**counts, "repos": sorted(repos, key=str.lower)}


def list_tracked_prs(
    state_dir: Path,
    *,
    github_host: str = "github.com",
    queued_prs: list[str] | None = None,
) -> list[dict[str, Any]]:
    state_path = state_dir / "state.json"
    state = watch_prs.load_state(state_path, backup_corrupt=False)
    queued_set = {q.lower() for q in (queued_prs or [])}
    items: list[dict[str, Any]] = []
    for pr_key, entry in state.items():
        if not isinstance(entry, dict):
            continue
        repo = ""
        number = 0
        url = ""
        match = _PR_KEY_RE.match(pr_key)
        if match:
            repo = match.group(1)
            number = int(match.group(2))
            url = _safe_pr_url(github_host, repo, number)
        items.append(
            {
                "pr_key": pr_key,
                "repo": repo,
                "number": number,
                "url": url,
                "head_sha": str(entry.get("head_sha", "")),
                "status": str(entry.get("status", "")),
                "pr_state": str(entry.get("pr_state", "OPEN")),
                "attempts": watch_prs._safe_int(entry.get("attempts"), 0),
                "updated_at": watch_prs._safe_int(entry.get("updated_at"), 0),
                "closed_at": watch_prs._safe_int(entry.get("closed_at"), 0),
                "error": str(entry.get("error", ""))[:240],
                "gave_up": bool(entry.get("gave_up", False)),
                "queued": pr_key.lower() in queued_set,
            }
        )
    items.sort(key=lambda item: (-item["updated_at"], item["pr_key"]))
    return items


def _write_env_updates(
    updates: dict[str, str],
    *,
    unset_keys: set[str] | None = None,
    config_env_path: Path | None = None,
) -> Path:
    env_path = config_env_path if config_env_path is not None else notify.CONFIG_ENV_PATH
    target_path = env_path.resolve() if env_path.exists() or env_path.is_symlink() else env_path
    target_path.parent.mkdir(parents=True, exist_ok=True)
    remove_set = unset_keys or set()

    existing_lines: list[str] = []
    if target_path.is_file():
        existing_lines = target_path.read_text(encoding="utf-8").splitlines(keepends=True)

    written: set[str] = set()
    new_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        matched_key = ""
        if stripped and not stripped.startswith("#"):
            body = stripped[len("export "):].strip() if stripped.startswith("export ") else stripped
            if "=" in body:
                candidate = body.split("=", 1)[0].strip()
                if candidate in updates or candidate in remove_set:
                    matched_key = candidate
        if matched_key:
            if matched_key in remove_set:
                continue
            new_lines.append(f'{matched_key}="{updates[matched_key]}"\n')
            written.add(matched_key)
        else:
            new_lines.append(line if line.endswith("\n") else f"{line}\n")

    if not new_lines:
        new_lines.append("# Swift PR Auto-Reviewer configuration (parsed as data; mode 600)\n")
    for key, val in updates.items():
        if key not in written:
            new_lines.append(f'{key}="{val}"\n')

    fd, tmp_name = tempfile.mkstemp(prefix=f"{target_path.name}.", suffix=".tmp", dir=str(target_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.writelines(new_lines)
        os.chmod(tmp_name, 0o600)
        Path(tmp_name).replace(target_path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return target_path


def _require_interactive() -> None:
    if os.environ.get(watch_prs.UNATTENDED_ENV):
        raise ValueError("Settings are read-only during an automated review.")


def overridden_keys(saved_keys: list[str], sources: dict[str, str]) -> list[str]:
    """Return saved keys whose config.env value is not the one in effect (e.g. an environment variable wins)."""
    return [key for key in sorted(saved_keys) if sources.get(key) in ("env", "config.json")]


def overridden_message(keys: list[str], sources: dict[str, str]) -> str:
    details = ", ".join(f"{key} ({sources[key]})" for key in keys)
    return f"Saved, but another value is still in effect for: {details}."


def apply_updates(
    raw_updates: dict[str, Any],
    *,
    config_env_path: Path | None = None,
) -> dict[str, str]:
    """Validate and atomically save allowed settings to config.env."""
    _require_interactive()
    if not isinstance(raw_updates, dict) or not raw_updates:
        raise ValueError("Provide at least one setting to update.")
    validated: dict[str, str] = {}
    for key, val in raw_updates.items():
        norm_key = str(key).strip().upper()
        validated[norm_key] = validate_setting(norm_key, val) or CLEARED_VALUES.get(norm_key, "")
    if "SCHEDULE_START" in validated or "SCHEDULE_END" in validated:
        env_path = config_env_path if config_env_path is not None else notify.CONFIG_ENV_PATH
        orig_env = notify.CONFIG_ENV_PATH
        notify.CONFIG_ENV_PATH = env_path
        try:
            eff_start = validated.get("SCHEDULE_START") or notify.load_setting("SCHEDULE_START", DEFAULTS["SCHEDULE_START"])
            eff_end = validated.get("SCHEDULE_END") or notify.load_setting("SCHEDULE_END", DEFAULTS["SCHEDULE_END"])
        finally:
            notify.CONFIG_ENV_PATH = orig_env
        try:
            s_min, _ = watch_prs.parse_schedule_time(eff_start, allow_2400=False)
            e_min, _ = watch_prs.parse_schedule_time(eff_end, allow_2400=True)
        except ValueError:
            s_min, e_min = -1, -2
        if s_min == e_min:
            raise ValueError("SCHEDULE_START and SCHEDULE_END must be different times (use 00:00 and 24:00 for all day).")
    _write_env_updates(validated, config_env_path=config_env_path)
    return validated


def unset_settings(keys: list[str], *, config_env_path: Path | None = None) -> list[str]:
    _require_interactive()
    norm_keys: list[str] = []
    for raw in keys:
        key = str(raw).strip().upper()
        if key not in ALLOWED_KEYS_SET:
            raise ValueError(f"Unsupported setting key: {raw!r}.")
        if key not in norm_keys:
            norm_keys.append(key)
    if not norm_keys:
        raise ValueError("Provide at least one setting key to unset.")
    _write_env_updates({}, unset_keys=set(norm_keys), config_env_path=config_env_path)
    return norm_keys


def _pending_ttl() -> int:
    minutes = watch_prs._parse_positive_int(
        notify.load_setting("REVIEW_TIMEOUT_MINUTES", DEFAULTS["REVIEW_TIMEOUT_MINUTES"]),
        watch_prs.DEFAULT_REVIEW_TIMEOUT_MINUTES,
    )
    return max(watch_prs.DEFAULT_STALE_LOCK_SECONDS, minutes * 60 + 600)


def reset_pr_state(pr_key: str, *, state_dir: Path | None = None) -> bool:
    """Forget the last review of a PR but keep tracking it, so the next poll reviews its current commit.

    The entry must stay: GitHub drops the review request after a COMMENT review, so state.json may be the
    only place the PR is still listed.
    """
    _require_interactive()
    match = _PR_KEY_RE.match(pr_key.strip())
    if not match:
        raise ValueError("PR key must be in owner/repo#number format.")
    clean_key = f"{match.group(1)}#{match.group(2)}"
    resolved_dir = state_dir if state_dir is not None else notify.resolve_state_dir()
    state_path = resolved_dir / "state.json"
    if not state_path.is_file():
        return False
    with watch_prs._lock_guard(state_path):
        latest = watch_prs.load_state(state_path, backup_corrupt=False)
        entry = latest.get(clean_key)
        if not isinstance(entry, dict):
            return False
        if entry.get("status") == "pending" and not watch_prs.is_pending_expired(entry, pending_ttl=_pending_ttl()):
            raise ValueError(f"{clean_key} is being reviewed right now. Try again when the review finishes.")
        latest[clean_key] = {
            "head_sha": "",
            "status": "",
            "attempts": 0,
            "pr_state": "OPEN",
            "updated_at": int(time.time()),
        }
        watch_prs.save_state(state_path, latest)
    return True


def send_test_notification(
    repo: str = "",
    *,
    config_env_path: Path | None = None,
    agy_config_path: Path | None = None,
) -> dict[str, Any]:
    _require_interactive()
    env_path = config_env_path if config_env_path is not None else notify.CONFIG_ENV_PATH
    agy_path = agy_config_path if agy_config_path is not None else notify.AGY_CONFIG_PATH
    orig_env, orig_agy = notify.CONFIG_ENV_PATH, notify.AGY_CONFIG_PATH
    notify.CONFIG_ENV_PATH = env_path
    notify.AGY_CONFIG_PATH = agy_path
    try:
        host = notify.load_setting("GITHUB_HOST", "github.com").strip() or "github.com"
        watched = [r.strip() for r in notify.load_watched_repos().split(",") if r.strip()]
        target_repo = repo.strip() or (watched[0] if watched else "")
        if not target_repo:
            raise ValueError("WATCHED_REPOS is not configured yet.")
        clean_host, clean_repo = notify.validate_configured_target(host, target_repo, check_host=True)
        channel_str = notify.load_setting("NOTIFY_CHANNEL", "macos")
        webhook_url = notify.load_setting("WEBHOOK_URL", "")
        channels = [c.strip() for c in channel_str.split(",") if c.strip()]
        results = notify.dispatch(
            channels=channels,
            status="clean",
            repo=clean_repo,
            pr="1",
            title="Live Settings Test",
            url=f"https://{clean_host}/{clean_repo}/pull/1",
            summary="Notification check from Swift PR Auto-Reviewer settings.",
            webhook_url=webhook_url,
        )
        return {"repo": clean_repo, "channels": results, "ok": any(results.values())}
    finally:
        notify.CONFIG_ENV_PATH = orig_env
        notify.AGY_CONFIG_PATH = orig_agy


def trigger_run_now(
    pr_key: str = "",
    *,
    config_env_path: Path | None = None,
    agy_config_path: Path | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """Trigger an immediate check or single-PR re-review, bypassing pause/schedule once.

    Launches watch_prs.py in the background when agentapi or agy is on PATH; otherwise
    queues a one-time request in STATE_DIR/meta.json for the next sidecar poll.
    """
    _require_interactive()
    env_path = config_env_path if config_env_path is not None else notify.CONFIG_ENV_PATH
    agy_path = agy_config_path if agy_config_path is not None else notify.AGY_CONFIG_PATH
    orig_env, orig_agy = notify.CONFIG_ENV_PATH, notify.AGY_CONFIG_PATH
    notify.CONFIG_ENV_PATH = env_path
    notify.AGY_CONFIG_PATH = agy_path
    try:
        watched_raw = notify.load_watched_repos()
        watched = [r.strip() for r in watched_raw.split(",") if r.strip()]
        if not watched:
            raise ValueError("WATCHED_REPOS is not configured yet.")
        resolved_dir = state_dir if state_dir is not None else notify.resolve_state_dir()
    finally:
        notify.CONFIG_ENV_PATH = orig_env
        notify.AGY_CONFIG_PATH = orig_agy

    clean_key = ""
    if pr_key.strip():
        raw_repo, _, clean_key = watch_prs._validate_pr_key(pr_key)
        watched_map = {r.lower(): r for r in watched}
        if raw_repo.lower() not in watched_map:
            raise ValueError(f"Repository '{raw_repo}' is not listed in WATCHED_REPOS.")
        clean_key = f"{watched_map[raw_repo.lower()]}#{clean_key.split('#', 1)[1]}"
        # Reset before launching/queuing so a currently active review refuses cleanly.
        reset_pr_state(clean_key, state_dir=resolved_dir)

    resolved_dir.mkdir(parents=True, exist_ok=True)
    meta_path = resolved_dir / "meta.json"
    if _is_review_lock_active(resolved_dir):
        watch_prs._enqueue_manual_trigger(meta_path, clean_key)
        target_label = clean_key or "a one-time run"
        msg = f"Another review is running right now — queued {target_label} for the next cycle."
        return {
            "started": False,
            "queued": True,
            "mode": "queued",
            "pr_key": clean_key,
            "log_path": "",
            "message": msg,
        }

    if watch_prs.find_agentapi():
        mode = "sidecar"
    elif _can_run_headless():
        mode = "headless"
    else:
        mode = ""

    if mode:
        cmd = [
            sys.executable,
            str(WATCHER_DIR / "watch_prs.py"),
            "--mode",
            mode,
            "--ignore-schedule",
            "--data-dir",
            str(resolved_dir),
        ]
        if clean_key:
            cmd.extend(["--only-pr", clean_key])
        log_path = resolved_dir / "manual-run.log"
        child_env = os.environ.copy()
        child_env.setdefault("STATE_DIR", str(resolved_dir))
        with log_path.open("a", encoding="utf-8") as log_handle:
            log_handle.write(f"\n--- Manual trigger ({mode}) {clean_key or 'all'} @ {int(time.time())} ---\n")
            log_handle.flush()
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=log_handle,
                env=child_env,
                start_new_session=True,
                close_fds=True,
            )
        target_label = clean_key or "watched repos"
        return {
            "started": True,
            "queued": False,
            "mode": mode,
            "pr_key": clean_key,
            "log_path": str(log_path),
            "message": f"Started {mode} review check for {target_label}. Log: {log_path}",
        }

    watch_prs._enqueue_manual_trigger(meta_path, clean_key)

    if clean_key:
        msg = (
            f"Reset {clean_key} and queued it for the watcher (bypasses pause and schedule once). "
            "The settings panel runs outside the watcher process — in the Antigravity App it starts "
            "within ~1 minute; in headless launchd mode it runs on the next hourly poll."
        )
    else:
        msg = (
            "Queued a one-time run for the watcher (bypasses pause and schedule once). "
            "The settings panel runs outside the watcher process — in the Antigravity App it starts "
            "within ~1 minute; in headless launchd mode it runs on the next hourly poll."
        )
    return {
        "started": False,
        "queued": True,
        "mode": "queued",
        "pr_key": clean_key,
        "log_path": "",
        "message": msg,
    }


def _headless_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / "com.sahinraj.swift-pr-reviewer.plist"


def _can_run_headless() -> bool:
    return bool(shutil.which("agy")) and _headless_plist_path().is_file()


def _is_review_lock_active(state_dir: Path) -> bool:
    lock_path = state_dir / "review.lock"
    if not lock_path.is_file():
        return False
    info = watch_prs._read_lock_info(lock_path)
    if not info:
        return False
    acquired_at = watch_prs._safe_float(info.get("acquired_at"), 0.0)
    ttl = max(_pending_ttl(), watch_prs._safe_int(info.get("ttl"), 0))
    return acquired_at > 0 and (time.time() - acquired_at) < ttl


def format_snapshot_text(snap: dict[str, Any]) -> str:
    lines = ["Swift PR Auto-Reviewer settings (effective):"]
    sched = snap.get("schedule_status")
    if isinstance(sched, dict) and sched.get("message"):
        lines.append(f"Status: {sched['message']}")
        for warning in sched.get("warnings") or []:
            lines.append(f"Warning: {warning}")
    if snap.get("manual_run_queued"):
        lines.append("Pending manual run: queued (~1 min in App, hourly in headless)")
    queued_prs = snap.get("queued_prs") or []
    if queued_prs:
        lines.append(f"Queued PR re-reviews: {', '.join(queued_prs)}")
    settings = snap["settings"]
    sources = snap["sources"]
    for key in ALLOWED_KEYS:
        if key in SECRET_KEYS:
            display = "(configured)" if snap.get("webhook_configured") else "(not set)"
        else:
            display = settings.get(key, "") or "(unset)"
        lines.append(f"- {key}: {display} [{sources.get(key, 'default')}]")
    tracked = snap.get("tracked_prs") or []
    if tracked:
        lines.append("")
        lines.append(f"Tracked PRs ({len(tracked)}):")
        for item in tracked[:15]:
            sha = item["head_sha"][:7] if item["head_sha"] else "-"
            lines.append(f"- {item['pr_key']} @ {sha} ({item['status'] or item['pr_state']})")
    open_prs = snap.get("open_prs") or []
    if snap.get("open_prs_scanned_at"):
        lines.append("")
        lines.append(f"Open PRs on GitHub ({len(open_prs)}):")
        for item in open_prs[:15]:
            if item.get("requested_me"):
                tag = "review requested"
            elif item.get("authored_by_me"):
                tag = "your PR"
            elif item.get("has_reviewers"):
                tag = "reviewer assigned"
            else:
                tag = "no reviewer"
            if item.get("stale_review"):
                status_label = "new commits since review"
            else:
                status_label = item.get("status") or "not reviewed"
            lines.append(f"- {item['pr_key']} [{status_label}, {tag}]")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live settings helper for Swift PR Auto-Reviewer.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("show", help="Show effective settings (WEBHOOK_URL masked)")

    p_set = sub.add_parser("set", help="Set one or more KEY=VALUE overrides in config.env")
    p_set.add_argument("pairs", nargs="+", help="KEY=VALUE pairs")

    p_unset = sub.add_parser("unset", help="Remove one or more key overrides from config.env")
    p_unset.add_argument("keys", nargs="+", help="Setting keys")

    sub.add_parser("list-state", help="List tracked PR entries in state.json")
    sub.add_parser("scan-open-prs", help="Scan GitHub for all open PRs across WATCHED_REPOS")

    p_reset = sub.add_parser("reset-pr", help="Forget the last review of a tracked PR so the next poll reviews it again")
    p_reset.add_argument("pr_key", help="PR identifier in owner/repo#number format")

    sub.add_parser("run-now", help="Start (or queue) an immediate poll bypassing pause/schedule once")

    p_review = sub.add_parser("review-pr", help="Reset and immediately start (or queue) a re-review for one PR")
    p_review.add_argument("pr_key", help="PR identifier in owner/repo#number format")

    p_notify = sub.add_parser("test-notify", help="Send a test notification using current settings")
    p_notify.add_argument("--repo", default="", help="Optional repo from WATCHED_REPOS")

    args = parser.parse_args(argv)
    try:
        if args.command == "show":
            snap = get_snapshot()
            print(json.dumps(snap, indent=2) if args.json else format_snapshot_text(snap))
            return 0
        if args.command == "set":
            updates: dict[str, str] = {}
            for pair in args.pairs:
                if "=" not in pair:
                    raise ValueError(f"Expected KEY=VALUE, got {pair!r}.")
                key, val = pair.split("=", 1)
                updates[key] = val
            saved = apply_updates(updates)
            snap = get_snapshot()
            overridden = overridden_keys(list(saved), snap["sources"])
            if overridden:
                print(f"[pr-config] {overridden_message(overridden, snap['sources'])}", file=sys.stderr)
            if args.json:
                print(json.dumps({"updated": sorted(saved.keys()), "overridden": overridden, **snap}, indent=2))
            else:
                print(f"Updated: {', '.join(sorted(saved.keys()))}")
                print(format_snapshot_text(snap))
            return 0
        if args.command == "unset":
            removed = unset_settings(args.keys)
            snap = get_snapshot()
            if args.json:
                print(json.dumps({"unset": removed, **snap}, indent=2))
            else:
                print(f"Removed override(s): {', '.join(removed)}")
                print(format_snapshot_text(snap))
            return 0
        if args.command == "list-state":
            entries = list_tracked_prs(notify.resolve_state_dir())
            if args.json:
                print(json.dumps(entries, indent=2))
            elif not entries:
                print("No tracked PRs in state.json.")
            else:
                for item in entries:
                    sha = item["head_sha"][:7] if item["head_sha"] else "-"
                    print(f"{item['pr_key']} @ {sha} ({item['status'] or item['pr_state']})")
            return 0
        if args.command == "scan-open-prs":
            res = scan_open_prs()
            if args.json:
                print(json.dumps(res, indent=2))
            elif not res["prs"]:
                print("No open PRs found across WATCHED_REPOS.")
            else:
                for item in res["prs"]:
                    tag = "review requested" if item["requested_me"] else ("your PR" if item["authored_by_me"] else "no reviewer")
                    print(f"{item['pr_key']} [{tag}] by @{item['author'] or 'unknown'} — {item['title']}")
            if res["errors"] and not args.json:
                for err in res["errors"]:
                    print(f"[pr-config] {err['repo']}: {err['error']}", file=sys.stderr)
            return 0
        if args.command == "reset-pr":
            was_reset = reset_pr_state(args.pr_key)
            if args.json:
                print(json.dumps({"pr_key": args.pr_key, "reset": was_reset}))
            else:
                print(f"{'Reset' if was_reset else 'Not found:'} {args.pr_key}")
            return 0 if was_reset else 1
        if args.command == "run-now":
            res = trigger_run_now()
            print(json.dumps(res, indent=2) if args.json else res["message"])
            return 0
        if args.command == "review-pr":
            res = trigger_run_now(args.pr_key)
            print(json.dumps(res, indent=2) if args.json else res["message"])
            return 0
        if args.command == "test-notify":
            res = send_test_notification(args.repo)
            print(json.dumps(res, indent=2) if args.json else f"Test notification ({res['repo']}): {res['channels']}")
            return 0 if res["ok"] else 1
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"[pr-config] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
