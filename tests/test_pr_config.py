"""Tests for scripts/pr-config.py and scripts/pr-config-mcp.py (MCP App server)."""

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


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pr_config = _load("pr_config_test", REPO_ROOT / "scripts" / "pr-config.py")
pr_mcp = _load("pr_config_mcp_test", REPO_ROOT / "scripts" / "pr-config-mcp.py")


class PrConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        # notify resolves these paths on import, so changing HOME in a test does not hide the machine's own settings.
        for name in ("CONFIG_ENV_PATH", "AGY_CONFIG_PATH"):
            patcher = mock.patch.object(pr_config.notify, name, self.base / "no-saved-settings" / name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config_env = self.base / "config.env"
        self.agy_config = self.base / "config.json"
        self.state_dir = self.base / "state"
        self.state_dir.mkdir()
        self.agy_config.write_text(
            json.dumps(
                {
                    "sidecars": {
                        "swift-pr-reviewer/pr-watcher": {
                            "argumentValues": {
                                "WATCHED_REPOS": "acme/ios-app",
                                "REVIEW_MODE": "dry-run",
                                "NOTIFY_CHANNEL": "macos",
                                "WEBHOOK_URL": "https://hooks.example.com/secret-token",
                                "XCODE_SCHEME": "auto",
                            }
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_validate_setting_rejects_invalid_values(self) -> None:
        invalid_cases = [
            ("UNKNOWN_KEY", "1"),
            ("REVIEW_MODE", "approve"),
            ("NOTIFY_CHANNEL", "sms"),
            ("NOTIFY_CHANNEL", ""),
            ("WEBHOOK_URL", "javascript:alert(1)"),
            ("WEBHOOK_URL", "https://example.com/a b"),
            ("WATCHED_REPOS", "../bad"),
            ("WATCHED_REPOS", ""),
            ("GITHUB_HOST", "https://github.com"),
            ("GITHUB_USERNAME", "bad user!"),
            ("TRUSTED_AUTHORS", "alice,bad!user"),
            ("MAX_PRS_PER_RUN", "0"),
            ("MAX_PRS_PER_RUN", "99"),
            ("BUILD_TIMEOUT_MINUTES", "abc"),
            ("GH_TIMEOUT_SECONDS", "1"),
            ("SIMULATOR_NAME", "iPad\nInjected=1"),
            ("SIMULATOR_NAME", 'iPad "Pro"'),
            ("SIMULATOR_NAME", "iPad,iPhone"),
        ]
        for key, val in invalid_cases:
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {key}={val!r}"):
                pr_config.validate_setting(key, val)

    def test_apply_updates_masks_webhook_preserves_symlink_and_mode_600(self) -> None:
        real_env = self.base / "real.env"
        real_env.write_text('# keep comment\nCUSTOM_NOTE="hello"\n', encoding="utf-8")
        os.chmod(real_env, 0o644)
        self.config_env.symlink_to(real_env)

        with mock.patch.dict(os.environ, {}, clear=True):
            pr_config.apply_updates(
                {
                    "REVIEW_MODE": "draft",
                    "NOTIFY_CHANNEL": "macos,teams,teams",
                    "INCLUDE_DRAFTS": True,
                    "SIMULATOR_NAME": "iPad Pro 13-inch (M5)",
                    "WEBHOOK_URL": "https://prod.example.com/webhook?sig=topsecret",
                },
                config_env_path=self.config_env,
            )
            self.assertTrue(self.config_env.is_symlink())
            self.assertEqual(real_env.stat().st_mode & 0o777, 0o600)
            content = real_env.read_text(encoding="utf-8")
            self.assertIn("# keep comment", content)
            self.assertIn('CUSTOM_NOTE="hello"', content)
            self.assertIn('NOTIFY_CHANNEL="macos,teams"', content)

            snap = pr_config.get_snapshot(
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )
            self.assertEqual(snap["settings"]["REVIEW_MODE"], "draft")
            self.assertEqual(snap["sources"]["REVIEW_MODE"], "config.env")
            self.assertEqual(snap["settings"]["SIMULATOR_NAME"], "iPad Pro 13-inch (M5)")
            self.assertTrue(snap["webhook_configured"])
            self.assertEqual(snap["settings"]["WEBHOOK_URL"], "")
            rendered = pr_config.format_snapshot_text(snap)
            self.assertNotIn("topsecret", rendered)
            self.assertNotIn("secret-token", rendered)
            self.assertIn("(configured)", rendered)

            pr_config.unset_settings(["REVIEW_MODE"], config_env_path=self.config_env)
            snap2 = pr_config.get_snapshot(
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )
            self.assertEqual(snap2["settings"]["REVIEW_MODE"], "dry-run")
            self.assertEqual(snap2["sources"]["REVIEW_MODE"], "config.json")

    def _snapshot(self) -> dict:
        return pr_config.get_snapshot(
            config_env_path=self.config_env, agy_config_path=self.agy_config, state_dir=self.state_dir
        )

    def _set_app_values(self, **values: str) -> None:
        data = json.loads(self.agy_config.read_text(encoding="utf-8"))
        data["sidecars"]["swift-pr-reviewer/pr-watcher"]["argumentValues"].update(values)
        self.agy_config.write_text(json.dumps(data), encoding="utf-8")

    def test_clearing_a_setting_overrides_the_app_value(self) -> None:
        self._set_app_values(
            TRUSTED_AUTHORS="alice", GITHUB_USERNAME="bob", XCODE_SCHEME="App", SIMULATOR_NAME="iPhone 17"
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self._snapshot()["settings"]["TRUSTED_AUTHORS"], "alice")
            pr_config.apply_updates({key: "" for key in pr_config.CLEARED_VALUES}, config_env_path=self.config_env)
            snap = self._snapshot()
            for key in pr_config.CLEARED_VALUES:
                self.assertEqual(snap["settings"][key], "", key)
                self.assertEqual(snap["sources"][key], "config.env", key)
            self.assertFalse(snap["webhook_configured"])
            with mock.patch.object(pr_config.notify, "CONFIG_ENV_PATH", self.config_env), mock.patch.object(
                pr_config.notify, "AGY_CONFIG_PATH", self.agy_config
            ):
                self.assertEqual(pr_config.notify.load_trusted_authors(), set())

            pr_config.unset_settings(["TRUSTED_AUTHORS"], config_env_path=self.config_env)
            self.assertEqual(self._snapshot()["settings"]["TRUSTED_AUTHORS"], "alice")

    def test_saving_one_setting_leaves_the_others_following_the_app(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            pr_config.apply_updates({"NOTIFY_CHANNEL": "teams"}, config_env_path=self.config_env)
            self._set_app_values(REVIEW_MODE="comment", WATCHED_REPOS="acme/other")
            settings = self._snapshot()["settings"]
        self.assertEqual(settings["NOTIFY_CHANNEL"], "teams")
        self.assertEqual(settings["REVIEW_MODE"], "comment")
        self.assertEqual(settings["WATCHED_REPOS"], "acme/other")

    def test_reports_saved_values_that_an_environment_variable_overrides(self) -> None:
        with mock.patch.dict(os.environ, {"REVIEW_MODE": "comment"}, clear=True):
            pr_config.apply_updates({"REVIEW_MODE": "draft", "MAX_PRS_PER_RUN": 2}, config_env_path=self.config_env)
            sources = self._snapshot()["sources"]
        overridden = pr_config.overridden_keys(["REVIEW_MODE", "MAX_PRS_PER_RUN"], sources)
        self.assertEqual(overridden, ["REVIEW_MODE"])
        self.assertIn("REVIEW_MODE (env)", pr_config.overridden_message(overridden, sources))

    def _write_state(self, **entry: object) -> Path:
        state_path = self.state_dir / "state.json"
        state_path.write_text(json.dumps({"acme/ios-app#327": entry}), encoding="utf-8")
        return state_path

    def test_reset_keeps_the_pr_tracked_and_the_next_poll_reviews_it(self) -> None:
        sha = "d" * 40
        self._write_state(head_sha=sha, status="issues", pr_state="OPEN", attempts=2, updated_at=100)
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                pr_config.reset_pr_state("not-a-pr-key", state_dir=self.state_dir)
            self.assertFalse(pr_config.reset_pr_state("acme/ios-app#1", state_dir=self.state_dir))

        watch_prs = pr_config.watch_prs
        env = {"WATCHED_REPOS": "acme/ios-app", "HOME": str(self.base)}
        pr = {"number": 327, "title": "t", "url": "u", "author": {"login": "a"}, "headRefOid": sha, "state": "OPEN"}

        def dry_run_launches() -> int:
            # GitHub no longer lists the PR, because a COMMENT review clears the review request.
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                watch_prs, "fetch_review_requests", return_value=[]
            ), mock.patch.object(watch_prs, "fetch_pr_status", return_value=dict(pr)), mock.patch(
                "builtins.print"
            ) as printed:
                cfg = watch_prs.load_config(data_dir_override=str(self.state_dir))
                watch_prs.poll_once(cfg, mode="headless", dry_run=True)
            return sum("Would review acme/ios-app#327" in str(call) for call in printed.call_args_list)

        self.assertEqual(dry_run_launches(), 0)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(pr_config.reset_pr_state("acme/ios-app#327", state_dir=self.state_dir))
        self.assertEqual(dry_run_launches(), 1)

    def test_reset_is_refused_only_while_a_review_is_active(self) -> None:
        now = int(pr_config.time.time())
        with mock.patch.dict(os.environ, {}, clear=True):
            state_path = self._write_state(head_sha="abcdef1", status="pending", attempts=1, updated_at=now)
            before = state_path.read_text(encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "being reviewed"):
                pr_config.reset_pr_state("acme/ios-app#327", state_dir=self.state_dir)
            self.assertEqual(state_path.read_text(encoding="utf-8"), before)
            self._write_state(head_sha="abcdef1", status="pending", attempts=1, updated_at=now - 8 * 3600)
            self.assertTrue(pr_config.reset_pr_state("acme/ios-app#327", state_dir=self.state_dir))

    def test_settings_are_read_only_during_automated_reviews(self) -> None:
        with mock.patch.dict(os.environ, {pr_config.watch_prs.UNATTENDED_ENV: "1"}, clear=True):
            for change in (
                lambda: pr_config.apply_updates({"REVIEW_MODE": "draft"}, config_env_path=self.config_env),
                lambda: pr_config.unset_settings(["REVIEW_MODE"], config_env_path=self.config_env),
                lambda: pr_config.reset_pr_state("acme/ios-app#327", state_dir=self.state_dir),
                lambda: pr_config.send_test_notification(
                    config_env_path=self.config_env, agy_config_path=self.agy_config
                ),
            ):
                with self.assertRaisesRegex(ValueError, "read-only"):
                    change()
            self.assertFalse(self.config_env.exists())
            self.assertEqual(self._snapshot()["settings"]["REVIEW_MODE"], "dry-run")

    def test_only_viewing_tools_are_visible_in_chat(self) -> None:
        in_chat = {t["name"] for t in pr_mcp.TOOLS if "model" in t["_meta"]["ui"]["visibility"]}
        self.assertEqual(in_chat, {"open_settings", "get_settings"})
        self.assertTrue(all("app" in t["_meta"]["ui"]["visibility"] for t in pr_mcp.TOOLS))

    def test_mcp_app_stdio_protocol_and_round_trip(self) -> None:
        # Check initialize, resources/list, resources/read, tools/list, and tools/call over real stdio.
        env = {
            **os.environ,
            "HOME": str(self.base),
            "STATE_DIR": str(self.state_dir),
        }
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "resources/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": pr_mcp.UI_RESOURCE_URI}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "update_settings", "arguments": {"updates": {"REVIEW_MODE": "draft"}}},
            },
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "open_settings", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 7, "method": "unknown/method", "params": {}},
        ]
        stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "pr-config-mcp.py")],
            input=stdin_payload,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        replies = {json.loads(line)["id"]: json.loads(line) for line in proc.stdout.splitlines() if line.strip()}
        self.assertIn("io.modelcontextprotocol/ui", replies[1]["result"]["capabilities"]["extensions"])
        self.assertEqual(replies[2]["result"]["resources"][0]["mimeType"], "text/html;profile=mcp-app")
        version = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"]
        self.assertEqual(replies[1]["result"]["serverInfo"]["version"], version)
        self.assertIn(f'version: "{version}"', replies[3]["result"]["contents"][0]["text"])
        self.assertIn("ui/initialize", replies[3]["result"]["contents"][0]["text"])
        open_tool = next(t for t in replies[4]["result"]["tools"] if t["name"] == "open_settings")
        self.assertEqual(open_tool["_meta"]["ui"]["resourceUri"], pr_mcp.UI_RESOURCE_URI)
        entrypoints = open_tool["_meta"]["com.google.antigravity/ui"]["entrypoints"]
        self.assertEqual({e["type"] for e in entrypoints}, {"aux_pane", "global"})
        self.assertFalse(replies[5]["result"]["isError"])
        self.assertEqual(replies[6]["result"]["structuredContent"]["settings"]["REVIEW_MODE"], "draft")
        self.assertEqual(replies[7]["error"]["code"], -32601)

    def test_schedule_validation_and_round_trip(self) -> None:
        invalid_cases = [
            ("REVIEWER_PAUSED", "maybe"),
            ("SCHEDULE_DAYS", ""),
            ("SCHEDULE_DAYS", "mon,funday"),
            ("SCHEDULE_START", "24:00"),
            ("SCHEDULE_START", "8:00"),
            ("SCHEDULE_END", "25:00"),
            ("SCHEDULE_END", "12:60"),
            ("SCHEDULE_TIMEZONE", "Not/A_Zone"),
            ("DEVICE_FAMILY", "tvos"),
        ]
        for key, val in invalid_cases:
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {key}={val!r}"):
                pr_config.validate_setting(key, val)

        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "different times"):
                pr_config.apply_updates(
                    {"SCHEDULE_START": "09:00", "SCHEDULE_END": "09:00"},
                    config_env_path=self.config_env,
                )
            pr_config.apply_updates(
                {
                    "REVIEWER_PAUSED": True,
                    "SCHEDULE_DAYS": "fri, mon, wed, tue, thu",
                    "SCHEDULE_START": "08:00",
                    "SCHEDULE_END": "17:00",
                    "SCHEDULE_TIMEZONE": "America/Los_Angeles",
                    "DEVICE_FAMILY": "iPad",
                },
                config_env_path=self.config_env,
            )
            snap = self._snapshot()
            self.assertEqual(snap["settings"]["REVIEWER_PAUSED"], "true")
            self.assertEqual(snap["settings"]["SCHEDULE_DAYS"], "mon,tue,wed,thu,fri")
            self.assertEqual(snap["settings"]["SCHEDULE_START"], "08:00")
            self.assertEqual(snap["settings"]["SCHEDULE_END"], "17:00")
            self.assertEqual(snap["settings"]["SCHEDULE_TIMEZONE"], "America/Los_Angeles")
            self.assertEqual(snap["settings"]["DEVICE_FAMILY"], "ipad")
            self.assertEqual(snap["schedule_status"]["reason"], "paused")
            self.assertEqual(snap["schedule_status"]["preset"], "weekdays_8_5")

            # Clearing timezone writes sentinel 'local' and resolves back to empty.
            pr_config.apply_updates({"SCHEDULE_TIMEZONE": ""}, config_env_path=self.config_env)
            snap2 = self._snapshot()
            self.assertEqual(snap2["settings"]["SCHEDULE_TIMEZONE"], "")

    def test_trigger_run_now_launches_or_queues_and_enforces_guards(self) -> None:
        self._write_state(head_sha="abcdef1", status="clean", attempts=1, updated_at=100)
        with mock.patch.dict(os.environ, {pr_config.watch_prs.UNATTENDED_ENV: "1"}, clear=True):
            with self.assertRaisesRegex(ValueError, "read-only"):
                pr_config.trigger_run_now(
                    config_env_path=self.config_env,
                    agy_config_path=self.agy_config,
                    state_dir=self.state_dir,
                )

        # Reject repo not in WATCHED_REPOS.
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "WATCHED_REPOS"):
                pr_config.trigger_run_now(
                    "other/repo#5",
                    config_env_path=self.config_env,
                    agy_config_path=self.agy_config,
                    state_dir=self.state_dir,
                )

        # Fallback queue mode when neither agentapi nor agy is on PATH.
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            pr_config.shutil, "which", return_value=None
        ):
            res_all = pr_config.trigger_run_now(
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )
            self.assertTrue(res_all["queued"])
            self.assertFalse(res_all["started"])
            res_pr = pr_config.trigger_run_now(
                "acme/ios-app#327",
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )
            self.assertTrue(res_pr["queued"])
            meta = pr_config.watch_prs.load_meta(self.state_dir / "meta.json")
            self.assertGreater(meta.get("manual_run_requested_at", 0), 0)
            self.assertEqual(meta.get("force_review_prs"), ["acme/ios-app#327"])
            state = pr_config.watch_prs.load_state(self.state_dir / "state.json")
            self.assertEqual(state["acme/ios-app#327"]["head_sha"], "")

        # Immediate detached launch when agentapi is on PATH.
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            pr_config.shutil, "which", side_effect=lambda name: "/usr/local/bin/agentapi" if name == "agentapi" else None
        ), mock.patch.object(pr_config.subprocess, "Popen") as mocked_popen:
            res_live = pr_config.trigger_run_now(
                "acme/ios-app#327",
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )
            self.assertTrue(res_live["started"])
            self.assertEqual(res_live["mode"], "sidecar")
            cmd = mocked_popen.call_args.args[0]
            self.assertIn("--ignore-schedule", cmd)
            self.assertIn("--only-pr", cmd)
            self.assertIn("acme/ios-app#327", cmd)

        # Refuse review_pr_now while review is actively pending.
        now = int(pr_config.time.time())
        self._write_state(head_sha="abcdef1", status="pending", attempts=1, updated_at=now)
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "being reviewed"):
                pr_config.trigger_run_now(
                    "acme/ios-app#327",
                    config_env_path=self.config_env,
                    agy_config_path=self.agy_config,
                    state_dir=self.state_dir,
                )

        # When agy exists WITHOUT an installed launchd plist, queue instead of starting headless mode.
        missing_plist = self.base / "missing.plist"
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            pr_config.shutil, "which", side_effect=lambda name: "/usr/local/bin/agy" if name == "agy" else None
        ), mock.patch.object(pr_config, "_headless_plist_path", return_value=missing_plist), mock.patch.object(
            pr_config.subprocess, "Popen"
        ) as mocked_popen:
            res_no_plist = pr_config.trigger_run_now(
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )
            self.assertTrue(res_no_plist["queued"])
            self.assertFalse(res_no_plist["started"])
            mocked_popen.assert_not_called()

        # When agy AND the installed launchd plist exist, launch headless mode.
        installed_plist = self.base / "installed.plist"
        installed_plist.write_text("<plist/>", encoding="utf-8")
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            pr_config.shutil, "which", side_effect=lambda name: "/usr/local/bin/agy" if name == "agy" else None
        ), mock.patch.object(pr_config, "_headless_plist_path", return_value=installed_plist), mock.patch.object(
            pr_config.subprocess, "Popen"
        ) as mocked_popen:
            res_headless = pr_config.trigger_run_now(
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )
            self.assertTrue(res_headless["started"])
            self.assertEqual(res_headless["mode"], "headless")
            self.assertIn("headless", mocked_popen.call_args.args[0])

        # When review.lock is active, queue instead of claiming 'Started'.
        lock_owner = pr_config.watch_prs.acquire_lock(self.state_dir / "review.lock", stale_seconds=3600)
        assert lock_owner
        try:
            with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
                pr_config.shutil, "which", side_effect=lambda name: "/usr/local/bin/agentapi" if name == "agentapi" else None
            ), mock.patch.object(pr_config.subprocess, "Popen") as mocked_popen:
                res_busy = pr_config.trigger_run_now(
                    config_env_path=self.config_env,
                    agy_config_path=self.agy_config,
                    state_dir=self.state_dir,
                )
                self.assertTrue(res_busy["queued"])
                self.assertFalse(res_busy["started"])
                self.assertIn("running right now", res_busy["message"])
                mocked_popen.assert_not_called()
        finally:
            pr_config.watch_prs.release_lock(self.state_dir / "review.lock", owner=lock_owner)

        # format_snapshot_text surfaces schedule warnings.
        snap = self._snapshot()
        snap["schedule_status"]["warnings"] = ["Invalid SCHEDULE_DAYS 'mon-fri'; using every day."]
        self.assertIn("Warning: Invalid SCHEDULE_DAYS", pr_config.format_snapshot_text(snap))

    def test_mcp_ui_includes_schedule_controls_and_review_now_button(self) -> None:
        html = pr_mcp.UI_HTML_PATH.read_text(encoding="utf-8")
        for token in (
            "Schedule &amp; Controls",
            'id="pauseBtn"',
            'id="runNowBtn"',
            'data-preset="24x7"',
            'data-preset="weekdays_8_5"',
            'data-preset="custom"',
            'id="saveScheduleBtn"',
            '"Review now"',
            'callTool("review_pr_now"',
            'callTool("run_now"',
            'data-family="auto"',
            'data-family="iphone"',
            'data-family="ipad"',
            'id="autoRefreshToggle"',
            'id="refreshIntervalSelect"',
            'id="kpiGrid"',
            'id="filterPills"',
            'id="repoFilter"',
            'id="prSearch"',
            "st.warnings",
            '["true", "1", "yes"]',
            "ui/open-link",
            "hostCapabilities.openLinks",
            "overflow-wrap: anywhere",
            'class="kpi" data-filter="open"',
            "lastTrackedSignature",
            "data-focus-key",
            "data-ts",
            "applySnapshotKeys(",
        ):
            self.assertIn(token, html)
        toggle_fn = html.split("async function togglePause()", 1)[1].split("async function saveSchedule()", 1)[0]
        self.assertNotIn("renderSnapshot(", toggle_fn)
        silent_fn = html.split("async function silentRefresh()", 1)[1].split("function syncLiveControlsUI()", 1)[0]
        self.assertNotIn("setStatus(", silent_fn)
        for fn_name in ("clearWebhook", "removeOverride", "saveSchedule"):
            body = html.split(f"async function {fn_name}(", 1)[1].split("async function ", 1)[0]
            self.assertIn("applySnapshotKeys(", body, f"{fn_name} must preserve unsaved edits to other fields")
            self.assertNotIn("renderSnapshot(", body, f"{fn_name} must not reset the whole form")
        for fn_name in ("runNow", "reviewPrNow", "resetPr"):
            body = html.split(f"async function {fn_name}(", 1)[1].split("document.querySelectorAll", 1)[0]
            if "async function " in body:
                body = body.split("async function ", 1)[0]
            self.assertIn("preserveForm: true", body, f"{fn_name} must preserve unsaved form edits")

    def test_dashboard_summary_and_enriched_pr_entries(self) -> None:
        state_path = self.state_dir / "state.json"
        state_path.write_text(
            json.dumps(
                {
                    "acme/ios-app#1": {"head_sha": "aaa1111", "status": "pending", "pr_state": "OPEN", "attempts": 1, "updated_at": 300},
                    "acme/ios-app#2": {"head_sha": "bbb2222", "status": "clean", "pr_state": "OPEN", "attempts": 1, "updated_at": 200},
                    "acme/core-kit#3": {
                        "head_sha": "ccc3333",
                        "status": "failed",
                        "pr_state": "OPEN",
                        "attempts": 3,
                        "error": "Timed out",
                        "gave_up": True,
                        "updated_at": 100,
                    },
                    "acme/ios-app#4": {"head_sha": "ddd4444", "status": "clean", "pr_state": "MERGED", "attempts": 1, "updated_at": 50},
                }
            ),
            encoding="utf-8",
        )
        pr_config.watch_prs.save_meta(self.state_dir / "meta.json", {"force_review_prs": ["acme/ios-app#2"]})
        snap = self._snapshot()
        summary = snap["dashboard_summary"]
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["open"], 3)
        self.assertEqual(summary["pending"], 1)
        self.assertEqual(summary["clean"], 1)
        self.assertEqual(summary["attention"], 1)
        self.assertEqual(summary["queued"], 1)
        self.assertEqual(summary["closed_merged"], 1)
        self.assertEqual(summary["repos"], ["acme/core-kit", "acme/ios-app"])
        self.assertGreater(snap["generated_at"], 0)

        by_key = {item["pr_key"]: item for item in snap["tracked_prs"]}
        self.assertEqual(by_key["acme/ios-app#2"]["url"], "https://github.com/acme/ios-app/pull/2")
        self.assertTrue(by_key["acme/ios-app#2"]["queued"])
        self.assertEqual(by_key["acme/core-kit#3"]["error"], "Timed out")
        self.assertTrue(by_key["acme/core-kit#3"]["gave_up"])
        self.assertEqual(by_key["acme/core-kit#3"]["attempts"], 3)

    def test_find_agentapi_and_queued_status_polish(self) -> None:
        fake_exe = self.base / "agentapi"
        fake_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_exe.chmod(0o644)
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_AGENTAPI_EXE": str(fake_exe)}, clear=True), mock.patch.object(
            pr_config.watch_prs.shutil, "which", return_value=None
        ):
            self.assertIsNone(pr_config.watch_prs.find_agentapi())
        fake_exe.chmod(0o755)
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_AGENTAPI_EXE": str(fake_exe)}, clear=True), mock.patch.object(
            pr_config.watch_prs.shutil, "which", return_value=None
        ):
            self.assertEqual(pr_config.watch_prs.find_agentapi(), str(fake_exe))
            snap_live = self._snapshot()
            self.assertEqual(snap_live["run_now_available"], "sidecar")

        # Relative ANTIGRAVITY_AGENTAPI_EXE must resolve to an absolute runnable path even when '.' is not on PATH.
        rel_dir = self.base / "rel_bin"
        rel_dir.mkdir()
        rel_exe = rel_dir / "agentapi"
        marker = self.base / "rel_invoked.txt"
        rel_exe.write_text(f'#!/bin/sh\nprintf "%s" "$1:$2" > "{marker}"\n', encoding="utf-8")
        rel_exe.chmod(0o755)
        prev_cwd = os.getcwd()
        try:
            os.chdir(rel_dir)
            with mock.patch.dict(
                os.environ,
                {"ANTIGRAVITY_AGENTAPI_EXE": "./agentapi", "PATH": "/usr/bin:/bin"},
                clear=True,
            ):
                self.assertEqual(pr_config.watch_prs.find_agentapi(), os.path.join(os.getcwd(), "agentapi"))
                self.assertEqual(pr_config.watch_prs.invoke_sidecar_agent("hello"), 0)
        finally:
            os.chdir(prev_cwd)
        self.assertEqual(marker.read_text(encoding="utf-8"), "new-conversation:hello")

        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            pr_config.watch_prs.shutil, "which", return_value=None
        ):
            res_queued = pr_config.trigger_run_now(
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )
            self.assertTrue(res_queued["queued"])
            self.assertIn("~1 minute", res_queued["message"])
            self.assertIn("next hourly poll", res_queued["message"])
            self.assertIn("outside the watcher process", res_queued["message"])
            snap = self._snapshot()
            self.assertIn("Pending manual run: queued (~1 min in App, hourly in headless)", pr_config.format_snapshot_text(snap))

        html = pr_mcp.UI_HTML_PATH.read_text(encoding="utf-8")
        self.assertIn('parts.join(" · ")', html)
        self.assertIn("Manual run queued (~1 min in App, hourly in headless)", html)
        self.assertIn("PRs queued (~1 min in App)", html)
        self.assertIn("review-requested:@me", html)
        self.assertIn("runNowBtn.title", html)

    def test_scan_open_prs_cache_merge_and_mcp_tool(self) -> None:
        self.config_env.write_text(
            'WATCHED_REPOS="acme/ios-app,acme/gone"\nGITHUB_USERNAME="alice"\n',
            encoding="utf-8",
        )
        # Seed local state.json for #10 (clean) and #99 (merged, not in open PR list).
        (self.state_dir / "state.json").write_text(
            json.dumps(
                {
                    "acme/ios-app#10": {"head_sha": "aaa1111", "status": "clean", "pr_state": "OPEN", "attempts": 1, "updated_at": 500},
                    "acme/ios-app#99": {"head_sha": "zzz9999", "status": "clean", "pr_state": "MERGED", "attempts": 1, "updated_at": 200},
                }
            ),
            encoding="utf-8",
        )
        pr_config.watch_prs.save_meta(self.state_dir / "meta.json", {"force_review_prs": ["acme/ios-app#11"]})

        fake_open = [
            {
                "number": 10,
                "title": "Fix crash on launch\n\tnow",
                "author": {"login": "bob"},
                "url": "https://github.com/acme/ios-app/pull/10",
                "headRefOid": "aaa1111",
                "isDraft": False,
                "reviewRequests": [{"login": "Alice"}],
                "updatedAt": "2026-12-30T10:00:00Z",
                "isCrossRepository": False,
            },
            {
                "number": 11,
                "title": "My own draft PR",
                "author": {"login": "alice"},
                "url": "https://github.com/acme/ios-app/pull/11",
                "headRefOid": "bbb2222",
                "isDraft": True,
                "reviewRequests": [],
                "updatedAt": "2026-12-30T12:00:00Z",
                "isCrossRepository": False,
            },
        ]

        def fake_run(cmd: list[str], **_kwargs: object) -> mock.Mock:
            repo_arg = cmd[cmd.index("--repo") + 1]
            if repo_arg.endswith("/acme/gone"):
                return mock.Mock(returncode=1, stdout="", stderr="not found")
            return mock.Mock(returncode=0, stdout=json.dumps(fake_open), stderr="")

        with mock.patch.object(pr_config.shutil, "which", return_value="/usr/bin/gh"), mock.patch.object(
            pr_config.subprocess, "run", side_effect=fake_run
        ):
            res = pr_config.scan_open_prs(
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )

        self.assertEqual(len(res["prs"]), 2)
        self.assertEqual(len(res["errors"]), 1)
        self.assertEqual(res["errors"][0]["repo"], "acme/gone")
        cache_path = self.state_dir / "open-prs-cache.json"
        self.assertTrue(cache_path.is_file())
        self.assertEqual(cache_path.stat().st_mode & 0o777, 0o600)

        # Snapshot reads cache without calling gh and merges fresh state.json + queued flags.
        with mock.patch.object(pr_config.subprocess, "run") as no_gh:
            snap = self._snapshot()
            no_gh.assert_not_called()

        summary = snap["dashboard_summary"]
        self.assertEqual(summary["open"], 2)
        self.assertEqual(summary["requested"], 1)
        self.assertEqual(summary["clean"], 1)
        self.assertEqual(summary["queued"], 1)
        self.assertEqual(summary["closed_merged"], 1)
        self.assertEqual(summary["total"], 3)

        by_key = {p["pr_key"]: p for p in snap["open_prs"]}
        self.assertEqual(by_key["acme/ios-app#10"]["title"], "Fix crash on launch now")
        self.assertTrue(by_key["acme/ios-app#10"]["requested_me"])
        self.assertEqual(by_key["acme/ios-app#10"]["status"], "clean")
        self.assertTrue(by_key["acme/ios-app#10"]["tracked"])
        self.assertTrue(by_key["acme/ios-app#11"]["authored_by_me"])
        self.assertTrue(by_key["acme/ios-app#11"]["is_draft"])
        self.assertTrue(by_key["acme/ios-app#11"]["queued"])
        self.assertFalse(by_key["acme/ios-app#11"]["tracked"])

        # Removing a repo from WATCHED_REPOS hides its cached open PRs immediately.
        self.config_env.write_text('WATCHED_REPOS="acme/other"\n', encoding="utf-8")
        self.assertEqual(self._snapshot()["open_prs"], [])

        # MCP server registers scan_open_prs as app-only.
        tool = next(t for t in pr_mcp.TOOLS if t["name"] == "scan_open_prs")
        self.assertEqual(tool["_meta"]["ui"]["visibility"], ["app"])
        with mock.patch.object(pr_mcp.pr_config, "scan_open_prs", return_value=res), mock.patch.object(
            pr_mcp.pr_config, "get_snapshot", return_value=snap
        ):
            out = pr_mcp.handle_tool_call("scan_open_prs", {})
        self.assertFalse(out["isError"])
        self.assertEqual(out["structuredContent"]["scan_open_prs"]["count"], 2)

        html = pr_mcp.UI_HTML_PATH.read_text(encoding="utf-8")
        for token in (
            'id="scanOpenPrsBtn"',
            'callTool("scan_open_prs"',
            'callTool("get_dashboard_snapshot"',
            'data-filter="requested"',
            'id="scanErrorsWrap"',
            "mergeDashboardPrs(",
            "new commits since review",
            "reviewer assigned",
            "Limit reached (100 open PRs)",
            "lastScanError",
        ):
            self.assertIn(token, html)

    def test_open_prs_review_fixes_and_model_redaction(self) -> None:
        self.assertEqual(pr_config.OPEN_PRS_LIMIT_PER_REPO, 100)
        self.config_env.write_text(
            'WATCHED_REPOS="acme/ios-app,acme/team-repo"\nGITHUB_USERNAME="alice"\n',
            encoding="utf-8",
        )
        secret_title = "SENTINEL_TITLE_XYZ"
        secret_author = "sentinel-author-xyz"
        secret_err = "SENTINEL_ERR_XYZ"

        # 1. Stale review (clean at 1111111, newer commit 2222222), team request, other reviewer, and 100-PR limit.
        full_100 = [
            {
                "number": 100 + i,
                "title": f"{secret_title} {i}" if i == 0 else f"PR {i}",
                "author": {"login": secret_author if i == 0 else "bob"},
                "url": f"https://github.com/acme/ios-app/pull/{100 + i}",
                "headRefOid": "2222222" if i == 0 else f"sha{i:04d}",
                "isDraft": False,
                "reviewRequests": [{"login": "carol"}] if i == 0 else [],
                "updatedAt": "2026-12-30T10:00:00Z",
                "isCrossRepository": False,
            }
            for i in range(100)
        ]
        team_pr = [
            {
                "number": 55,
                "title": "Team review PR",
                "author": {"login": "dave"},
                "url": "https://github.com/acme/team-repo/pull/55",
                "headRefOid": "5555555",
                "isDraft": False,
                "reviewRequests": [{"name": "ios-core", "slug": "acme/ios-core"}],
                "updatedAt": "2026-12-30T11:00:00Z",
                "isCrossRepository": False,
            }
        ]

        def fake_scan(cmd: list[str], **_kwargs: object) -> mock.Mock:
            repo_arg = cmd[cmd.index("--repo") + 1]
            if "--search" in cmd:
                if repo_arg.endswith("/acme/team-repo"):
                    return mock.Mock(returncode=0, stdout=json.dumps([{"number": 55}]), stderr="")
                return mock.Mock(returncode=0, stdout="[]", stderr="")
            if repo_arg.endswith("/acme/ios-app"):
                return mock.Mock(returncode=0, stdout=json.dumps(full_100), stderr="")
            return mock.Mock(returncode=0, stdout=json.dumps(team_pr), stderr="")

        with mock.patch.object(pr_config, "_find_gh", return_value="/opt/homebrew/bin/gh"), mock.patch.object(
            pr_config.subprocess, "run", side_effect=fake_scan
        ):
            res = pr_config.scan_open_prs(
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )

        # Truncation flag set for acme/ios-app; team request counted as requested_me.
        self.assertEqual(res["truncated_repos"], ["acme/ios-app"])
        scan_by_key = {p["pr_key"]: p for p in res["prs"]}
        self.assertTrue(scan_by_key["acme/ios-app#100"]["has_reviewers"])
        self.assertFalse(scan_by_key["acme/ios-app#100"]["requested_me"])
        self.assertTrue(scan_by_key["acme/team-repo#55"]["requested_me"])

        # Seed clean review for #100 at older commit 1111111 and MERGED state newer than scan for #101.
        newer_ts = res["scanned_at"] + 10
        (self.state_dir / "state.json").write_text(
            json.dumps(
                {
                    "acme/ios-app#100": {
                        "head_sha": "1111111",
                        "status": "clean",
                        "pr_state": "OPEN",
                        "attempts": 1,
                        "updated_at": res["scanned_at"] - 10,
                    },
                    "acme/ios-app#101": {
                        "head_sha": "sha0001",
                        "status": "clean",
                        "pr_state": "MERGED",
                        "attempts": 1,
                        "updated_at": newer_ts,
                        "closed_at": newer_ts,
                    },
                }
            ),
            encoding="utf-8",
        )

        # Verify stale review and merged precedence in full snapshot.
        full_snap = self._snapshot()
        self.assertEqual(full_snap["open_prs_truncated"], ["acme/ios-app"])
        open_by_key = {p["pr_key"]: p for p in full_snap["open_prs"]}
        self.assertNotIn("acme/ios-app#101", open_by_key)
        pr100 = open_by_key["acme/ios-app#100"]
        self.assertTrue(pr100["stale_review"])
        self.assertEqual(pr100["status"], "")
        self.assertEqual(pr100["last_reviewed_sha"], "1111111")
        self.assertEqual(pr100["last_review_status"], "clean")
        self.assertEqual(full_snap["dashboard_summary"]["clean"], 0)
        self.assertEqual(full_snap["dashboard_summary"]["requested"], 1)
        self.assertEqual(full_snap["dashboard_summary"]["closed_merged"], 1)

        # 5. Offline/failing scan keeps previous entries for the failed repo and records error.
        def fake_offline(_cmd: list[str], **_kwargs: object) -> mock.Mock:
            return mock.Mock(returncode=1, stdout="", stderr=secret_err)

        with mock.patch.object(pr_config, "_find_gh", return_value="/opt/homebrew/bin/gh"), mock.patch.object(
            pr_config.subprocess, "run", side_effect=fake_offline
        ):
            res_offline = pr_config.scan_open_prs(
                config_env_path=self.config_env,
                agy_config_path=self.agy_config,
                state_dir=self.state_dir,
            )
        self.assertEqual(len(res_offline["errors"]), 2)
        self.assertTrue(any(p["pr_key"] == "acme/team-repo#55" for p in res_offline["prs"]))
        self.assertIn("acme/ios-app", res_offline["truncated_repos"])

        # 6. _gh_env includes Homebrew directories even when PATH is minimal.
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True):
            env = pr_config._gh_env("ghe.corp.com")
            self.assertIn("/opt/homebrew/bin", env["PATH"])
            self.assertIn("/usr/local/bin", env["PATH"])
            self.assertEqual(env["GH_HOST"], "ghe.corp.com")

        # Item 2: Neither titles, authors, nor remote errors appear in format_snapshot_text(), get_settings, or open_settings.
        text = pr_config.format_snapshot_text(self._snapshot())
        self.assertNotIn(secret_title, text)
        self.assertNotIn(secret_author, text)
        self.assertNotIn(secret_err, text)
        self.assertIn("acme/ios-app#100 [new commits since review, reviewer assigned]", text)

        with mock.patch.object(pr_mcp.pr_config, "notify", pr_config.notify), mock.patch.dict(
            os.environ, {}, clear=False
        ):
            orig_get = pr_mcp.pr_config.get_snapshot

            def bound_get(include_remote_text: bool = True) -> dict[str, object]:
                return orig_get(
                    config_env_path=self.config_env,
                    agy_config_path=self.agy_config,
                    state_dir=self.state_dir,
                    include_remote_text=include_remote_text,
                )

            with mock.patch.object(pr_mcp.pr_config, "get_snapshot", side_effect=bound_get):
                for tool_name in ("get_settings", "open_settings"):
                    out = pr_mcp.handle_tool_call(tool_name, {})
                    raw_out = json.dumps(out)
                    self.assertNotIn(secret_title, raw_out)
                    self.assertNotIn(secret_author, raw_out)
                    self.assertNotIn(secret_err, raw_out)

                dash_tool = next(t for t in pr_mcp.TOOLS if t["name"] == "get_dashboard_snapshot")
                self.assertEqual(dash_tool["_meta"]["ui"]["visibility"], ["app"])
                dash_out = pr_mcp.handle_tool_call("get_dashboard_snapshot", {})
                dash_json = json.dumps(dash_out["structuredContent"])
                self.assertIn(secret_title, dash_json)
                self.assertIn(secret_author, dash_json)


if __name__ == "__main__":
    unittest.main()
