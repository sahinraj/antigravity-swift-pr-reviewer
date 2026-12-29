#!/usr/bin/env python3
"""Send PR review completion notifications via macOS, Slack, or Microsoft Teams.

Stdlib-only so no pip installs are required on developer Macs or build agents.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


CONFIG_ENV_PATH = Path.home() / ".config" / "swift-pr-reviewer" / "config.env"
AGY_CONFIG_PATH = Path.home() / ".gemini" / "config" / "config.json"
CACHE_DIR_NAME = "agy-pr-reviewer"


def _strip_inline_comment(value: str) -> str:
    """Strip an unquoted trailing `# comment` while keeping `#` inside quotes."""
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(value):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (idx == 0 or value[idx - 1].isspace()):
            return value[:idx].rstrip()
    return value.strip()


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        content = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        print(f"[notify] Could not read {path}: {exc}", file=sys.stderr)
        return values
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = _strip_inline_comment(val.strip())
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key.strip()] = val
    return values


def _load_agy_sidecar_args(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    sidecars = data.get("sidecars")
    if not isinstance(sidecars, dict):
        return {}
    for candidate in ("swift-pr-reviewer/pr-watcher", "pr-watcher"):
        entry = sidecars.get(candidate)
        if isinstance(entry, dict) and isinstance(entry.get("argumentValues"), dict):
            return {str(k): str(v) for k, v in entry["argumentValues"].items()}
    return {}


PLACEHOLDER_REPOS = frozenset({"owner/repo-one", "owner/repo-two"})
OPTIONAL_SENTINELS: dict[str, frozenset[str]] = {
    "GITHUB_USERNAME": frozenset({"(none)"}),
    "WEBHOOK_URL": frozenset({"(none)"}),
    "TRUSTED_AUTHORS": frozenset({"(none)"}),
    "XCODE_SCHEME": frozenset({"auto", "(none)"}),
    "SIMULATOR_NAME": frozenset({"auto", "(none)"}),
    "SCHEDULE_TIMEZONE": frozenset({"local", "(none)"}),
}
LEGACY_V1_DEFAULTS: dict[str, str] = {
    "GITHUB_HOST": "github.com",
    "GITHUB_USERNAME": "",
    "REVIEW_MODE": "draft",
    "NOTIFY_CHANNEL": "macos",
    "WEBHOOK_URL": "",
    "XCODE_SCHEME": "",
    "INCLUDE_DRAFTS": "false",
    "MAX_PRS_PER_RUN": "1",
}


def _is_unset_sentinel(key: str, value: str) -> bool:
    sentinels = OPTIONAL_SENTINELS.get(key)
    return bool(sentinels) and value.strip().lower() in sentinels


def is_placeholder_repos(value: str) -> bool:
    """Return True if value contains only legacy v1.0.0 placeholder repository names."""
    repos = [r.strip() for r in value.split(",") if r.strip()]
    return bool(repos) and set(repos).issubset(PLACEHOLDER_REPOS)


def load_watched_repos() -> str:
    """Resolve WATCHED_REPOS while ignoring empty values and legacy v1.0.0 placeholders."""
    candidates = [
        os.environ.get("WATCHED_REPOS", ""),
        _parse_env_file(CONFIG_ENV_PATH).get("WATCHED_REPOS", ""),
        _load_agy_sidecar_args(AGY_CONFIG_PATH).get("WATCHED_REPOS", ""),
    ]
    for raw in candidates:
        stripped = raw.strip()
        if not stripped or is_placeholder_repos(stripped):
            continue
        return stripped
    return ""


def load_setting(key: str, default: str = "") -> str:
    """Resolve a setting: environment -> config.env -> Antigravity config.json.

    Empty values are skipped. An explicit "(none)" or "auto" stops the lookup, so it can clear a lower-priority value.
    """
    if key == "WATCHED_REPOS":
        return load_watched_repos() or default
    if key in os.environ and os.environ[key] != "":
        return default if _is_unset_sentinel(key, os.environ[key]) else os.environ[key]
    env_vals = _parse_env_file(CONFIG_ENV_PATH)
    legacy_unconfigured = is_placeholder_repos(env_vals.get("WATCHED_REPOS", ""))
    if key in env_vals and env_vals[key] != "":
        # Ignore unmodified v1.0.0 template defaults when config.env still has placeholder repos.
        if not (legacy_unconfigured and env_vals[key] == LEGACY_V1_DEFAULTS.get(key)):
            return default if _is_unset_sentinel(key, env_vals[key]) else env_vals[key]
    agy_vals = _load_agy_sidecar_args(AGY_CONFIG_PATH)
    if key in agy_vals and agy_vals[key] != "":
        if not _is_unset_sentinel(key, agy_vals[key]):
            return agy_vals[key]
    return default


def load_setting_preserve_empty(key: str, default: str = "") -> str:
    """Resolve a setting while respecting an explicitly empty string (e.g. COMMENT_FOOTER='')."""
    if key in os.environ:
        return os.environ[key]
    env_vals = _parse_env_file(CONFIG_ENV_PATH)
    if key in env_vals:
        return env_vals[key]
    agy_vals = _load_agy_sidecar_args(AGY_CONFIG_PATH)
    if key in agy_vals:
        return agy_vals[key]
    return default


def _setting_path(key: str, default: Path) -> Path:
    # Joining keeps absolute paths as they are and anchors relative ones to the home folder.
    return Path.home() / Path(load_setting(key, str(default)).strip()).expanduser()


def resolve_cache_root() -> Path:
    """Return the cache folder, which is always a dedicated `agy-pr-reviewer` directory.

    CACHE_ROOT may point at a folder that holds other files. `uninstall.sh --purge-cache` deletes
    the whole cache folder, so a custom location gets its own subfolder.
    """
    root = _setting_path("CACHE_ROOT", Path.home() / "Library" / "Caches" / CACHE_DIR_NAME)
    return root if root.name == CACHE_DIR_NAME else root / CACHE_DIR_NAME


def resolve_state_dir() -> Path:
    """Return the state folder shared by App and headless modes."""
    return _setting_path("STATE_DIR", Path.home() / ".local" / "state" / "swift-pr-reviewer")


def load_trusted_authors() -> set[str]:
    """Return normalized GitHub logins explicitly trusted for cross-repository builds."""
    raw = load_setting("TRUSTED_AUTHORS", "")
    return {
        item.strip().lstrip("@").lower()
        for item in raw.split(",")
        if item.strip() and not _is_unset_sentinel("TRUSTED_AUTHORS", item)
    }


def load_review_mode() -> str:
    """Resolve REVIEW_MODE consistently; unrecognized values fall back safely to 'dry-run'."""
    raw = load_setting("REVIEW_MODE", "draft").strip().lower()
    if raw in ("dry-run", "draft", "comment"):
        return raw
    if not raw:
        return "draft"
    print(f"[config] Unrecognized REVIEW_MODE {raw!r}; falling back to 'dry-run'.", file=sys.stderr)
    return "dry-run"


def validate_configured_target(host: str, repo: str, *, check_host: bool = True) -> tuple[str, str]:
    """Validate host and repo against configured GITHUB_HOST and WATCHED_REPOS."""
    import validators

    allowed_host = load_setting("GITHUB_HOST", "github.com").strip() or "github.com"
    raw_repos = load_watched_repos()
    allowed_repos = [r.strip() for r in raw_repos.split(",") if r.strip()]
    return validators.validate_allowed_target(
        host,
        repo,
        allowed_host=allowed_host,
        allowed_repos=allowed_repos,
        check_host=check_host,
    )


def escape_applescript_string(text: str) -> str:
    """Safely escape arbitrary text for use inside an AppleScript double-quoted string."""
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
    )


def format_notification(status: str, repo: str, pr: str, title: str, summary: str) -> tuple[str, str]:
    """Return (heading, body) for a review outcome."""
    normalized = status.strip().lower()
    suffix = f"{repo}#{pr}" if pr else repo
    if normalized == "clean":
        heading = f"Ready for Review: {suffix}"
    elif normalized == "issues":
        heading = f"Review Posted: {suffix}"
    elif normalized == "blocked":
        heading = f"Review Blocked: {suffix}"
    else:
        heading = f"PR Review Update: {suffix}"

    body = f"{title} — {summary}".strip(" —")
    return heading, body


def escape_slack_mrkdwn(text: str) -> str:
    """Escape Slack mrkdwn control characters so external text renders literally."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def escape_teams_markdown(text: str) -> str:
    """Neutralize Markdown link syntax in Teams Adaptive Card TextBlock text."""
    return (
        text.replace("\\", "\\\\")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("<", "\\<")
        .replace(">", "\\>")
    )


def _is_http_url(url: str) -> bool:
    return isinstance(url, str) and url.startswith(("https://", "http://"))


def build_slack_payload(heading: str, body: str, url: str, status: str) -> dict[str, Any]:
    emoji = {
        "clean": ":white_check_mark:",
        "issues": ":memo:",
        "blocked": ":warning:",
    }.get(status.strip().lower(), ":mag:")
    safe_heading = escape_slack_mrkdwn(heading)
    safe_body = escape_slack_mrkdwn(body)
    text = f"{emoji} *{safe_heading}*\n{safe_body}"
    blocks: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}}
    ]
    if _is_http_url(url):
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Open Pull Request"},
                        "url": url,
                    }
                ],
            }
        )
    return {"text": f"{safe_heading}: {safe_body}", "blocks": blocks}


def build_teams_payload(heading: str, body: str, url: str, status: str) -> dict[str, Any]:
    """Build a Teams Workflows webhook Adaptive Card payload (supports Action.OpenUrl)."""
    color = {
        "clean": "Good",
        "issues": "Accent",
        "blocked": "Warning",
    }.get(status.strip().lower(), "Default")
    safe_heading = escape_teams_markdown(heading)
    safe_body = escape_teams_markdown(body)
    card: dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": [
            {
                "type": "TextBlock",
                "text": safe_heading,
                "weight": "Bolder",
                "size": "Medium",
                "color": color,
                "wrap": True,
            },
            {
                "type": "TextBlock",
                "text": safe_body,
                "wrap": True,
            },
        ],
    }
    if _is_http_url(url):
        card["actions"] = [
            {
                "type": "Action.OpenUrl",
                "title": "Open Pull Request",
                "url": url,
            }
        ]
    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "contentUrl": None,
                "content": card,
            }
        ],
    }


def _run_quietly(cmd: list[str]) -> bool:
    """Run a notifier without sharing stdin/stdout, which carry JSON-RPC when the settings server calls us."""
    return subprocess.run(cmd, check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL).returncode == 0


TERMINAL_NOTIFIER_PATHS = (
    "/opt/homebrew/bin/terminal-notifier",
    "/usr/local/bin/terminal-notifier",
)


def _find_terminal_notifier() -> str | None:
    """Locate terminal-notifier on PATH or common Homebrew prefixes (Dock/launchd PATH is often minimal)."""
    found = shutil.which("terminal-notifier")
    if found:
        return found
    for candidate in TERMINAL_NOTIFIER_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def send_macos(heading: str, body: str, url: str) -> bool:
    """Send a native macOS notification banner."""
    if sys.platform != "darwin":
        print(f"[notify:macos] (non-macOS) {heading}: {body} {url}".strip(), file=sys.stderr)
        return False

    notifier = _find_terminal_notifier()
    if notifier:
        cmd = [notifier, "-title", heading, "-message", body, "-sound", "default"]
        if _is_http_url(url):
            cmd.extend(["-open", url])
        return _run_quietly(cmd)

    osascript = shutil.which("osascript")
    if not osascript:
        print("[notify:macos] osascript not found", file=sys.stderr)
        return False

    print(
        "[notify:macos] terminal-notifier not found; falling back to osascript "
        "(clicking opens Script Editor). Install with: brew install terminal-notifier",
        file=sys.stderr,
    )
    script = (
        f'display notification "{escape_applescript_string(body)}" '
        f'with title "{escape_applescript_string(heading)}" sound name "default"'
    )
    return _run_quietly([osascript, "-e", script])


def post_webhook(webhook_url: str, payload: dict[str, Any]) -> bool:
    """POST JSON payload to a Slack or Teams incoming webhook."""
    if not isinstance(webhook_url, str) or not webhook_url.startswith(("https://", "http://")):
        print("[notify:webhook] Invalid webhook URL scheme", file=sys.stderr)
        return False
    try:
        req = urllib.request.Request(
            webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except (ValueError, http.client.HTTPException, urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"[notify:webhook] Delivery failed: {exc}", file=sys.stderr)
        return False


def dispatch(
    *,
    channels: list[str],
    status: str,
    repo: str,
    pr: str,
    title: str,
    url: str,
    summary: str,
    webhook_url: str = "",
    dry_run: bool = False,
) -> dict[str, bool]:
    heading, body = format_notification(status, repo, pr, title, summary)
    results: dict[str, bool] = {}
    for raw in channels:
        channel = raw.strip().lower()
        if not channel:
            continue
        if dry_run:
            print(f"[dry-run:{channel}] {heading} | {body} | {url}")
            results[channel] = True
            continue
        if channel == "macos":
            results[channel] = send_macos(heading, body, url)
        elif channel == "slack":
            if not webhook_url:
                print("[notify:slack] WEBHOOK_URL not configured", file=sys.stderr)
                results[channel] = False
            else:
                results[channel] = post_webhook(
                    webhook_url, build_slack_payload(heading, body, url, status)
                )
        elif channel == "teams":
            if not webhook_url:
                print("[notify:teams] WEBHOOK_URL not configured", file=sys.stderr)
                results[channel] = False
            else:
                results[channel] = post_webhook(
                    webhook_url, build_teams_payload(heading, body, url, status)
                )
        else:
            print(f"[notify] Unknown channel: {channel}", file=sys.stderr)
            results[channel] = False
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send Swift PR Auto-Reviewer notifications.")
    parser.add_argument("--status", required=True, choices=["clean", "issues", "blocked", "info"])
    parser.add_argument("--host", default="", help="GitHub hostname (defaults to GITHUB_HOST setting)")
    parser.add_argument("--repo", required=True, help="Repository in owner/repo format")
    parser.add_argument("--pr", required=True, help="Pull request number")
    parser.add_argument("--title", default="", help="Optional pull request title (looked up automatically when omitted)")
    parser.add_argument("--url", default="", help="Optional pull request URL (looked up automatically when omitted)")
    parser.add_argument("--summary", required=True, help="Short status summary")
    parser.add_argument("--channel", default="", help="Override NOTIFY_CHANNEL (comma-separated)")
    parser.add_argument("--webhook-url", default="", help="Override WEBHOOK_URL (allowed with --dry-run only)")
    parser.add_argument("--dry-run", action="store_true", help="Print notification instead of sending")
    args = parser.parse_args(argv)

    import validators

    if args.webhook_url and not args.dry_run:
        print("[notify] --webhook-url is only allowed with --dry-run; configure WEBHOOK_URL in settings.", file=sys.stderr)
        return 2

    host = args.host or load_setting("GITHUB_HOST", "github.com")
    try:
        clean_host, clean_repo = validate_configured_target(host, args.repo, check_host=True)
        clean_pr = validators.validate_pr_number(args.pr)
    except ValueError as exc:
        print(f"[notify] {exc}", file=sys.stderr)
        return 2

    title = validators.sanitize_control_chars(args.title, limit=200) if args.title else ""
    url = validators.sanitize_control_chars(args.url, limit=300) if args.url else ""
    if not title or not url:
        try:
            meta = validators.fetch_pr_metadata(clean_host, clean_repo, clean_pr, fields="title,url")
            if not title:
                title = validators.sanitize_control_chars(meta.get("title", ""), limit=200)
            if not url:
                url = validators.sanitize_control_chars(meta.get("url", ""), limit=300)
        except RuntimeError as exc:
            print(f"[notify] Could not fetch PR metadata ({exc}); sending without remote title/URL.", file=sys.stderr)
            if not url:
                url = f"https://{clean_host}/{clean_repo}/pull/{clean_pr}"

    channel_str = args.channel or load_setting("NOTIFY_CHANNEL", "macos")
    webhook_url = args.webhook_url or load_setting("WEBHOOK_URL", "")
    channels = [c.strip() for c in channel_str.split(",") if c.strip()]
    results = dispatch(
        channels=channels,
        status=args.status,
        repo=clean_repo,
        pr=clean_pr,
        title=title,
        url=url,
        summary=validators.sanitize_control_chars(args.summary, limit=500),
        webhook_url=webhook_url,
        dry_run=args.dry_run,
    )
    if args.dry_run:
        return 0
    return 0 if any(results.values()) or not results else 1


if __name__ == "__main__":
    raise SystemExit(main())
