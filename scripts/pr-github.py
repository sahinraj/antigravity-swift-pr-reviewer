#!/usr/bin/env python3
"""Scoped GitHub review helper for Swift PR Auto-Reviewer.

Provides fixed subcommands enforced by REVIEW_MODE from settings and validates
all identifiers and payloads strictly.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

WATCHER_DIR = Path(__file__).resolve().parents[1] / "sidecars" / "pr-watcher"
if str(WATCHER_DIR) not in sys.path:
    sys.path.insert(0, str(WATCHER_DIR))

import notify  # noqa: E402
import validators  # noqa: E402

ALLOWED_COMMENT_KEYS = frozenset({"path", "line", "side", "start_line", "start_side", "body", "position"})
ALLOWED_DRAFT_KEYS = frozenset({"body", "comments", "commit_id"})
ALLOWED_SUBMIT_KEYS = frozenset({"body", "comments", "commit_id", "event"})


def _draft_baseline_path(cache_root: Path, repo: str, pr_number: str) -> Path:
    slug = validators.repo_slug(repo)
    return cache_root / "reviews" / f"{slug}-pr-{pr_number}.last-draft.json"


def _normalize_comment(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("path", "body", "side", "start_side"):
        if key in raw and raw[key] is not None:
            out[key] = str(raw[key])
    for key in ("line", "start_line", "position"):
        if key in raw and raw[key] is not None:
            out[key] = raw[key]
    return out


def _normalize_remote_comments(comments: Any) -> list[dict[str, Any]]:
    if not isinstance(comments, list):
        return []
    result: list[dict[str, Any]] = []
    for item in comments:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {}
        if item.get("path") is not None:
            entry["path"] = str(item["path"])
        if item.get("body") is not None:
            entry["body"] = str(item["body"])
        line = item.get("line") if item.get("line") is not None else item.get("original_line")
        if line is not None:
            entry["line"] = line
        if item.get("side") is not None:
            entry["side"] = str(item["side"])
        start_line = item.get("start_line") if item.get("start_line") is not None else item.get("original_start_line")
        if start_line is not None:
            entry["start_line"] = start_line
        if item.get("start_side") is not None:
            entry["start_side"] = str(item["start_side"])
        result.append(entry)
    return result


def _validate_payload(raw_payload: Any, *, allow_event: bool) -> dict[str, Any]:
    if not isinstance(raw_payload, dict):
        raise ValueError("Payload must be a JSON object.")
    allowed_keys = ALLOWED_SUBMIT_KEYS if allow_event else ALLOWED_DRAFT_KEYS
    unknown = set(raw_payload.keys()) - allowed_keys
    if unknown:
        raise ValueError(f"Unsupported payload keys: {', '.join(sorted(unknown))}")

    body = raw_payload.get("body", "")
    if not isinstance(body, str):
        raise ValueError("Payload 'body' must be a string.")

    cleaned: dict[str, Any] = {"body": body}
    if "commit_id" in raw_payload and raw_payload["commit_id"] is not None:
        cleaned["commit_id"] = validators.validate_sha(str(raw_payload["commit_id"]))

    if allow_event:
        event = raw_payload.get("event", "COMMENT")
        if event != "COMMENT":
            raise ValueError(f"Unsupported review event {event!r}; only 'COMMENT' is permitted.")
        cleaned["event"] = "COMMENT"

    if "comments" in raw_payload and raw_payload["comments"] is not None:
        comments = raw_payload["comments"]
        if not isinstance(comments, list):
            raise ValueError("Payload 'comments' must be a list.")
        validated_comments: list[dict[str, Any]] = []
        for idx, item in enumerate(comments):
            if not isinstance(item, dict):
                raise ValueError(f"Comment entry {idx} must be an object.")
            extra = set(item.keys()) - ALLOWED_COMMENT_KEYS
            if extra:
                raise ValueError(f"Unsupported comment keys in entry {idx}: {', '.join(sorted(extra))}")
            if not isinstance(item.get("path"), str) or not item["path"].strip():
                raise ValueError(f"Comment entry {idx} missing valid 'path'.")
            if not isinstance(item.get("body"), str):
                raise ValueError(f"Comment entry {idx} missing valid 'body'.")
            validated_comments.append(_normalize_comment(item))
        cleaned["comments"] = validated_comments

    return cleaned


def _load_payload_file(path_str: str, cache_root: Path) -> dict[str, Any]:
    candidate = Path(path_str).expanduser().resolve()
    allowed_root = cache_root.resolve()
    try:
        candidate.relative_to(allowed_root)
    except ValueError as exc:
        raise ValueError(f"Payload file must reside inside cache root ({allowed_root}): {candidate}") from exc
    if not candidate.is_file():
        raise ValueError(f"Payload file not found: {candidate}")
    try:
        return json.loads(candidate.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"Could not read payload JSON: {exc}") from exc


def _run_gh_api(
    host: str,
    method: str,
    endpoint: str,
    *,
    input_json: dict[str, Any] | None = None,
    timeout_seconds: int = 60,
) -> Any:
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("gh CLI not found on PATH.")
    cmd = [gh, "api", "--hostname", host, "--method", method, endpoint]
    stdin_text: str | None = None
    if input_json is not None:
        cmd.extend(["--input", "-"])
        stdin_text = json.dumps(input_json)
    proc = subprocess.run(
        cmd,
        env=validators.gh_env_for_host(host),
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=timeout_seconds,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"gh api {method} {endpoint} failed: {proc.stderr.strip()}")
    if not proc.stdout.strip():
        return {}
    return json.loads(proc.stdout)


def _save_baseline(baseline_path: Path, payload: dict[str, Any]) -> None:
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = {
        "body": payload.get("body", ""),
        "comments": [_normalize_comment(c) for c in payload.get("comments", [])],
    }
    baseline_path.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _comments_match_baseline(remote_comments: list[dict[str, Any]], baseline_comments: list[dict[str, Any]]) -> bool:
    if len(remote_comments) != len(baseline_comments):
        return False
    for rem, base in zip(remote_comments, baseline_comments):
        if rem.get("path") != base.get("path") or rem.get("body") != base.get("body"):
            return False
        if "line" in base and rem.get("line") != base.get("line"):
            return False
        if "side" in base and rem.get("side") != base.get("side"):
            return False
        if "start_line" in base and rem.get("start_line") != base.get("start_line"):
            return False
        if "start_side" in base and rem.get("start_side") != base.get("start_side"):
            return False
    return True


def _current_user_login(host: str) -> str:
    data = _run_gh_api(host, "GET", "user")
    login = data.get("login") if isinstance(data, dict) else None
    if not isinstance(login, str) or not login.strip():
        raise RuntimeError("Could not determine authenticated GitHub user.")
    return login.strip().lower()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scoped GitHub review operations helper.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    sp_read_reviews = subparsers.add_parser("read-reviews")
    sp_read_reviews.add_argument("host")
    sp_read_reviews.add_argument("repo")
    sp_read_reviews.add_argument("pr_number")

    sp_read_comments = subparsers.add_parser("read-review-comments")
    sp_read_comments.add_argument("host")
    sp_read_comments.add_argument("repo")
    sp_read_comments.add_argument("pr_number")
    sp_read_comments.add_argument("review_id")

    sp_draft_create = subparsers.add_parser("draft-create")
    sp_draft_create.add_argument("host")
    sp_draft_create.add_argument("repo")
    sp_draft_create.add_argument("pr_number")
    sp_draft_create.add_argument("--payload-file", required=True)

    sp_draft_replace = subparsers.add_parser("draft-replace")
    sp_draft_replace.add_argument("host")
    sp_draft_replace.add_argument("repo")
    sp_draft_replace.add_argument("pr_number")
    sp_draft_replace.add_argument("review_id")
    sp_draft_replace.add_argument("--payload-file", required=True)

    sp_comment = subparsers.add_parser("comment")
    sp_comment.add_argument("host")
    sp_comment.add_argument("repo")
    sp_comment.add_argument("pr_number")
    sp_comment.add_argument("--payload-file", required=True)

    args = parser.parse_args(argv)
    try:
        host = validators.validate_github_host(args.host)
        repo = validators.validate_repo(args.repo)
        pr_number = validators.validate_pr_number(args.pr_number)
        review_id = validators.validate_positive_id(args.review_id, "review_id") if hasattr(args, "review_id") else ""
    except ValueError as exc:
        print(f"[pr-github] {exc}", file=sys.stderr)
        return 2

    base = f"repos/{repo}/pulls/{pr_number}/reviews"
    if args.command == "read-reviews":
        data = _run_gh_api(host, "GET", base)
        print(json.dumps(data, indent=2))
        return 0
    if args.command == "read-review-comments":
        data = _run_gh_api(host, "GET", f"{base}/{review_id}/comments")
        print(json.dumps(data, indent=2))
        return 0

    review_mode = notify.load_setting("REVIEW_MODE", "draft").strip().lower()
    cache_root = notify.resolve_cache_root()
    baseline_path = _draft_baseline_path(cache_root, repo, pr_number)

    if args.command in ("draft-create", "draft-replace"):
        if review_mode != "draft":
            print(f"[pr-github] Refusing {args.command}: REVIEW_MODE is {review_mode!r}, expected 'draft'.", file=sys.stderr)
            return 3
        try:
            raw_payload = _load_payload_file(args.payload_file, cache_root)
            payload = _validate_payload(raw_payload, allow_event=False)
        except ValueError as exc:
            print(f"[pr-github] {exc}", file=sys.stderr)
            return 2

        if args.command == "draft-replace":
            if not baseline_path.is_file():
                print("[pr-github] Refusing draft-replace: no saved baseline exists.", file=sys.stderr)
                return 4
            try:
                baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
                print(f"[pr-github] Refusing draft-replace: unreadable baseline ({exc}).", file=sys.stderr)
                return 4
            if not isinstance(baseline, dict) or not isinstance(baseline.get("comments", []), list):
                print("[pr-github] Refusing draft-replace: invalid baseline format.", file=sys.stderr)
                return 4

            current_user = _current_user_login(host)
            remote_review = _run_gh_api(host, "GET", f"{base}/{review_id}")
            if not isinstance(remote_review, dict) or str(remote_review.get("state", "")).upper() != "PENDING":
                print("[pr-github] Refusing draft-replace: remote review is not PENDING.", file=sys.stderr)
                return 4
            remote_author = str((remote_review.get("user") or {}).get("login") or "").strip().lower()
            if remote_author != current_user:
                print("[pr-github] Refusing draft-replace: remote review is not authored by the current user.", file=sys.stderr)
                return 4
            if str(remote_review.get("body") or "") != str(baseline.get("body") or ""):
                print("[pr-github] Refusing draft-replace: remote review body differs from saved baseline.", file=sys.stderr)
                return 4

            remote_comments = _normalize_remote_comments(
                _run_gh_api(host, "GET", f"{base}/{review_id}/comments")
            )
            base_comments = [_normalize_comment(c) for c in baseline.get("comments", []) if isinstance(c, dict)]
            if not _comments_match_baseline(remote_comments, base_comments):
                print("[pr-github] Refusing draft-replace: remote inline comments differ from saved baseline.", file=sys.stderr)
                return 4

            _run_gh_api(host, "DELETE", f"{base}/{review_id}")

        result = _run_gh_api(host, "POST", base, input_json=payload)
        _save_baseline(baseline_path, payload)
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "comment":
        if review_mode != "comment":
            print(f"[pr-github] Refusing comment: REVIEW_MODE is {review_mode!r}, expected 'comment'.", file=sys.stderr)
            return 3
        try:
            raw_payload = _load_payload_file(args.payload_file, cache_root)
            payload = _validate_payload(raw_payload, allow_event=True)
        except ValueError as exc:
            print(f"[pr-github] {exc}", file=sys.stderr)
            return 2
        result = _run_gh_api(host, "POST", base, input_json=payload)
        print(json.dumps(result, indent=2))
        return 0

    print(f"[pr-github] Unknown command: {args.command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
