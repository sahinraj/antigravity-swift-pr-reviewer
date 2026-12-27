"""Integration tests for install.sh, scripts/uninstall.sh, and scripts/pr-worktree.sh."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_fake_bin(bin_dir: Path, name: str, body: str) -> Path:
    path = bin_dir / name
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.bin_dir = Path(self.tmp.name) / "bin"
        self.home.mkdir()
        self.bin_dir.mkdir()
        _make_fake_bin(self.bin_dir, "gh", 'echo "mock gh $*" >> "$FAKE_LOG"; exit 0')
        _make_fake_bin(self.bin_dir, "launchctl", 'echo "mock launchctl $*" >> "$FAKE_LOG"; exit 0')
        self.fake_log = Path(self.tmp.name) / "fake.log"
        self.fake_log.write_text("", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["PATH"] = f"{self.bin_dir}:{env.get('PATH', '')}"
        env["FAKE_LOG"] = str(self.fake_log)
        return env

    def test_real_install_and_headless_does_not_override_app_repos(self) -> None:
        app_cfg_path = self.home / ".gemini" / "config" / "config.json"
        app_cfg_path.parent.mkdir(parents=True)
        app_cfg_path.write_text(
            json.dumps(
                {
                    "sidecars": {
                        "swift-pr-reviewer/pr-watcher": {
                            "argumentValues": {"WATCHED_REPOS": "real/ios-app"}
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        _make_fake_bin(self.bin_dir, "agy", "exit 0")
        proc = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh"), "--headless"],
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plugin_dest = self.home / ".gemini" / "config" / "plugins" / "swift-pr-reviewer"
        self.assertTrue((plugin_dest / "plugin.json").is_file())
        self.assertFalse((plugin_dest / "install.sh").exists())

        # sidecar.json has resolved workspace_uri and plugin path
        sidecar = json.loads((plugin_dest / "sidecars" / "pr-watcher" / "sidecar.json").read_text())
        grants = sidecar["agent_permissions"]["access_grants"]
        self.assertTrue(any(f"{plugin_dest}/scripts/pr-worktree.sh" in g for g in grants))

        # launchd must NOT be loaded while WATCHED_REPOS is empty
        self.assertNotIn("launchctl load", self.fake_log.read_text(encoding="utf-8"))

        # App WATCHED_REPOS must still win over empty config.env
        check = subprocess.run(
            [
                "python3",
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); import watch_prs; "
                "print(','.join(watch_prs.load_config().watched_repos))",
                str(plugin_dest / "sidecars" / "pr-watcher"),
            ],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(check.stdout.strip(), "real/ios-app")

        # uninstall --purge-cache removes config.env too
        config_env = self.home / ".config" / "swift-pr-reviewer" / "config.env"
        self.assertTrue(config_env.is_file())
        subprocess.run(
            ["bash", str(plugin_dest / "scripts" / "uninstall.sh"), "--purge-cache"],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertFalse(config_env.exists())
        self.assertFalse(plugin_dest.exists())

    def test_validation_failure_aborts_and_preserves_existing_plugin(self) -> None:
        plugin_dest = self.home / ".gemini" / "config" / "plugins" / "swift-pr-reviewer"
        plugin_dest.mkdir(parents=True)
        marker = plugin_dest / "keep-me.txt"
        marker.write_text("existing", encoding="utf-8")

        _make_fake_bin(self.bin_dir, "agy", 'echo "invalid plugin" >&2; exit 1')
        proc = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh")],
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(marker.is_file())
        self.assertEqual(marker.read_text(encoding="utf-8"), "existing")

    def test_running_install_from_plugin_dest_is_refused(self) -> None:
        plugin_dest = self.home / ".gemini" / "config" / "plugins" / "swift-pr-reviewer"
        plugin_dest.mkdir(parents=True)
        copied_install = plugin_dest / "install.sh"
        copied_install.write_text((REPO_ROOT / "install.sh").read_text(encoding="utf-8"), encoding="utf-8")
        copied_install.chmod(copied_install.stat().st_mode | stat.S_IXUSR)

        proc = subprocess.run(
            ["bash", str(copied_install)],
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("cannot run install.sh from inside", proc.stderr)
        self.assertTrue(copied_install.is_file())

    def test_pr_worktree_prepare_stdout_is_only_path(self) -> None:
        upstream = Path(self.tmp.name) / "upstream"
        upstream.mkdir()
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(["git", "init", "-b", "main", str(upstream)], env=git_env, check=True, capture_output=True)
        (upstream / "README.md").write_text("hello\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(upstream), "add", "README.md"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(upstream), "commit", "-m", "init"], env=git_env, check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(upstream), "update-ref", "refs/pull/42/head", "HEAD"],
            env=git_env,
            check=True,
        )

        cache_root = Path(self.tmp.name) / "cache"
        bare_dir = cache_root / "bare" / "acme__app.git"
        bare_dir.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "--bare", str(upstream), str(bare_dir)], check=True, capture_output=True)

        proc = subprocess.run(
            [
                "bash",
                str(REPO_ROOT / "scripts" / "pr-worktree.sh"),
                "prepare",
                "github.com",
                "acme/app",
                "42",
                "main",
                str(cache_root),
            ],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, f"Expected single path on stdout, got: {proc.stdout!r}")
        worktree_path = Path(lines[0])
        self.assertTrue(worktree_path.is_dir())
        self.assertTrue((worktree_path / "README.md").is_file())

        subprocess.run(
            [
                "bash",
                str(REPO_ROOT / "scripts" / "pr-worktree.sh"),
                "cleanup",
                "acme/app",
                "42",
                str(cache_root),
            ],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertFalse(worktree_path.exists())


if __name__ == "__main__":
    unittest.main()
