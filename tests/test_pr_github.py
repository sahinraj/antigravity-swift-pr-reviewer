"""Tests for scripts/pr-github.py mode enforcement, payload checks, and draft baseline rules."""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pr_github", REPO_ROOT / "scripts" / "pr-github.py")
assert SPEC and SPEC.loader
pr_github = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pr_github)

VALID_SHA = "0123456789abcdef0123456789abcdef01234567"


class PrGithubTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_root = Path(self.tmp.name) / "cache"
        (self.cache_root / "reviews").mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_payload(self, name: str, payload: dict[str, object]) -> Path:
        path = self.cache_root / "reviews" / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_rejects_approve_request_changes_unknown_event_and_unknown_subcommand(self) -> None:
        approve = self._write_payload("approve.json", {"event": "APPROVE", "body": "LGTM"})
        req_changes = self._write_payload("req.json", {"event": "REQUEST_CHANGES", "body": "No"})
        draft_with_event = self._write_payload("draft_ev.json", {"event": "COMMENT", "body": "hi"})
        bad_key = self._write_payload("bad_key.json", {"event": "COMMENT", "body": "hi", "endpoint": "merge"})

        with mock.patch.object(pr_github.notify, "resolve_cache_root", return_value=self.cache_root), mock.patch.object(
            pr_github, "_run_gh_api"
        ) as mocked_api:
            with mock.patch.object(pr_github.notify, "load_setting", return_value="comment"):
                self.assertEqual(pr_github.main(["comment", "github.com", "acme/app", "12", "--payload-file", str(approve)]), 2)
                self.assertEqual(pr_github.main(["comment", "github.com", "acme/app", "12", "--payload-file", str(req_changes)]), 2)
                self.assertEqual(pr_github.main(["comment", "github.com", "acme/app", "12", "--payload-file", str(bad_key)]), 2)
            with mock.patch.object(pr_github.notify, "load_setting", return_value="draft"):
                self.assertEqual(pr_github.main(["draft-create", "github.com", "acme/app", "12", "--payload-file", str(draft_with_event)]), 2)
            mocked_api.assert_not_called()

        with self.assertRaises(SystemExit) as ctx:
            pr_github.main(["merge", "github.com", "acme/app", "12"])
        self.assertEqual(ctx.exception.code, 2)

    def test_rejects_payload_outside_cache_root_and_symlink_escape(self) -> None:
        outside = Path(self.tmp.name) / "outside.json"
        outside.write_text(json.dumps({"event": "COMMENT", "body": "x"}), encoding="utf-8")
        symlink = self.cache_root / "reviews" / "link.json"
        symlink.symlink_to(outside)

        with mock.patch.object(pr_github.notify, "resolve_cache_root", return_value=self.cache_root), mock.patch.object(
            pr_github.notify, "load_setting", return_value="comment"
        ), mock.patch.object(pr_github, "_run_gh_api") as mocked_api:
            self.assertEqual(pr_github.main(["comment", "github.com", "acme/app", "12", "--payload-file", str(outside)]), 2)
            self.assertEqual(pr_github.main(["comment", "github.com", "acme/app", "12", "--payload-file", str(symlink)]), 2)
            mocked_api.assert_not_called()

    def test_enforces_review_mode_for_dry_run_draft_and_comment(self) -> None:
        draft_payload = self._write_payload("draft.json", {"body": "Draft body", "commit_id": VALID_SHA})
        comment_payload = self._write_payload("comment.json", {"event": "COMMENT", "body": "Comment body"})

        with mock.patch.object(pr_github.notify, "resolve_cache_root", return_value=self.cache_root), mock.patch.object(
            pr_github, "_run_gh_api", return_value={"id": 1}
        ) as mocked_api:
            with mock.patch.object(pr_github.notify, "load_setting", return_value="dry-run"):
                self.assertEqual(pr_github.main(["draft-create", "github.com", "acme/app", "12", "--payload-file", str(draft_payload)]), 3)
                self.assertEqual(pr_github.main(["draft-replace", "github.com", "acme/app", "12", "99", "--payload-file", str(draft_payload)]), 3)
                self.assertEqual(pr_github.main(["comment", "github.com", "acme/app", "12", "--payload-file", str(comment_payload)]), 3)
                mocked_api.assert_not_called()

            with mock.patch.object(pr_github.notify, "load_setting", return_value="draft"):
                self.assertEqual(pr_github.main(["comment", "github.com", "acme/app", "12", "--payload-file", str(comment_payload)]), 3)
                self.assertEqual(pr_github.main(["draft-create", "github.com", "acme/app", "12", "--payload-file", str(draft_payload)]), 0)
                self.assertTrue((self.cache_root / "reviews" / "acme__app-pr-12.last-draft.json").is_file())

            with mock.patch.object(pr_github.notify, "load_setting", return_value="comment"):
                self.assertEqual(pr_github.main(["draft-create", "github.com", "acme/app", "12", "--payload-file", str(draft_payload)]), 3)
                self.assertEqual(pr_github.main(["comment", "github.com", "acme/app", "12", "--payload-file", str(comment_payload)]), 0)

    def test_draft_replace_requires_matching_baseline_and_owner(self) -> None:
        initial = self._write_payload(
            "draft1.json",
            {"body": "Original draft", "comments": [{"path": "App.swift", "line": 10, "body": "Note"}]},
        )
        updated = self._write_payload("draft2.json", {"body": "Updated draft", "comments": []})

        with mock.patch.object(pr_github.notify, "resolve_cache_root", return_value=self.cache_root), mock.patch.object(
            pr_github.notify, "load_setting", return_value="draft"
        ):
            # Missing baseline must refuse.
            with mock.patch.object(pr_github, "_run_gh_api") as mocked_api:
                self.assertEqual(pr_github.main(["draft-replace", "github.com", "acme/app", "12", "55", "--payload-file", str(updated)]), 4)
                mocked_api.assert_not_called()

            # Save baseline via draft-create.
            with mock.patch.object(pr_github, "_run_gh_api", return_value={"id": 55}):
                self.assertEqual(pr_github.main(["draft-create", "github.com", "acme/app", "12", "--payload-file", str(initial)]), 0)

            # Edited remote body must refuse without DELETE.
            def fake_edited(host: str, method: str, endpoint: str, **kwargs: object) -> object:
                if endpoint == "user":
                    return {"login": "alice"}
                if method == "GET" and endpoint.endswith("/reviews/55"):
                    return {"state": "PENDING", "user": {"login": "alice"}, "body": "Edited by human"}
                if method == "DELETE":
                    self.fail("Must not delete modified draft")
                return {}

            with mock.patch.object(pr_github, "_run_gh_api", side_effect=fake_edited):
                self.assertEqual(pr_github.main(["draft-replace", "github.com", "acme/app", "12", "55", "--payload-file", str(updated)]), 4)

            # Matching unmodified draft owned by current user succeeds.
            calls: list[tuple[str, str]] = []

            def fake_matching(host: str, method: str, endpoint: str, **kwargs: object) -> object:
                calls.append((method, endpoint))
                if endpoint == "user":
                    return {"login": "alice"}
                if method == "GET" and endpoint.endswith("/reviews/55"):
                    return {"state": "PENDING", "user": {"login": "alice"}, "body": "Original draft"}
                if method == "GET" and endpoint.endswith("/reviews/55/comments"):
                    return [{"path": "App.swift", "line": 10, "body": "Note"}]
                return {"id": 56}

            with mock.patch.object(pr_github, "_run_gh_api", side_effect=fake_matching):
                self.assertEqual(pr_github.main(["draft-replace", "github.com", "acme/app", "12", "55", "--payload-file", str(updated)]), 0)
            self.assertIn(("DELETE", "repos/acme/app/pulls/12/reviews/55"), calls)
            self.assertIn(("POST", "repos/acme/app/pulls/12/reviews"), calls)


if __name__ == "__main__":
    unittest.main()
