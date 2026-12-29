"""Tests for the settings panel's Update button and release dropdown (scripts/plugin_update.py)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
OLD, CURRENT, NEWEST = "1.1.0", "1.9.0", "1.10.0"  # NEWEST sorts before CURRENT as text


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(repo), *ident, *args], check=True, capture_output=True)


def make_release_repo(path: Path) -> None:
    """Create a repo with an old release that has no dropdown, two that do, and tags that must be ignored."""
    skip = shutil.ignore_patterns(".git", "__pycache__", "tests", "docs", ".github")
    shutil.copytree(REPO_ROOT, path, ignore=skip)
    _git(path, "init", "-q", "-b", "main")
    module = path / "scripts" / "plugin_update.py"
    manifest = path / "plugin.json"
    code = module.read_text(encoding="utf-8")
    for tag, version in ((OLD, OLD), (CURRENT, CURRENT), (NEWEST, NEWEST), ("1.8.0", "1.7.0")):
        if version == OLD:
            module.unlink()
        else:
            module.write_text(code, encoding="utf-8")
            module.chmod(0o755)
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["version"] = version
        manifest.write_text(json.dumps(data), encoding="utf-8")
        _git(path, "add", "-A")
        _git(path, "commit", "-q", "-m", version)
        _git(path, "tag", f"v{tag}")
    for ignored in ("v2.0.0-beta.1", "v9", "nightly"):
        _git(path, "tag", ignored)


class PluginUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.class_tmp = tempfile.TemporaryDirectory()
        cls.repo = Path(cls.class_tmp.name) / "repo"
        make_release_repo(cls.repo)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.class_tmp.cleanup()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / "home"
        self.bin_dir = base / "bin"
        self.bin_dir.mkdir()
        self.home.mkdir()
        for name in ("gh", "agy", "launchctl"):
            self._fake_bin(name, "exit 0")
        env = {"HOME": str(self.home), "PATH": f"{self.bin_dir}:{os.environ['PATH']}"}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.dest = self.home / ".gemini" / "config" / "plugins" / "swift-pr-reviewer"
        self.config_dir = self.home / ".config" / "swift-pr-reviewer"
        _git(self.repo, "checkout", "-q", f"v{CURRENT}")
        subprocess.run(["bash", str(self.repo / "install.sh")], check=True, capture_output=True)
        # Loaded from the installed copy, as Antigravity does, and not from modules other tests imported.
        for target in (mock.patch.dict(sys.modules), mock.patch.object(sys, "path", list(sys.path))):
            target.start()
            self.addCleanup(target.stop)
        for name in ("notify", "validators", "watch_prs"):
            sys.modules.pop(name, None)
        self.mcp = _load("installed_mcp", self.dest / "scripts" / "pr-config-mcp.py")
        self.mcp.plugin_update.REPO_URL = self.repo.as_uri()

    def _fake_bin(self, name: str, body: str) -> None:
        path = self.bin_dir / name
        path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def _call(self, name: str, **args: object) -> dict:
        return self.mcp.handle_tool_call(name, args)

    def _ok(self, name: str, **args: object) -> dict:
        res = self._call(name, **args)
        self.assertFalse(res["isError"], res["content"])
        return res["structuredContent"]

    def _error(self, name: str, **args: object) -> str:
        res = self._call(name, **args)
        self.assertTrue(res["isError"], res["content"])
        return res["content"][0]["text"]

    def _installed(self) -> str:
        return json.loads((self.dest / "plugin.json").read_text(encoding="utf-8"))["version"]

    def test_lists_releases_newest_first(self) -> None:
        info = self._ok("list_releases")
        self.assertEqual(info["versions"], [NEWEST, CURRENT, "1.8.0", OLD])
        self.assertEqual((info["latest"], info["installed"], info["running"]), (NEWEST, CURRENT, CURRENT))
        self.assertEqual((info["pinned"], info["blocked"]), ("", ""))

    def test_update_installs_the_newest_release_and_keeps_settings(self) -> None:
        self._ok("update_settings", updates={"MAX_PRS_PER_RUN": 3})
        synced = self.dest / "skills" / "swift-concurrency" / "SKILL.md"
        synced.parent.mkdir()
        synced.write_text("synced", encoding="utf-8")

        self.assertEqual(self._ok("install_release")["status"], "installed")
        self.assertEqual(self._installed(), NEWEST)
        self.assertTrue(synced.is_file())
        self.assertEqual(self._ok("get_settings")["settings"]["MAX_PRS_PER_RUN"], "3")
        info = self._ok("list_releases")
        self.assertEqual((info["installed"], info["running"], info["pinned"]), (NEWEST, CURRENT, ""))
        self.assertEqual(self._ok("install_release")["status"], "up_to_date")
        # Reviews can start again, and nothing is left next to the plugin.
        self.assertFalse((self.home / ".local/state/swift-pr-reviewer/review.lock").exists())
        self.assertEqual([p.name for p in self.dest.parent.iterdir()], ["swift-pr-reviewer"])

    def test_chosen_older_release_needs_confirmation_and_is_remembered(self) -> None:
        res = self._ok("install_release", version=OLD)
        self.assertEqual(res["status"], "needs_confirmation")
        self.assertIn("install.sh | bash", res["terminal_command"])
        self.assertEqual(self._installed(), CURRENT)

        self.assertEqual(self._ok("install_release", version=OLD, confirmed=True)["status"], "installed")
        self.assertEqual(self._installed(), OLD)
        self.assertEqual(self._ok("list_releases")["pinned"], OLD)

        # Choosing a release with the dropdown needs no confirmation, and Update ends the stay.
        self.assertEqual(self._ok("install_release", version=CURRENT)["status"], "installed")
        self.assertEqual(self._ok("list_releases")["pinned"], CURRENT)
        self._ok("install_release")
        self.assertEqual((self._installed(), self._ok("list_releases")["pinned"]), (NEWEST, ""))

    def test_reports_when_something_else_replaced_the_chosen_release(self) -> None:
        self._ok("install_release", version=CURRENT)
        manifest = self.dest / "plugin.json"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace(CURRENT, NEWEST), encoding="utf-8")
        info = self._ok("list_releases")
        self.assertEqual((info["pinned"], info["installed"]), (CURRENT, NEWEST))

    def test_rejects_anything_but_a_matching_published_release(self) -> None:
        for bad in ("9.9.9", "main", "--upload-pack=x", "../1.1.0", "1.1.0\n", "v1.1.0", "2.0.0-beta.1"):
            self._error("install_release", version=bad, confirmed=True)
        self._error("install_release", version=["1.1.0"])
        self.assertIn("doesn't match", self._error("install_release", version="1.8.0"))
        self.assertEqual(self._installed(), CURRENT)

    def test_failed_install_keeps_the_current_version(self) -> None:
        self._ok("install_release", version=CURRENT)
        self._fake_bin("agy", "echo invalid >&2; exit 1")
        self.assertIn("validate --strict failed", self._error("install_release"))
        self.assertEqual(self._installed(), CURRENT)
        self.assertEqual(self._ok("list_releases")["pinned"], CURRENT)

        self.mcp.plugin_update.REPO_URL = (self.home / "missing").as_uri()
        self.assertIn("Could not load the release list", self._error("list_releases"))
        self.assertIn("Could not load the release list", self._error("install_release"))

    def test_stopped_installer_restores_the_previous_copy(self) -> None:
        backup = self.dest.with_name(".swift-pr-reviewer.backup.1")
        self.dest.rename(backup)
        self.mcp.plugin_update._restore_backup(self.dest)
        self.assertEqual(self._installed(), CURRENT)
        self.assertFalse(backup.exists())

        hung = self.home / "hung"
        hung.mkdir()
        (hung / "install.sh").write_text("sleep 30\n", encoding="utf-8")
        with mock.patch.object(self.mcp.plugin_update, "INSTALL_TIMEOUT_SECONDS", 0.2):
            self.assertEqual(self.mcp.plugin_update._run_installer(hung, self.home / "log"), -1)

    def test_refused_while_a_review_runs_or_during_an_automated_review(self) -> None:
        watch_prs = self.mcp.pr_config.watch_prs
        lock = self.home / ".local" / "state" / "swift-pr-reviewer" / "review.lock"
        owner = watch_prs.acquire_lock(lock)
        self.assertIn("review is running", self._error("install_release"))
        self.assertTrue(lock.exists())
        watch_prs.release_lock(lock, owner=owner)
        with mock.patch.dict(os.environ, {watch_prs.UNATTENDED_ENV: "1"}):
            self.assertIn("read-only", self._error("install_release"))
        self.assertEqual(self._installed(), CURRENT)

    def test_refused_for_a_copy_the_installer_does_not_manage(self) -> None:
        with mock.patch.object(self.mcp.plugin_update, "PLUGIN_ROOT", REPO_ROOT):
            self.assertIn("isn't installed at", self._error("install_release"))
            self.assertIn("isn't installed at", self._ok("list_releases")["blocked"])
        with mock.patch.object(self.mcp.plugin_update.os, "access", return_value=False):
            self.assertIn("read-only", self._error("install_release"))
        self.assertEqual(self._installed(), CURRENT)

    def test_existing_launchd_setup_is_updated_too(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        (self.config_dir / "config.env").write_text('WATCHED_REPOS="acme/app"\n', encoding="utf-8")
        plist = self.home / "Library" / "LaunchAgents" / "com.sahinraj.swift-pr-reviewer.plist"
        plist.parent.mkdir(parents=True)
        plist.write_text("old", encoding="utf-8")
        self._ok("install_release")
        self.assertIn(str(self.home), plist.read_text(encoding="utf-8"))

    def test_terminal_install_and_uninstall_forget_the_chosen_release(self) -> None:
        pin = self.config_dir / "pinned-version"
        for script in (self.repo / "install.sh", self.dest / "scripts" / "uninstall.sh"):
            self.config_dir.mkdir(parents=True, exist_ok=True)
            pin.write_text(CURRENT, encoding="utf-8")
            subprocess.run(["bash", str(script)], check=True, capture_output=True)
            self.assertFalse(pin.exists(), script.name)


if __name__ == "__main__":
    unittest.main()
