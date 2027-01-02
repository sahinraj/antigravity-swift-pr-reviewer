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
        # notify resolves these paths on import, so point them away from the machine's own settings.
        for name in ("CONFIG_ENV_PATH", "AGY_CONFIG_PATH"):
            patcher = mock.patch.object(pr_build.notify, name, Path(self.tmp.name) / "no-saved-settings" / name)
            patcher.start()
            self.addCleanup(patcher.stop)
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

        def fake_spm_popen(cmd: list[str], **kw: object) -> mock.Mock:
            spm_cmds.append(cmd)
            proc = mock.Mock(returncode=0)
            proc.wait.return_value = 0
            return proc

        with mock.patch.object(pr_build.shutil, "which", return_value="/usr/bin/swift"), mock.patch.object(
            pr_build.subprocess, "Popen", side_effect=fake_spm_popen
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

        def fake_popen(cmd: list[str], **kwargs: object) -> mock.Mock:
            captured_cmds.append(cmd)
            proc = mock.Mock(returncode=0)
            proc.wait.return_value = 0
            return proc

        with mock.patch.object(pr_build.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"), mock.patch.object(
            pr_build.subprocess, "run", side_effect=fake_run
        ), mock.patch.object(
            pr_build.subprocess, "Popen", side_effect=fake_popen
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

    def test_scheme_prefers_xcode_project_over_root_package(self) -> None:
        # SwiftPM's own workspace is not an app workspace.
        (self.worktree / ".swiftpm" / "xcode" / "package.xcworkspace").mkdir(parents=True)
        package = (self.worktree / "Package.swift").resolve()
        kind, target = pr_build._detect_project(self.worktree, prefer_xcode=True)
        self.assertEqual((kind, target), ("spm", package))

        app = self.worktree / "App.xcodeproj"
        app.mkdir()
        self.assertEqual(pr_build._detect_project(self.worktree)[0], "spm")
        self.assertEqual(pr_build._detect_project(self.worktree, prefer_xcode=True), ("project", app.resolve()))
        self.assertEqual(pr_build._detect_project(self.worktree, "Package.swift", prefer_xcode=True)[0], "spm")

        for argv_scheme, setting, expected in (("App", "", "project"), ("", "App", "project"), ("", "", "spm")):
            with self.subTest(argv_scheme=argv_scheme, setting=setting), mock.patch.object(
                pr_build, "verify_build_allowed", return_value=(True, "ok", self.worktree, {})
            ), mock.patch.object(pr_build.notify, "load_setting", return_value=setting), mock.patch.object(
                pr_build.notify, "resolve_cache_root", return_value=self.cache_root
            ), mock.patch.object(pr_build, "_run_test", return_value=0) as mocked_test:
                pr_build.main(["test", "github.com", "acme/app", "42", "--sha", HEAD_SHA, "--scheme", argv_scheme])
                self.assertEqual(mocked_test.call_args.args[0], expected)

    def test_picks_newest_simulator_by_udid(self) -> None:
        prefix = "com.apple.CoreSimulator.SimRuntime."
        devices = {
            f"{prefix}iOS-9-3": [{"name": "iPhone 6", "udid": "OLD", "isAvailable": True}],
            f"{prefix}iOS-18-2": [{"name": "iPhone 16", "udid": "MID", "isAvailable": True}],
            f"{prefix}iOS-18-10": [
                {"name": "iPad Pro", "udid": "PAD", "isAvailable": True},
                {"name": "iPhone 16", "udid": "NEW", "isAvailable": True},
            ],
            f"{prefix}watchOS-26-0": [{"name": "Watch", "udid": "W", "isAvailable": True}],
        }
        listing = mock.Mock(returncode=0, stdout=json.dumps({"devices": devices}), stderr="")
        with mock.patch.object(pr_build.subprocess, "run", return_value=listing):
            self.assertEqual(pr_build._pick_ios_simulator("/usr/bin/xcrun"), ("iPhone 16", "id=NEW"))
            self.assertEqual(
                pr_build._pick_ios_simulator("/usr/bin/xcrun", preferred_family="ipad"), ("iPad Pro", "id=PAD")
            )
            # A name override also resolves to one exact device on the newest runtime that has it.
            for name, expected in (("iPhone 16", "id=NEW"), ("iPhone 6", "id=OLD")):
                self.assertEqual(
                    pr_build._pick_ios_simulator("/usr/bin/xcrun", simulator_override=name), (name, expected)
                )

    def test_result_bundles_are_unique_within_one_second(self) -> None:
        bundles: list[str] = []

        def fake_run(cmd: list[str], **kwargs: object) -> int:
            bundles.append(cmd[cmd.index("-resultBundlePath") + 1])
            self.assertIn("platform=iOS Simulator,id=NEW", cmd)
            return 0

        with mock.patch.object(pr_build.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"), mock.patch.object(
            pr_build, "_pick_ios_simulator", return_value=("iPhone 16", "id=NEW")
        ), mock.patch.object(
            pr_build, "_detect_device_family", return_value="iphone"
        ), mock.patch.object(pr_build, "_run_with_heartbeat", side_effect=fake_run), mock.patch.object(
            pr_build.time, "strftime", return_value="20261228000000"
        ):
            for _ in range(2):
                pr_build._run_test(
                    "project",
                    self.worktree / "App.xcodeproj",
                    worktree_dir=self.worktree,
                    cache_root=self.cache_root,
                    repo="acme/app",
                    pr_number="42",
                    head_sha=HEAD_SHA,
                    scheme_override="App",
                )
        self.assertEqual(len(set(bundles)), 2)
        for bundle in bundles:
            self.assertTrue(Path(bundle).name.startswith("acme__app-pr-42-"))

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

    def test_list_then_test_and_repeat_test_reset_leftover_files(self) -> None:
        pr_data = {
            "number": 42,
            "headRefOid": self.actual_head,
            "isCrossRepository": False,
            "author": {"login": "teammate"},
            "state": "OPEN",
        }
        calls: list[str] = []

        def fake_list(kind: str, target: Path | None) -> int:
            calls.append("list")
            (self.worktree / "Package.resolved").write_text("{}\n", encoding="utf-8")
            return 0

        def fake_test(kind: str, target: Path | None, **kwargs: object) -> int:
            calls.append("test")
            (self.worktree / "Package.resolved").write_text('{"run": 2}\n', encoding="utf-8")
            (self.worktree / "temp.log").write_text("leftover\n", encoding="utf-8")
            return 0

        with mock.patch.object(pr_build.notify, "resolve_cache_root", return_value=self.cache_root), mock.patch.object(
            pr_build.notify, "validate_configured_target", return_value=("github.com", "acme/app")
        ), mock.patch.object(pr_build.notify, "load_trusted_authors", return_value=set()), mock.patch.object(
            pr_build.validators, "fetch_pr_metadata", return_value=pr_data
        ), mock.patch.object(pr_build, "_run_list", side_effect=fake_list), mock.patch.object(
            pr_build, "_run_test", side_effect=fake_test
        ):
            self.assertEqual(pr_build.main(["list", "github.com", "acme/app", "42", "--sha", self.actual_head]), 0)
            self.assertTrue((self.worktree / "Package.resolved").exists())
            self.assertEqual(pr_build.main(["test", "github.com", "acme/app", "42", "--sha", self.actual_head]), 0)
            self.assertTrue((self.worktree / "temp.log").exists())
            self.assertEqual(pr_build.main(["test", "github.com", "acme/app", "42", "--sha", self.actual_head]), 0)

        self.assertEqual(calls, ["list", "test", "test"])

    def test_run_test_sends_periodic_heartbeats_while_running(self) -> None:
        data_dir = Path(self.tmp.name) / "state"
        data_dir.mkdir()
        old_ts = 1700000000
        pr_build.watch_prs.save_state(
            data_dir / "state.json",
            {
                "acme/app#42": {
                    "head_sha": self.actual_head,
                    "status": "pending",
                    "attempts": 1,
                    "pr_state": "OPEN",
                    "updated_at": old_ts,
                }
            },
        )
        pr_build.watch_prs._write_lock_info(
            data_dir / "review.lock",
            {"owner": "owner-1", "pid": 1, "acquired_at": old_ts, "ttl": 7200, "active_prs": ["acme/app#42"]},
        )

        fake_swift = Path(self.tmp.name) / "fake_swift.sh"
        fake_swift.write_text("#!/usr/bin/env bash\nsleep 0.25\nexit 0\n", encoding="utf-8")
        fake_swift.chmod(0o755)

        beats = 0
        orig_heartbeat = pr_build.watch_prs.heartbeat

        def counting_heartbeat(*args: object, **kwargs: object) -> bool:
            nonlocal beats
            beats += 1
            return orig_heartbeat(*args, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(pr_build.shutil, "which", return_value=str(fake_swift)), mock.patch.object(
            pr_build.watch_prs, "heartbeat", side_effect=counting_heartbeat
        ):
            rc = pr_build._run_test(
                "spm",
                self.worktree / "Package.swift",
                worktree_dir=self.worktree,
                cache_root=self.cache_root,
                repo="acme/app",
                pr_number="42",
                head_sha=self.actual_head,
                scheme_override="",
                data_dir=data_dir,
                lock_owner="owner-1",
                heartbeat_interval_seconds=0.05,
            )
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(beats, 2, f"Expected multiple heartbeats during build, got {beats}")
        self.assertGreater(
            pr_build.watch_prs.load_state(data_dir / "state.json")["acme/app#42"]["updated_at"], old_ts
        )
        self.assertGreater(pr_build.watch_prs._read_lock_info(data_dir / "review.lock")["acquired_at"], old_ts)

    def test_build_timeout_setting_and_stops_hanging_build_and_heartbeats(self) -> None:
        import io
        import time
        from contextlib import redirect_stderr

        with mock.patch.object(pr_build.notify, "load_setting", return_value="180"):
            self.assertEqual(pr_build._load_build_timeout_seconds(), 180 * 60)
        with mock.patch.object(pr_build.notify, "load_setting", return_value="15"):
            self.assertEqual(pr_build._load_build_timeout_seconds(), 15 * 60)

        child_pid_file = Path(self.tmp.name) / "build_child.pid"
        fake_swift = Path(self.tmp.name) / "hanging_swift.sh"
        fake_swift.write_text(
            f"""#!/usr/bin/env bash
(
  trap '' TERM
  sleep 60
) &
echo $! > "{child_pid_file}"
wait
""",
            encoding="utf-8",
        )
        fake_swift.chmod(0o755)

        beats = 0

        def counting_beat() -> None:
            nonlocal beats
            beats += 1

        err = io.StringIO()
        with mock.patch.object(pr_build.shutil, "which", return_value=str(fake_swift)), mock.patch.object(
            pr_build, "_make_heartbeat_fn", return_value=counting_beat
        ), redirect_stderr(err):
            rc = pr_build._run_test(
                "spm",
                self.worktree / "Package.swift",
                worktree_dir=self.worktree,
                cache_root=self.cache_root,
                repo="acme/app",
                pr_number="42",
                head_sha=self.actual_head,
                scheme_override="",
                heartbeat_interval_seconds=0.05,
                timeout_seconds=0.3,
            )

        self.assertEqual(rc, 124)
        self.assertIn("timed out", err.getvalue().lower())
        beats_at_exit = beats
        self.assertGreaterEqual(beats_at_exit, 1)
        time.sleep(0.15)
        self.assertEqual(beats, beats_at_exit, "No heartbeats should fire after timeout stops the build")

        self.assertTrue(child_pid_file.is_file())
        child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        alive = True
        for _ in range(20):
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        if alive:
            os.kill(child_pid, 9)
        self.assertFalse(alive, f"Hanging build child {child_pid} survived timeout!")

    def test_headless_signals_stop_build_process_group_and_heartbeats(self) -> None:
        import signal

        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signum=signum):
                self._check_signal_stops_build(signum)

    def _check_signal_stops_build(self, signum: int) -> None:
        import time

        child_pid_file = Path(self.tmp.name) / f"signal_{signum}_child.pid"
        beats_file = Path(self.tmp.name) / f"signal_{signum}_beats.log"
        driver = Path(self.tmp.name) / "driver.py"
        fake_swift = Path(self.tmp.name) / "hang_sigterm.sh"
        fake_swift.write_text(
            f"""#!/usr/bin/env bash
(
  trap '' TERM
  sleep 60
) &
echo $! > "{child_pid_file}"
wait
""",
            encoding="utf-8",
        )
        fake_swift.chmod(0o755)
        driver.write_text(
            f"""import importlib.util
from pathlib import Path
spec = importlib.util.spec_from_file_location("pr_build", {str(REPO_ROOT / "scripts" / "pr-build.py")!r})
pr_build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr_build)
beats_path = Path({str(beats_file)!r})
def beat():
    with beats_path.open("a", encoding="utf-8") as handle:
        handle.write("b\\n")
rc = pr_build._run_with_heartbeat(
    [{str(fake_swift)!r}],
    heartbeat_fn=beat,
    interval_seconds=0.05,
    timeout_seconds=60.0,
)
raise SystemExit(rc)
""",
            encoding="utf-8",
        )
        proc = subprocess.Popen([sys.executable, str(driver)], start_new_session=True)
        for _ in range(40):
            if child_pid_file.is_file():
                break
            time.sleep(0.05)
        self.assertTrue(child_pid_file.is_file(), "Child PID file was not created")
        os.killpg(proc.pid, signum)
        rc = proc.wait(timeout=10)
        self.assertEqual(rc, 128 + signum)

        child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        alive = True
        for _ in range(20):
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        if alive:
            os.kill(child_pid, 9)
        self.assertFalse(alive, f"Build child {child_pid} survived signal {signum}!")

        count_at_exit = len(beats_file.read_text(encoding="utf-8").splitlines()) if beats_file.is_file() else 0
        time.sleep(0.15)
        count_later = len(beats_file.read_text(encoding="utf-8").splitlines()) if beats_file.is_file() else 0
        self.assertEqual(count_later, count_at_exit)

    def test_reset_worktree_removes_nested_git_repo_and_restores_flagged_files(self) -> None:
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        (self.worktree / "skip.txt").write_text("orig-skip\n", encoding="utf-8")
        (self.worktree / "assume.txt").write_text("orig-assume\n", encoding="utf-8")
        (self.worktree / "both.txt").write_text("orig-both\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.worktree), "add", "."], env=git_env, check=True)
        subprocess.run(["git", "-C", str(self.worktree), "commit", "-m", "flags"], env=git_env, check=True, capture_output=True)
        head = subprocess.check_output(["git", "-C", str(self.worktree), "rev-parse", "HEAD"], text=True).strip()

        subprocess.run(["git", "-C", str(self.worktree), "update-index", "--skip-worktree", "skip.txt"], check=True)
        subprocess.run(["git", "-C", str(self.worktree), "update-index", "--assume-unchanged", "assume.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(self.worktree), "update-index", "--skip-worktree", "--assume-unchanged", "both.txt"],
            check=True,
        )
        (self.worktree / "skip.txt").write_text("dirty-skip\n", encoding="utf-8")
        (self.worktree / "assume.txt").write_text("dirty-assume\n", encoding="utf-8")
        (self.worktree / "both.txt").write_text("dirty-both\n", encoding="utf-8")

        # Create a nested git repository inside the worktree.
        nested = self.worktree / "nested_repo"
        nested.mkdir()
        subprocess.run(["git", "init", "-b", "main", str(nested)], env=git_env, check=True, capture_output=True)
        (nested / "inner.txt").write_text("inner\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(nested), "add", "inner.txt"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(nested), "commit", "-m", "inner"], env=git_env, check=True, capture_output=True)

        ok, err = pr_build._reset_worktree("git", self.worktree, head)
        self.assertTrue(ok, err)
        self.assertFalse(nested.exists(), "Nested git repo must be removed by clean -ffdx")
        self.assertEqual((self.worktree / "skip.txt").read_text(encoding="utf-8"), "orig-skip\n")
        self.assertEqual((self.worktree / "assume.txt").read_text(encoding="utf-8"), "orig-assume\n")
        self.assertEqual((self.worktree / "both.txt").read_text(encoding="utf-8"), "orig-both\n")
        ls_v = subprocess.check_output(["git", "-C", str(self.worktree), "ls-files", "-v"], text=True)
        for line in ls_v.splitlines():
            self.assertTrue(line.startswith("H "), f"Expected cleared flag for tracked file, got: {line!r}")

    def test_detect_device_family_and_pick_ios_simulator(self) -> None:
        proj = self.worktree / "PadApp.xcodeproj"
        proj.mkdir()

        def fake_ipad_settings(cmd: list[str], **kwargs: object) -> mock.Mock:
            return mock.Mock(
                returncode=0,
                stdout="    PRODUCT_NAME = Vector\n    TARGETED_DEVICE_FAMILY = 2\n",
                stderr="",
            )

        def fake_universal_settings(cmd: list[str], **kwargs: object) -> mock.Mock:
            return mock.Mock(
                returncode=0,
                stdout="    TARGETED_DEVICE_FAMILY = 1,2\n",
                stderr="",
            )

        with mock.patch.object(pr_build.subprocess, "run", side_effect=fake_ipad_settings):
            self.assertEqual(pr_build._detect_device_family("xcodebuild", "project", proj, "Vector"), "ipad")
        with mock.patch.object(pr_build.subprocess, "run", side_effect=fake_universal_settings):
            self.assertEqual(pr_build._detect_device_family("xcodebuild", "project", proj, "Vector"), "iphone")

        sim_json = json.dumps(
            {
                "devices": {
                    "com.apple.CoreSimulator.SimRuntime.iOS-26-0": [
                        {"name": "iPhone Duo", "isAvailable": True},
                        {"name": "iPad Pro 13-inch (M5)", "isAvailable": True},
                    ]
                }
            }
        )
        with mock.patch.object(
            pr_build.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=sim_json, stderr="")
        ):
            self.assertEqual(pr_build._pick_ios_simulator("xcrun", preferred_family="ipad")[0], "iPad Pro 13-inch (M5)")
            self.assertEqual(pr_build._pick_ios_simulator("xcrun", preferred_family="iphone")[0], "iPhone Duo")
            self.assertEqual(
                pr_build._pick_ios_simulator("xcrun", preferred_family="ipad", simulator_override="iPad Air 11-inch"),
                ("iPad Air 11-inch", "name=iPad Air 11-inch"),
            )

    def test_ensure_submodules_skips_when_no_gitmodules(self) -> None:
        with mock.patch.object(pr_build.subprocess, "run") as mocked_run, mock.patch.object(
            pr_build, "_run_with_heartbeat"
        ) as mocked_hb:
            ok, err = pr_build._ensure_submodules(self.worktree, host="github.com")
        self.assertTrue(ok)
        self.assertEqual(err, "")
        mocked_run.assert_not_called()
        mocked_hb.assert_not_called()

    def test_ensure_submodules_syncs_and_updates_with_safe_flags_and_env(self) -> None:
        (self.worktree / ".gitmodules").write_text(
            '[submodule "deps/kit"]\n\tpath = deps/kit\n\turl = https://github.com/acme/kit.git\n',
            encoding="utf-8",
        )
        hb = mock.Mock()
        sync_proc = mock.Mock(returncode=0, stderr="")
        with mock.patch.object(pr_build.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(
            pr_build.subprocess, "run", return_value=sync_proc
        ) as mocked_run, mock.patch.object(pr_build, "_run_with_heartbeat", return_value=0) as mocked_hb:
            ok, err = pr_build._ensure_submodules(
                self.worktree,
                host="ghe.corp.com",
                heartbeat_fn=hb,
                timeout_seconds=120.0,
            )
        self.assertTrue(ok)
        self.assertEqual(err, "")

        sync_cmd = mocked_run.call_args.args[0]
        sync_env = mocked_run.call_args.kwargs["env"]
        self.assertEqual(sync_cmd[-3:], ["submodule", "sync", "--recursive"])
        self.assertIn("core.hooksPath=/dev/null", sync_cmd)
        self.assertIn("core.fsmonitor=false", sync_cmd)
        self.assertEqual(sync_env["GH_HOST"], "ghe.corp.com")
        self.assertEqual(sync_env["GIT_TERMINAL_PROMPT"], "0")

        update_cmd = mocked_hb.call_args.args[0]
        update_kwargs = mocked_hb.call_args.kwargs
        self.assertEqual(update_cmd[-5:], ["submodule", "update", "--init", "--recursive", "--force"])
        self.assertIn("core.hooksPath=/dev/null", update_cmd)
        self.assertIn("core.fsmonitor=false", update_cmd)
        self.assertIn("protocol.file.allow=never", update_cmd)
        self.assertEqual(update_kwargs["env"]["GH_HOST"], "ghe.corp.com")
        self.assertEqual(update_kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertIs(update_kwargs["heartbeat_fn"], hb)
        self.assertEqual(update_kwargs["timeout_seconds"], 120.0)

    def test_ensure_submodules_reports_sync_failure_timeout_and_nonzero_exit(self) -> None:
        (self.worktree / ".gitmodules").write_text(
            '[submodule "deps/kit"]\n\tpath = deps/kit\n\turl = https://github.com/acme/kit.git\n',
            encoding="utf-8",
        )
        with mock.patch.object(pr_build.shutil, "which", return_value="/usr/bin/git"):
            with mock.patch.object(
                pr_build.subprocess,
                "run",
                return_value=mock.Mock(returncode=1, stderr="bad submodule config"),
            ), mock.patch.object(pr_build, "_run_with_heartbeat") as mocked_hb:
                ok, err = pr_build._ensure_submodules(self.worktree, host="github.com")
                self.assertFalse(ok)
                self.assertIn("Could not sync submodules", err)
                self.assertIn("bad submodule config", err)
                mocked_hb.assert_not_called()

            with mock.patch.object(
                pr_build.subprocess,
                "run",
                return_value=mock.Mock(returncode=0, stderr=""),
            ), mock.patch.object(pr_build, "_run_with_heartbeat", return_value=124):
                ok, err = pr_build._ensure_submodules(self.worktree, host="github.com", timeout_seconds=90.0)
                self.assertFalse(ok)
                self.assertIn("timed out", err)

            with mock.patch.object(
                pr_build.subprocess,
                "run",
                return_value=mock.Mock(returncode=0, stderr=""),
            ), mock.patch.object(pr_build, "_run_with_heartbeat", return_value=128):
                ok, err = pr_build._ensure_submodules(self.worktree, host="github.com")
                self.assertFalse(ok)
                self.assertIn("git exited 128", err)

    def test_main_does_not_initialize_submodules_for_untrusted_pr(self) -> None:
        with mock.patch.object(pr_build.notify, "resolve_cache_root", return_value=self.cache_root), mock.patch.object(
            pr_build,
            "verify_build_allowed",
            return_value=(False, "Untrusted cross-repo PR", self.worktree, {}),
        ), mock.patch.object(pr_build, "_ensure_submodules") as mocked_sub:
            rc = pr_build.main(["test", "github.com", "acme/app", "42", "--sha", self.actual_head])
        self.assertEqual(rc, 4)
        mocked_sub.assert_not_called()

    def test_detect_quoted_device_family_and_older_runtime_ipad(self) -> None:
        proj = self.worktree / "QuotedPad.xcodeproj"
        proj.mkdir()
        quoted_settings = mock.Mock(
            returncode=0,
            stdout='    TARGETED_DEVICE_FAMILY = "2"\n',
            stderr="",
        )
        with mock.patch.object(pr_build.subprocess, "run", return_value=quoted_settings):
            self.assertEqual(pr_build._detect_device_family("xcodebuild", "project", proj, "QuotedPad"), "ipad")

        # Newer iOS runtime only has iPhone; older runtime has iPad -> must pick iPad for preferred_family="ipad".
        sim_json = json.dumps(
            {
                "devices": {
                    "com.apple.CoreSimulator.SimRuntime.iOS-26-2": [
                        {"name": "iPhone Duo", "udid": "PHONE-NEW", "isAvailable": True},
                    ],
                    "com.apple.CoreSimulator.SimRuntime.iOS-26-0": [
                        {"name": "iPad Pro 13-inch (M5)", "udid": "PAD-OLD", "isAvailable": True},
                    ],
                }
            }
        )
        with mock.patch.object(
            pr_build.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=sim_json, stderr="")
        ):
            self.assertEqual(
                pr_build._pick_ios_simulator("xcrun", preferred_family="ipad"),
                ("iPad Pro 13-inch (M5)", "id=PAD-OLD"),
            )

    def test_run_test_respects_device_family_setting_and_override(self) -> None:
        proj = self.worktree / "App.xcodeproj"
        proj.mkdir()
        with mock.patch.object(pr_build.shutil, "which", return_value="/usr/bin/tool"), mock.patch.object(
            pr_build, "_detect_device_family"
        ) as mocked_detect, mock.patch.object(
            pr_build, "_pick_ios_simulator", return_value=("iPad Pro", "id=PAD-1")
        ) as mocked_pick, mock.patch.object(
            pr_build, "_run_with_heartbeat", return_value=0
        ):
            with mock.patch.dict(os.environ, {"DEVICE_FAMILY": "ipad"}, clear=False):
                rc = pr_build._run_test(
                    "project",
                    proj,
                    worktree_dir=self.worktree,
                    cache_root=self.cache_root,
                    repo="acme/app",
                    pr_number="42",
                    head_sha=self.actual_head,
                    scheme_override="App",
                )
            self.assertEqual(rc, 0)
            mocked_detect.assert_not_called()
            self.assertEqual(mocked_pick.call_args.kwargs["preferred_family"], "ipad")

            rc2 = pr_build._run_test(
                "project",
                proj,
                worktree_dir=self.worktree,
                cache_root=self.cache_root,
                repo="acme/app",
                pr_number="42",
                head_sha=self.actual_head,
                scheme_override="App",
                device_family_override="iphone",
            )
            self.assertEqual(rc2, 0)
            self.assertEqual(mocked_pick.call_args.kwargs["preferred_family"], "iphone")

    def test_real_submodule_skipped_by_detect_project_and_cleaned_on_second_build(self) -> None:
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        # Create a real local submodule repo containing an Example.xcworkspace.
        sub_repo = Path(self.tmp.name) / "kit_sub"
        (sub_repo / "Example.xcworkspace").mkdir(parents=True)
        (sub_repo / "Example.xcworkspace" / "contents.xcworkspacedata").write_text("<Workspace/>\n", encoding="utf-8")
        (sub_repo / "Kit.swift").write_text("public let k = 1\n", encoding="utf-8")
        subprocess.run(["git", "init", "-b", "main", str(sub_repo)], env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(sub_repo), "add", "."], env=git_env, check=True)
        subprocess.run(["git", "-C", str(sub_repo), "commit", "-m", "kit init"], env=git_env, check=True, capture_output=True)

        # Build a separate parent worktree with App.xcodeproj at root and Vendor/Kit submodule.
        wt = self.cache_root / "worktrees" / "acme__subapp-pr-99"
        (wt / "App.xcodeproj").mkdir(parents=True)
        (wt / "App.xcodeproj" / "project.pbxproj").write_text("// pbxproj\n", encoding="utf-8")
        subprocess.run(["git", "init", "-b", "main", str(wt)], env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(wt), "add", "App.xcodeproj"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "app init"], env=git_env, check=True, capture_output=True)
        subprocess.run(
            ["git", "-c", "protocol.file.allow=always", "-C", str(wt), "submodule", "add", str(sub_repo), "Vendor/Kit"],
            env=git_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "add kit submodule"], env=git_env, check=True, capture_output=True)
        pr_head = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()

        # 1. _detect_project must ignore Vendor/Kit/Example.xcworkspace and pick root App.xcodeproj.
        kind, target = pr_build._detect_project(wt)
        self.assertEqual((kind, target), ("project", wt.resolve() / "App.xcodeproj"))
        # Explicit --project-path may still target inside the submodule.
        ex_kind, ex_target = pr_build._detect_project(wt, "Vendor/Kit/Example.xcworkspace")
        self.assertEqual((ex_kind, ex_target), ("workspace", wt.resolve() / "Vendor" / "Kit" / "Example.xcworkspace"))

        # 2. Leave modified + untracked files inside the submodule (like Package.resolved).
        sub_wt = wt / "Vendor" / "Kit"
        (sub_wt / "Kit.swift").write_text("public let k = 999\n", encoding="utf-8")
        (sub_wt / "Package.resolved").write_text("{}\n", encoding="utf-8")
        pr_data = {
            "number": 99,
            "headRefOid": pr_head,
            "isCrossRepository": False,
            "author": {"login": "teammate"},
            "state": "OPEN",
        }
        with mock.patch.object(
            pr_build.notify, "validate_configured_target", return_value=("github.com", "acme/subapp")
        ), mock.patch.object(pr_build.validators, "fetch_pr_metadata", return_value=pr_data):
            ok, reason, _, _ = pr_build.verify_build_allowed(
                "github.com",
                "acme/subapp",
                "99",
                pr_head,
                cache_root=self.cache_root,
                reset_worktree=True,
            )
        self.assertTrue(ok, reason)
        self.assertEqual((sub_wt / "Kit.swift").read_text(encoding="utf-8"), "public let k = 1\n")
        self.assertFalse((sub_wt / "Package.resolved").exists())


if __name__ == "__main__":
    unittest.main()
