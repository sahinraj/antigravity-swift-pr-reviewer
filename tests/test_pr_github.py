"""Tests for scripts/pr-github.py mode enforcement, payload checks, and draft baseline rules."""

from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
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
        self.state_dir = Path(self.tmp.name) / "state"
        (self.cache_root / "reviews").mkdir(parents=True)
        self.state_dir.mkdir(parents=True)
        self._target_patch = mock.patch.object(
            pr_github.notify, "validate_configured_target", return_value=("github.com", "acme/app")
        )
        self._state_patch = mock.patch.object(pr_github.notify, "resolve_state_dir", return_value=self.state_dir)
        self._target_patch.start()
        self._state_patch.start()

    def tearDown(self) -> None:
        self._state_patch.stop()
        self._target_patch.stop()
        self.tmp.cleanup()

    def _write_payload(self, name: str, payload: dict[str, object]) -> Path:
        path = self.cache_root / "reviews" / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_refuses_unconfigured_host_or_repo_before_api_call(self) -> None:
        self._target_patch.stop()
        try:
            with mock.patch.dict(
                "os.environ", {"GITHUB_HOST": "ghe.corp.com", "WATCHED_REPOS": "acme/app"}, clear=False
            ), mock.patch.object(pr_github, "_run_gh_api") as mocked_api:
                self.assertEqual(pr_github.main(["read-reviews", "github.com", "acme/app", "12"]), 2)
                self.assertEqual(pr_github.main(["read-reviews", "ghe.corp.com", "other/repo", "12"]), 2)
                mocked_api.assert_not_called()
        finally:
            self._target_patch.start()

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
                self.assertTrue((self.state_dir / "drafts" / "acme__app-pr-12.last-draft.json").is_file())
                self.assertFalse((self.cache_root / "reviews" / "acme__app-pr-12.last-draft.json").exists())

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
            with mock.patch.object(pr_github, "_run_gh_api") as mocked_api:
                self.assertEqual(pr_github.main(["draft-replace", "github.com", "acme/app", "12", "55", "--payload-file", str(updated)]), 4)
                mocked_api.assert_not_called()

            def fake_create(host: str, method: str, endpoint: str, **kwargs: object) -> object:
                if method == "POST":
                    return {"id": 55}
                if method == "GET" and endpoint.endswith("/reviews/55/comments"):
                    return [{"path": "App.swift", "line": 10, "body": "Note"}]
                return {}

            with mock.patch.object(pr_github, "_run_gh_api", side_effect=fake_create):
                self.assertEqual(pr_github.main(["draft-create", "github.com", "acme/app", "12", "--payload-file", str(initial)]), 0)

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

    def test_draft_replace_matches_github_null_line_fields_and_restores_on_post_failure(self) -> None:
        initial = self._write_payload(
            "draft_line.json",
            {
                "body": "Initial body",
                "commit_id": VALID_SHA,
                "comments": [{"path": "App.swift", "line": 42, "side": "RIGHT", "body": "Check this"}],
            },
        )
        replacement = self._write_payload("draft_next.json", {"body": "Next body", "comments": []})
        gh_comment_shape = [
            {"path": "App.swift", "body": "Check this", "line": None, "original_line": None, "side": None, "position": 7}
        ]

        with mock.patch.object(pr_github.notify, "resolve_cache_root", return_value=self.cache_root), mock.patch.object(
            pr_github.notify, "load_setting", return_value="draft"
        ):
            def fake_create(host: str, method: str, endpoint: str, **kwargs: object) -> object:
                if method == "POST":
                    return {"id": 101}
                if method == "GET" and endpoint.endswith("/101/comments"):
                    return gh_comment_shape
                return {}

            with mock.patch.object(pr_github, "_run_gh_api", side_effect=fake_create):
                self.assertEqual(
                    pr_github.main(["draft-create", "github.com", "acme/app", "12", "--payload-file", str(initial)]),
                    0,
                )

            post_calls: list[dict[str, object]] = []

            def fake_replace_fail_then_restore(host: str, method: str, endpoint: str, **kwargs: object) -> object:
                if endpoint == "user":
                    return {"login": "alice"}
                if method == "GET" and endpoint.endswith("/reviews/101"):
                    return {"state": "PENDING", "user": {"login": "alice"}, "body": "Initial body", "commit_id": VALID_SHA}
                if method == "GET" and endpoint.endswith("/reviews/101/comments"):
                    return gh_comment_shape
                if method == "DELETE":
                    return {}
                if method == "POST":
                    payload = kwargs.get("input_json")
                    assert isinstance(payload, dict)
                    post_calls.append(payload)
                    if payload.get("body") == "Next body":
                        raise RuntimeError("HTTP 502 Bad Gateway")
                    return {"id": 102}
                if method == "GET" and endpoint.endswith("/reviews/102/comments"):
                    return gh_comment_shape
                return {}

            with mock.patch.object(pr_github, "_run_gh_api", side_effect=fake_replace_fail_then_restore):
                rc = pr_github.main(
                    ["draft-replace", "github.com", "acme/app", "12", "101", "--payload-file", str(replacement)]
                )
            self.assertEqual(rc, 1)
            self.assertEqual([c["body"] for c in post_calls], ["Next body", "Initial body"])
            backup = self.state_dir / "drafts" / "acme__app-pr-12.replaced-draft-backup.json"
            self.assertTrue(backup.is_file())

    def test_restore_uses_one_anchor_and_reports_dropped_comments(self) -> None:
        old_comments = [
            {"path": "A.swift", "line": 10, "side": "RIGHT", "position": 3, "body": "Fix me"},
            {"path": "B.swift", "position": 7, "body": "And me"},
        ]
        baseline = self.state_dir / "drafts" / "acme__app-pr-12.last-draft.json"
        backup = self.state_dir / "drafts" / "acme__app-pr-12.replaced-draft-backup.json"
        replacement = self._write_payload("next.json", {"body": "Next body", "comments": []})

        for reject_inline in (False, True):
            with self.subTest(reject_inline=reject_inline):
                pr_github._save_snapshot(baseline, "Old body", old_comments, commit_id=VALID_SHA)
                posts: list[dict[str, object]] = []

                def fake_api(host: str, method: str, endpoint: str, **kwargs: object) -> object:
                    if endpoint == "user":
                        return {"login": "alice"}
                    if endpoint.endswith("/reviews/101"):
                        return {"state": "PENDING", "user": {"login": "alice"}, "body": "Old body", "commit_id": VALID_SHA}
                    if endpoint.endswith("/reviews/101/comments"):
                        return old_comments
                    if endpoint.endswith("/reviews/102/comments"):
                        raise RuntimeError("HTTP 502")
                    payload = kwargs["input_json"]
                    assert isinstance(payload, dict)
                    posts.append(payload)
                    if payload["body"] == "Next body" or (reject_inline and "comments" in payload):
                        raise RuntimeError("HTTP 422")
                    return {"id": 102}

                err = io.StringIO()
                with mock.patch.object(
                    pr_github.notify, "resolve_cache_root", return_value=self.cache_root
                ), mock.patch.object(pr_github.notify, "load_setting", return_value="draft"), mock.patch.object(
                    pr_github, "_run_gh_api", side_effect=fake_api
                ), redirect_stderr(err):
                    rc = pr_github.main(
                        ["draft-replace", "github.com", "acme/app", "12", "101", "--payload-file", str(replacement)]
                    )
                self.assertEqual(rc, 1)
                self.assertEqual(
                    posts[1]["comments"],
                    [
                        {"path": "A.swift", "line": 10, "side": "RIGHT", "body": "Fix me"},
                        {"path": "B.swift", "position": 7, "body": "And me"},
                    ],
                )
                self.assertEqual(len(json.loads(backup.read_text(encoding="utf-8"))["comments"]), 2)
                saved = json.loads(baseline.read_text(encoding="utf-8"))["comments"]
                self.assertEqual(saved, [] if reject_inline else old_comments)
                self.assertEqual("2 inline comment(s) could not be restored" in err.getvalue(), reject_inline)

    def test_read_reviews_paginates_and_invalid_review_mode_is_consistent(self) -> None:
        slurped = json.dumps([[{"id": 1}], [{"id": 2}]])
        fake_proc = mock.Mock(returncode=0, stdout=slurped, stderr="")
        with mock.patch.object(pr_github.shutil, "which", return_value="/usr/bin/gh"), mock.patch.object(
            pr_github.subprocess, "run", return_value=fake_proc
        ) as mocked_run:
            data = pr_github._run_gh_api("github.com", "GET", "repos/acme/app/pulls/12/reviews", paginate=True)
            self.assertEqual(data, [{"id": 1}, {"id": 2}])
            cmd = mocked_run.call_args.args[0]
            self.assertIn("--paginate", cmd)
            self.assertIn("--slurp", cmd)

        with mock.patch.object(pr_github.notify, "load_setting", return_value="typo-mode"):
            self.assertEqual(pr_github.notify.load_review_mode(), "dry-run")
            payload = self._write_payload("m.json", {"body": "x"})
            with mock.patch.object(pr_github.notify, "resolve_cache_root", return_value=self.cache_root), mock.patch.object(
                pr_github, "_run_gh_api"
            ) as mocked_api:
                self.assertEqual(
                    pr_github.main(["draft-create", "github.com", "acme/app", "12", "--payload-file", str(payload)]),
                    3,
                )
                mocked_api.assert_not_called()

    def test_main_handles_runtime_json_and_timeout_errors_without_traceback(self) -> None:
        import subprocess

        for exc in (
            RuntimeError("api down"),
            json.JSONDecodeError("bad", "{", 1),
            subprocess.TimeoutExpired(cmd=["gh"], timeout=60),
        ):
            err = io.StringIO()
            with mock.patch.object(pr_github, "_run_gh_api", side_effect=exc), redirect_stderr(err):
                rc = pr_github.main(["read-reviews", "github.com", "acme/app", "12"])
            self.assertEqual(rc, 1)
            self.assertNotIn("Traceback", err.getvalue())
            self.assertIn("[pr-github] Error:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
