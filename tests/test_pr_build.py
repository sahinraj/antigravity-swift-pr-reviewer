"""Tests for scripts/pr-build.py trust gate, HEAD verification, and per-PR DerivedData."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pr_build", REPO_ROOT / "scripts" / "pr-build.py")
assert SPEC and SPEC.loader
pr_build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pr_build)

HEAD_SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"


class PrBuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_root = Path(self.tmp.name) / "cache"
        self.worktree = self.cache_root / "worktrees" / "acme__app-pr-42"
        self.worktree.mkdir(parents=True)
        (self.worktree / "Package.swift").write_text("// swift-tools-version: 5.9\n", encoding="utf-8")
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(["git", "init", "-b", "main", str(self.worktree)], env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.worktree), "add", "Package.swift"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(self.worktree), "commit", "-m", "init"], env=git_env, check=True, capture_output=True)
        self.actual_head = subprocess.check_output(
            ["git", "-C", str(self.worktree), "rev-parse", "HEAD"], text=True
        ).strip()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_refuses_cross_repo_pr_from_unlisted_author_for_list_and_test(self) -> None:
        pr_data = {
            "number": 42,
            "headRefOid": self.actual_head,
            "isCrossRepository": True,
            "author": {"login": "external-user"},
            "state": "OPEN",
        }
        with mock.patch.object(pr_build.notify, "resolve_cache_root", return_value=self.cache_root), mock.patch.object(
            pr_build.notify, "validate_configured_target", return_value=("github.com", "acme/app")
        ), mock.patch.object(pr_build.notify, "load_trusted_authors", return_value=set()), mock.patch.object(
            pr_build.validators, "fetch_pr_metadata", return_value=pr_data
        ), mock.patch.object(pr_build, "_run_list") as mocked_list, mock.patch.object(
            pr_build, "_run_test"
        ) as mocked_test:
            self.assertEqual(pr_build.main(["list", "github.com", "acme/app", "42", "--sha", self.actual_head]), 4)
            self.assertEqual(pr_build.main(["test", "github.com", "acme/app", "42", "--sha", self.actual_head]), 4)
            mocked_list.assert_not_called()
            mocked_test.assert_not_called()

    def test_refuses_unconfigured_host_or_repo_before_any_lookup(self) -> None:
        env = {"GITHUB_HOST": "ghe.corp.com", "WATCHED_REPOS": "acme/app"}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
            pr_build.validators, "fetch_pr_metadata"
        ) as mocked_fetch:
            ok_host, reason_host, _, _ = pr_build.verify_build_allowed(
                "github.com", "acme/app", "42", self.actual_head, cache_root=self.cache_root
            )
            ok_repo, reason_repo, _, _ = pr_build.verify_build_allowed(
                "ghe.corp.com", "other/repo", "42", self.actual_head, cache_root=self.cache_root
            )
            self.assertFalse(ok_host)
            self.assertIn("GITHUB_HOST", reason_host)
            self.assertFalse(ok_repo)
            self.assertIn("WATCHED_REPOS", reason_repo)
            mocked_fetch.assert_not_called()

    def test_allows_same_repo_and_trusted_cross_repo_author(self) -> None:
        same_repo = {
            "number": 42,
            "headRefOid": self.actual_head,
            "isCrossRepository": False,
            "author": {"login": "teammate"},
            "state": "OPEN",
        }
        with mock.patch.object(
            pr_build.notify, "validate_configured_target", return_value=("github.com", "acme/app")
        ), mock.patch.object(pr_build.validators, "fetch_pr_metadata", return_value=same_repo):
            ok, _, wt, _ = pr_build.verify_build_allowed(
                "github.com", "acme/app", "42", self.actual_head, cache_root=self.cache_root, trusted_authors=set()
            )
            self.assertTrue(ok)
            self.assertEqual(wt, self.worktree)

        cross_trusted = {
            "number": 42,
            "headRefOid": self.actual_head,
            "isCrossRepository": True,
            "author": {"login": "PartnerDev"},
            "state": "OPEN",
        }
        with mock.patch.object(
            pr_build.notify, "validate_configured_target", return_value=("github.com", "acme/app")
        ), mock.patch.object(pr_build.validators, "fetch_pr_metadata", return_value=cross_trusted):
            ok, _, _, _ = pr_build.verify_build_allowed(
                "github.com",
                "acme/app",
                "42",
                self.actual_head,
                cache_root=self.cache_root,
                trusted_authors={"@partnerdev"},
            )
            self.assertTrue(ok)

    def test_refuses_dirty_untracked_and_ignored_worktree_files(self) -> None:
        same_repo = {
            "number": 42,
            "headRefOid": self.actual_head,
            "isCrossRepository": False,
            "author": {"login": "teammate"},
            "state": "OPEN",
        }
        with mock.patch.object(
            pr_build.notify, "validate_configured_target", return_value=("github.com", "acme/app")
        ), mock.patch.object(pr_build.validators, "fetch_pr_metadata", return_value=same_repo):
            # Untracked file
            untracked = self.worktree / "extra.txt"
            untracked.write_text("x", encoding="utf-8")
            ok, reason, _, _ = pr_build.verify_build_allowed(
                "github.com", "acme/app", "42", self.actual_head, cache_root=self.cache_root, trusted_authors=set()
            )
            self.assertFalse(ok)
            self.assertIn("not clean" if "not clean" in reason else "untracked", reason.lower())
            untracked.unlink()

            # Ignored file via .git/info/exclude
            (self.worktree / ".git" / "info" / "exclude").write_text("ignored.tmp\n", encoding="utf-8")
            ignored = self.worktree / "ignored.tmp"
            ignored.write_text("x", encoding="utf-8")
            ok2, _, _, _ = pr_build.verify_build_allowed(
                "github.com", "acme/app", "42", self.actual_head, cache_root=self.cache_root, trusted_authors=set()
            )
            self.assertFalse(ok2)
            ignored.unlink()
            (self.worktree / ".git" / "info" / "exclude").write_text("", encoding="utf-8")

            # Modified tracked file
            (self.worktree / "Package.swift").write_text("// modified\n", encoding="utf-8")
            ok3, _, _, _ = pr_build.verify_build_allowed(
                "github.com", "acme/app", "42", self.actual_head, cache_root=self.cache_root, trusted_authors=set()
            )
            self.assertFalse(ok3)

    def test_refuses_missing_fields_failed_lookup_and_head_mismatch(self) -> None:
        with mock.patch.object(
            pr_build.notify, "validate_configured_target", return_value=("github.com", "acme/app")
        ):
            # Missing isCrossRepository
            missing_flag = {"number": 42, "headRefOid": self.actual_head, "author": {"login": "bob"}}
            with mock.patch.object(pr_build.validators, "fetch_pr_metadata", return_value=missing_flag):
                ok, reason, _, _ = pr_build.verify_build_allowed(
                    "github.com", "acme/app", "42", self.actual_head, cache_root=self.cache_root, trusted_authors=set()
                )
                self.assertFalse(ok)
                self.assertIn("isCrossRepository", reason)

            # Missing author
            missing_author = {"number": 42, "headRefOid": self.actual_head, "isCrossRepository": False}
            with mock.patch.object(pr_build.validators, "fetch_pr_metadata", return_value=missing_author):
                ok, reason, _, _ = pr_build.verify_build_allowed(
                    "github.com", "acme/app", "42", self.actual_head, cache_root=self.cache_root, trusted_authors=set()
                )
                self.assertFalse(ok)
                self.assertIn("author", reason)

            # Failed lookup
            with mock.patch.object(pr_build.validators, "fetch_pr_metadata", side_effect=RuntimeError("network error")):
                ok, _, _, _ = pr_build.verify_build_allowed(
                    "github.com", "acme/app", "42", self.actual_head, cache_root=self.cache_root, trusted_authors=set()
                )
                self.assertFalse(ok)

            # Worktree HEAD mismatch
            mismatch = {
                "number": 42,
                "headRefOid": OTHER_SHA,
                "isCrossRepository": False,
                "author": {"login": "bob"},
            }
            with mock.patch.object(pr_build.validators, "fetch_pr_metadata", return_value=mismatch):
                ok, reason, _, _ = pr_build.verify_build_allowed(
                    "github.com", "acme/app", "42", OTHER_SHA, cache_root=self.cache_root, trusted_authors=set()
                )
                self.assertFalse(ok)
                self.assertIn("HEAD", reason)

    def test_xcodebuild_uses_per_pr_derived_data_and_spm_uses_scratch_path(self) -> None:
        # Check SwiftPM uses --scratch-path under per-PR DerivedData.
        spm_cmds: list[list[str]] = []
        with mock.patch.object(pr_build.shutil, "which", return_value="/usr/bin/swift"), mock.patch.object(
            pr_build.subprocess,
            "run",
            side_effect=lambda cmd, **kw: spm_cmds.append(cmd) or mock.Mock(returncode=0),
        ):
            rc_spm = pr_build._run_test(
                "spm",
                self.worktree / "Package.swift",
                worktree_dir=self.worktree,
                cache_root=self.cache_root,
                repo="acme/app",
                pr_number="42",
                head_sha=HEAD_SHA,
                scheme_override="",
            )
        self.assertEqual(rc_spm, 0)
        self.assertIn("--scratch-path", spm_cmds[0])
        self.assertEqual(
            Path(spm_cmds[0][spm_cmds[0].index("--scratch-path") + 1]),
            self.cache_root / "DerivedData" / "acme__app-pr-42" / "swiftpm",
        )

        # Check git commands disable hooks and fsmonitor.
        safe_cmd = pr_build._safe_git_cmd("/usr/bin/git", self.worktree, "status")
        self.assertIn("core.hooksPath=/dev/null", safe_cmd)
        self.assertIn("core.fsmonitor=false", safe_cmd)

        proj = self.worktree / "Demo.xcodeproj"
        proj.mkdir()
        (self.worktree / "Package.swift").unlink()

        captured_cmds: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> mock.Mock:
            captured_cmds.append(cmd)
            if "-list" in cmd:
                return mock.Mock(returncode=0, stdout=json.dumps({"project": {"schemes": ["Demo"]}}), stderr="")
            if "simctl" in cmd:
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-18-0": [{"name": "iPhone 16", "isAvailable": True}]}}),
                    stderr="",
                )
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(pr_build.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"), mock.patch.object(
            pr_build.subprocess, "run", side_effect=fake_run
        ), mock.patch.object(pr_build.notify, "load_setting", return_value=""):
            rc = pr_build._run_test(
                "project",
                proj,
                worktree_dir=self.worktree,
                cache_root=self.cache_root,
                repo="acme/app",
                pr_number="42",
                head_sha=HEAD_SHA,
                scheme_override="",
            )
        self.assertEqual(rc, 0)
        test_cmd = next(c for c in captured_cmds if "test" in c)
        dd_idx = test_cmd.index("-derivedDataPath") + 1
        self.assertEqual(Path(test_cmd[dd_idx]), self.cache_root / "DerivedData" / "acme__app-pr-42")

    def test_detects_nested_xcode_project_and_validates_project_path(self) -> None:
        (self.worktree / "Package.swift").unlink()
        nested = self.worktree / "ios" / "App.xcodeproj"
        (nested / "project.xcworkspace").mkdir(parents=True)
        ignored = self.worktree / "Pods" / "Pods.xcodeproj"
        ignored.mkdir(parents=True)

        kind, target = pr_build._detect_project(self.worktree)
        self.assertEqual(kind, "project")
        self.assertEqual(target, nested.resolve())

        kind2, target2 = pr_build._detect_project(self.worktree, "ios/App.xcodeproj")
        self.assertEqual((kind2, target2), ("project", nested.resolve()))
        with self.assertRaises(ValueError):
            pr_build._detect_project(self.worktree, "../escape.xcodeproj")

    def test_main_handles_runtime_json_and_timeout_errors_without_traceback(self) -> None:
        import io
        from contextlib import redirect_stderr

        for exc in (
            RuntimeError("boom"),
            json.JSONDecodeError("bad", "{", 1),
            subprocess.TimeoutExpired(cmd=["xcodebuild"], timeout=10),
        ):
            err = io.StringIO()
            with mock.patch.object(pr_build, "verify_build_allowed", side_effect=exc), redirect_stderr(err):
                rc = pr_build.main(["list", "github.com", "acme/app", "42", "--sha", self.actual_head])
            self.assertEqual(rc, 1)
            self.assertNotIn("Traceback", err.getvalue())
            self.assertIn("[pr-build] Error:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
