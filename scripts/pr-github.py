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


def _draft_baseline_path(state_dir: Path, repo: str, pr_number: str) -> Path:
    slug = validators.repo_slug(repo)
    return validators.resolve_drafts_dir(state_dir) / f"{slug}-pr-{pr_number}.last-draft.json"


def _backup_draft_path(state_dir: Path, repo: str, pr_number: str) -> Path:
    slug = validators.repo_slug(repo)
    return validators.resolve_drafts_dir(state_dir) / f"{slug}-pr-{pr_number}.replaced-draft-backup.json"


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
        if item.get("position") is not None:
            entry["position"] = item["position"]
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


def _flatten_slurped_pages(data: Any) -> list[Any]:
    if not isinstance(data, list):
        return []
    if data and all(isinstance(page, list) for page in data):
        return [item for page in data for item in page]
    return data


def _run_gh_api(
    host: str,
    method: str,
    endpoint: str,
    *,
    input_json: dict[str, Any] | None = None,
    paginate: bool = False,
    timeout_seconds: int = 60,
) -> Any:
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("gh CLI not found on PATH.")
    cmd = [gh, "api", "--hostname", host, "--method", method]
    if paginate:
        cmd.extend(["--paginate", "--slurp"])
    cmd.append(endpoint)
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
        return [] if paginate else {}
    parsed = json.loads(proc.stdout)
    return _flatten_slurped_pages(parsed) if paginate else parsed


def _save_snapshot(path: Path, body: str, comments: list[dict[str, Any]], *, commit_id: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshot: dict[str, Any] = {"body": body, "comments": comments}
    if commit_id:
        snapshot["commit_id"] = commit_id
    path.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _capture_and_save_baseline(
    host: str,
    base: str,
    baseline_path: Path,
    result: Any,
    fallback_payload: dict[str, Any],
) -> None:
    body = str(fallback_payload.get("body") or "")
    commit_id = str(fallback_payload.get("commit_id") or "")
    comments = _normalize_remote_comments(fallback_payload.get("comments", []))
    review_id = result.get("id") if isinstance(result, dict) else None
    if isinstance(review_id, int) and review_id > 0:
        try:
            remote_comments = _run_gh_api(host, "GET", f"{base}/{review_id}/comments", paginate=True)
            if isinstance(remote_comments, list):
                comments = _normalize_remote_comments(remote_comments)
        except (RuntimeError, ValueError, json.JSONDecodeError):
            pass
    _save_snapshot(baseline_path, body, comments, commit_id=commit_id)


def _restore_previous_draft(host: str, base: str, old_snapshot: dict[str, Any]) -> tuple[Any, list[dict[str, Any]]]:
    """Recreate the previous draft. Returns the new review and the inline comments that were restored."""
    restore_payload: dict[str, Any] = {"body": str(old_snapshot.get("body") or "")}
    commit_id = old_snapshot.get("commit_id")
    if isinstance(commit_id, str) and commit_id.strip():
        try:
            restore_payload["commit_id"] = validators.validate_sha(commit_id)
        except ValueError:
            pass
    old_comments = old_snapshot.get("comments")
    kept: list[dict[str, Any]] = []
    if isinstance(old_comments, list) and old_comments:
        restorable: list[dict[str, Any]] = []
        for item in old_comments:
            if not isinstance(item, dict) or not item.get("path") or "body" not in item:
                continue
            entry = {k: v for k, v in item.items() if k in ALLOWED_COMMENT_KEYS and v is not None}
            if "line" in entry:
                entry.pop("position", None)  # GitHub rejects comments that carry both anchors.
            if "position" in entry or "line" in entry:
                restorable.append(entry)
                kept.append(item)
        if restorable:
            restore_payload["comments"] = restorable
    try:
        return _run_gh_api(host, "POST", base, input_json=restore_payload), kept
    except RuntimeError:
        if "comments" not in restore_payload:
            raise
        # Retry body-only restore if inline line anchors cannot be recreated.
        body_only = {k: v for k, v in restore_payload.items() if k != "comments"}
        return _run_gh_api(host, "POST", base, input_json=body_only), []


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
        host, repo = notify.validate_configured_target(args.host, args.repo, check_host=True)
        pr_number = validators.validate_pr_number(args.pr_number)
        review_id = validators.validate_positive_id(args.review_id, "review_id") if hasattr(args, "review_id") else ""
    except ValueError as exc:
        print(f"[pr-github] {exc}", file=sys.stderr)
        return 2

    try:
        base = f"repos/{repo}/pulls/{pr_number}/reviews"
        if args.command == "read-reviews":
            data = _run_gh_api(host, "GET", base, paginate=True)
            print(json.dumps(data, indent=2))
            return 0
        if args.command == "read-review-comments":
            data = _run_gh_api(host, "GET", f"{base}/{review_id}/comments", paginate=True)
            print(json.dumps(data, indent=2))
            return 0

        review_mode = notify.load_review_mode()
        cache_root = notify.resolve_cache_root()
        state_dir = notify.resolve_state_dir()
        baseline_path = _draft_baseline_path(state_dir, repo, pr_number)
        backup_path = _backup_draft_path(state_dir, repo, pr_number)

        if args.command in ("draft-create", "draft-replace"):
            if review_mode != "draft":
                print(
                    f"[pr-github] Refusing {args.command}: REVIEW_MODE is {review_mode!r}, expected 'draft'.",
                    file=sys.stderr,
                )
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
                    print(
                        "[pr-github] Refusing draft-replace: remote review is not authored by the current user.",
                        file=sys.stderr,
                    )
                    return 4
                remote_body = str(remote_review.get("body") or "")
                if remote_body != str(baseline.get("body") or ""):
                    print(
                        "[pr-github] Refusing draft-replace: remote review body differs from saved baseline.",
                        file=sys.stderr,
                    )
                    return 4

                remote_comments = _normalize_remote_comments(
                    _run_gh_api(host, "GET", f"{base}/{review_id}/comments", paginate=True)
                )
                base_comments = _normalize_remote_comments(baseline.get("comments", []))
                if remote_comments != base_comments:
                    print(
                        "[pr-github] Refusing draft-replace: remote inline comments differ from saved baseline.",
                        file=sys.stderr,
                    )
                    return 4

                old_snapshot = {
                    "body": remote_body,
                    "comments": remote_comments,
                    "commit_id": str(remote_review.get("commit_id") or baseline.get("commit_id") or ""),
                }
                _save_snapshot(
                    backup_path,
                    old_snapshot["body"],
                    old_snapshot["comments"],
                    commit_id=old_snapshot["commit_id"],
                )
                _run_gh_api(host, "DELETE", f"{base}/{review_id}")

                try:
                    result = _run_gh_api(host, "POST", base, input_json=payload)
                except (RuntimeError, json.JSONDecodeError, subprocess.TimeoutExpired, OSError) as post_exc:
                    print(f"[pr-github] Creating replacement draft failed: {post_exc}", file=sys.stderr)
                    try:
                        restored, kept = _restore_previous_draft(host, base, old_snapshot)
                        _capture_and_save_baseline(
                            host, base, baseline_path, restored, {**old_snapshot, "comments": kept}
                        )
                        print(
                            f"[pr-github] Restored previous draft on GitHub (local backup kept at {backup_path}).",
                            file=sys.stderr,
                        )
                        dropped = len(old_snapshot["comments"]) - len(kept)
                        if dropped:
                            print(
                                f"[pr-github] Warning: {dropped} inline comment(s) could not be restored and were "
                                f"dropped from the draft; they are still in {backup_path}.",
                                file=sys.stderr,
                            )
                    except (RuntimeError, json.JSONDecodeError, subprocess.TimeoutExpired, OSError) as restore_exc:
                        print(
                            f"[pr-github] Failed to restore previous draft ({restore_exc}); "
                            f"saved locally at {backup_path}.",
                            file=sys.stderr,
                        )
                    return 1

                backup_path.unlink(missing_ok=True)
                _capture_and_save_baseline(host, base, baseline_path, result, payload)
                print(json.dumps(result, indent=2))
                return 0

            result = _run_gh_api(host, "POST", base, input_json=payload)
            _capture_and_save_baseline(host, base, baseline_path, result, payload)
            print(json.dumps(result, indent=2))
            return 0

        if args.command == "comment":
            if review_mode != "comment":
                print(
                    f"[pr-github] Refusing comment: REVIEW_MODE is {review_mode!r}, expected 'comment'.",
                    file=sys.stderr,
                )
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
    except (RuntimeError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired, OSError) as exc:
        print(f"[pr-github] Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
