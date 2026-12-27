#!/usr/bin/env python3
"""Send PR review completion notifications via macOS, Slack, or Microsoft Teams.

Stdlib-only so no pip installs are required on developer Macs or build agents.
"""

from __future__ import annotations

import argparse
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


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip().strip('"').strip("'")
        values[key.strip()] = val
    return values


def _load_agy_sidecar_args(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    sidecars = data.get("sidecars")
    if not isinstance(sidecars, dict):
        return {}
    for candidate in ("swift-pr-reviewer/pr-watcher", "pr-watcher"):
        entry = sidecars.get(candidate)
        if isinstance(entry, dict) and isinstance(entry.get("argumentValues"), dict):
            return {str(k): str(v) for k, v in entry["argumentValues"].items()}
    return {}


def load_setting(key: str, default: str = "") -> str:
    """Resolve a setting: environment -> config.env -> Antigravity config.json."""
    if key in os.environ and os.environ[key] != "":
        return os.environ[key]
    env_vals = _parse_env_file(CONFIG_ENV_PATH)
    if key in env_vals and env_vals[key] != "":
        return env_vals[key]
    agy_vals = _load_agy_sidecar_args(AGY_CONFIG_PATH)
    if key in agy_vals and agy_vals[key] != "":
        return agy_vals[key]
    return default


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
    if normalized == "clean":
        heading = f"Ready for Review: {repo}#{pr}"
    elif normalized == "issues":
        heading = f"Review Posted: {repo}#{pr}"
    elif normalized == "blocked":
        heading = f"Review Blocked: {repo}#{pr}"
    else:
        heading = f"PR Review Update: {repo}#{pr}"

    body = f"{title} — {summary}".strip(" —")
    return heading, body


def build_slack_payload(heading: str, body: str, url: str, status: str) -> dict[str, Any]:
    emoji = {
        "clean": ":white_check_mark:",
        "issues": ":memo:",
        "blocked": ":warning:",
    }.get(status.strip().lower(), ":mag:")
    text = f"{emoji} *{heading}*\n{body}"
    blocks: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}}
    ]
    if url:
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
    return {"text": f"{heading}: {body}", "blocks": blocks}


def build_teams_payload(heading: str, body: str, url: str, status: str) -> dict[str, Any]:
    color = {
        "clean": "2ECC71",
        "issues": "3B82F6",
        "blocked": "F59E0B",
    }.get(status.strip().lower(), "6366F1")
    payload: dict[str, Any] = {
        "@type": "MessageCard",
        "@context": "http://schema.org/extensions",
        "themeColor": color,
        "summary": heading,
        "title": heading,
        "text": body,
    }
    if url:
        payload["potentialAction"] = [
            {
                "@type": "OpenUri",
                "name": "Open Pull Request",
                "targets": [{"os": "default", "uri": url}],
            }
        ]
    return payload


def send_macos(heading: str, body: str, url: str) -> bool:
    """Send a native macOS notification banner."""
    if sys.platform != "darwin":
        print(f"[notify:macos] (non-macOS) {heading}: {body} {url}".strip(), file=sys.stderr)
        return False

    notifier = shutil.which("terminal-notifier")
    if notifier:
        cmd = [notifier, "-title", heading, "-message", body, "-sound", "default"]
        if url:
            cmd.extend(["-open", url])
        return subprocess.run(cmd, check=False).returncode == 0

    osascript = shutil.which("osascript")
    if not osascript:
        print("[notify:macos] osascript not found", file=sys.stderr)
        return False

    script = (
        f'display notification "{escape_applescript_string(body)}" '
        f'with title "{escape_applescript_string(heading)}" sound name "default"'
    )
    return subprocess.run([osascript, "-e", script], check=False).returncode == 0


def post_webhook(webhook_url: str, payload: dict[str, Any]) -> bool:
    """POST JSON payload to a Slack or Teams incoming webhook."""
    if not webhook_url.startswith(("https://", "http://")):
        print("[notify:webhook] Invalid webhook URL scheme", file=sys.stderr)
        return False
    req = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, TimeoutError) as exc:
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
    parser.add_argument("--repo", required=True, help="Repository in owner/repo format")
    parser.add_argument("--pr", required=True, help="Pull request number")
    parser.add_argument("--title", default="", help="Pull request title")
    parser.add_argument("--url", default="", help="Pull request URL")
    parser.add_argument("--summary", required=True, help="Short status summary")
    parser.add_argument("--channel", default="", help="Override NOTIFY_CHANNEL (comma-separated)")
    parser.add_argument("--webhook-url", default="", help="Override WEBHOOK_URL")
    parser.add_argument("--dry-run", action="store_true", help="Print notification instead of sending")
    args = parser.parse_args(argv)

    channel_str = args.channel or load_setting("NOTIFY_CHANNEL", "macos")
    webhook_url = args.webhook_url or load_setting("WEBHOOK_URL", "")
    channels = [c.strip() for c in channel_str.split(",") if c.strip()]
    results = dispatch(
        channels=channels,
        status=args.status,
        repo=args.repo,
        pr=str(args.pr),
        title=args.title,
        url=args.url,
        summary=args.summary,
        webhook_url=webhook_url,
        dry_run=args.dry_run,
    )
    if args.dry_run:
        return 0
    return 0 if any(results.values()) or not results else 1


if __name__ == "__main__":
    raise SystemExit(main())
