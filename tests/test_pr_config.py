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

    def test_reset_pr_state_removes_entry_and_validates_key(self) -> None:
        state_path = self.state_dir / "state.json"
        state_path.write_text(
            json.dumps(
                {
                    "acme/ios-app#327": {"head_sha": "d0d2e7a", "status": "dry-run", "updated_at": 100},
                    "acme/ios-app#12": {"head_sha": "1111111", "status": "clean", "updated_at": 90},
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            pr_config.reset_pr_state("not-a-pr-key", state_dir=self.state_dir)
        self.assertTrue(pr_config.reset_pr_state("acme/ios-app#327", state_dir=self.state_dir))
        self.assertFalse(pr_config.reset_pr_state("acme/ios-app#327", state_dir=self.state_dir))
        remaining = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(list(remaining.keys()), ["acme/ios-app#12"])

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
        self.assertIn("ui/initialize", replies[3]["result"]["contents"][0]["text"])
        open_tool = next(t for t in replies[4]["result"]["tools"] if t["name"] == "open_settings")
        self.assertEqual(open_tool["_meta"]["ui"]["resourceUri"], pr_mcp.UI_RESOURCE_URI)
        entrypoints = open_tool["_meta"]["com.google.antigravity/ui"]["entrypoints"]
        self.assertEqual({e["type"] for e in entrypoints}, {"aux_pane", "global"})
        self.assertFalse(replies[5]["result"]["isError"])
        self.assertEqual(replies[6]["result"]["structuredContent"]["settings"]["REVIEW_MODE"], "draft")
        self.assertEqual(replies[7]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
