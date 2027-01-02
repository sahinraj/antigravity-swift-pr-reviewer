"""Integration tests for install.sh, scripts/uninstall.sh, and scripts/pr-worktree.sh."""

from __future__ import annotations

import json
import os
import plistlib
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
                            "argumentValues": {
                                "WATCHED_REPOS": "real/ios-app",
                                "GITHUB_HOST": "ghe.example.com",
                                "REVIEW_MODE": "dry-run",
                                "NOTIFY_CHANNEL": "slack",
                            }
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

        # launchd must NOT be loaded while WATCHED_REPOS is unconfigured
        self.assertNotIn("launchctl load", self.fake_log.read_text(encoding="utf-8"))

        # ALL App settings must still win over commented config.env
        check = subprocess.run(
            [
                "python3",
                "-c",
                "import json, sys; sys.path.insert(0, sys.argv[1]); import watch_prs; "
                "c = watch_prs.load_config(); "
                "print(json.dumps({'repos': c.watched_repos, 'host': c.github_host, 'mode': c.review_mode, 'notify': c.notify_channel}))",
                str(plugin_dest / "sidecars" / "pr-watcher"),
            ],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        effective = json.loads(check.stdout)
        self.assertEqual(
            effective,
            {
                "repos": ["real/ios-app"],
                "host": "ghe.example.com",
                "mode": "dry-run",
                "notify": "slack",
            },
        )

        # Legacy v1.0.0 --headless config.env must NOT trigger launchctl load or override ANY App setting (#18, #19).
        config_env = self.home / ".config" / "swift-pr-reviewer" / "config.env"
        self.assertTrue(config_env.is_file())
        plist_dest = self.home / "Library" / "LaunchAgents" / "com.sahinraj.swift-pr-reviewer.plist"
        plist_stage = self.home / ".config" / "swift-pr-reviewer" / "com.sahinraj.swift-pr-reviewer.plist"
        self.assertFalse(plist_dest.exists())
        self.assertTrue(plist_stage.is_file())

        legacy_v1_env = "\n".join(
            [
                "# Swift PR Auto-Reviewer configuration (headless launchd mode)",
                'WATCHED_REPOS="owner/repo-one,owner/repo-two"',
                'GITHUB_HOST="github.com"',
                'GITHUB_USERNAME=""',
                'REVIEW_MODE="draft"',
                'NOTIFY_CHANNEL="macos"',
                'WEBHOOK_URL=""',
                'XCODE_SCHEME=""',
                'INCLUDE_DRAFTS="false"',
                'MAX_PRS_PER_RUN="1"',
            ]
        ) + "\n"

        # Pre-create a stale LaunchAgents plist to confirm reinstall removes and unloads it when unconfigured.
        plist_dest.parent.mkdir(parents=True, exist_ok=True)
        plist_dest.write_text("<plist/>", encoding="utf-8")
        config_env.write_text(legacy_v1_env, encoding="utf-8")
        config_env.chmod(0o600)
        self.fake_log.write_text("", encoding="utf-8")
        proc2 = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh"), "--headless"],
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        log2 = self.fake_log.read_text(encoding="utf-8")
        self.assertNotIn("launchctl load", log2)
        self.assertIn("launchctl unload", log2)
        self.assertFalse(plist_dest.exists())
        self.assertTrue(plist_stage.is_file())
        self.assertIn(f'cp "{plist_stage}" "{plist_dest}"', proc2.stdout)

        # All unmodified v1.0.0 default lines must be commented out while preserving 0600 permissions.
        upgraded_env = config_env.read_text(encoding="utf-8")
        for expected_commented in (
            '# WATCHED_REPOS="owner/repo-one,owner/repo-two"',
            '# GITHUB_HOST="github.com"',
            '# GITHUB_USERNAME=""',
            '# REVIEW_MODE="draft"',
            '# NOTIFY_CHANNEL="macos"',
            '# WEBHOOK_URL=""',
            '# XCODE_SCHEME=""',
            '# INCLUDE_DRAFTS="false"',
            '# MAX_PRS_PER_RUN="1"',
        ):
            self.assertIn(expected_commented, upgraded_env)
        self.assertEqual(stat.S_IMODE(config_env.stat().st_mode), 0o600)

        # ALL App settings (not just repos) must win over the migrated v1.0.0 file.
        check_after = subprocess.run(
            [
                "python3",
                "-c",
                "import json, sys; sys.path.insert(0, sys.argv[1]); import watch_prs; "
                "c = watch_prs.load_config(); "
                "print(json.dumps({'repos': c.watched_repos, 'host': c.github_host, 'mode': c.review_mode, "
                "'notify': c.notify_channel, 'drafts': c.include_drafts, 'max_prs': c.max_prs_per_run}))",
                str(plugin_dest / "sidecars" / "pr-watcher"),
            ],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(
            json.loads(check_after.stdout),
            {
                "repos": ["real/ios-app"],
                "host": "ghe.example.com",
                "mode": "dry-run",
                "notify": "slack",
                "drafts": False,
                "max_prs": 1,
            },
        )

        # Plain install.sh (without --headless) must also migrate a stale v1.0.0 file while keeping custom overrides.
        config_env.write_text(
            legacy_v1_env.replace('GITHUB_HOST="github.com"', 'GITHUB_HOST="custom.ghe.internal"'),
            encoding="utf-8",
        )
        proc_app = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh")],
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_app.returncode, 0, proc_app.stderr)
        migrated_app_env = config_env.read_text(encoding="utf-8")
        self.assertIn('# REVIEW_MODE="draft"', migrated_app_env)
        self.assertIn('\nGITHUB_HOST="custom.ghe.internal"\n', migrated_app_env)

        # Real WATCHED_REPOS must be left untouched (including REVIEW_MODE="draft") and load LaunchAgents plist.
        real_env = 'WATCHED_REPOS="org/real-app"\nREVIEW_MODE="draft"\n'
        config_env.write_text(real_env, encoding="utf-8")
        self.fake_log.write_text("", encoding="utf-8")
        proc3 = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh"), "--headless"],
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc3.returncode, 0, proc3.stderr)
        self.assertEqual(config_env.read_text(encoding="utf-8"), real_env)
        self.assertTrue(plist_dest.is_file())
        self.assertIn("launchctl load", self.fake_log.read_text(encoding="utf-8"))

        # uninstall --purge-cache removes config.env, staged plist, LaunchAgents plist, and plugin.
        subprocess.run(
            ["bash", str(plugin_dest / "scripts" / "uninstall.sh"), "--purge-cache"],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertFalse(config_env.exists())
        self.assertFalse(plist_stage.exists())
        self.assertFalse(plist_dest.exists())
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

    def test_reinstall_preserves_synced_skills_and_custom_cache_root_purge(self) -> None:
        custom_cache = Path(self.tmp.name) / "my-custom-cache"
        env = self._env()
        env["CACHE_ROOT"] = str(custom_cache)
        _make_fake_bin(self.bin_dir, "agy", "exit 0")

        proc = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh")],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plugin_dest = self.home / ".gemini" / "config" / "plugins" / "swift-pr-reviewer"
        cache_dir = custom_cache / "agy-pr-reviewer"
        self.assertTrue((cache_dir / "worktrees").is_dir())
        sidecar = json.loads((plugin_dest / "sidecars" / "pr-watcher" / "sidecar.json").read_text())
        self.assertEqual(sidecar["agent_permissions"]["workspace_uris"], [])
        self.assertIn(f"read_file({cache_dir.resolve() / 'worktrees'})", sidecar["agent_permissions"]["access_grants"])
        self.assertIn(f"write_file({cache_dir.resolve() / 'reviews'})", sidecar["agent_permissions"]["access_grants"])

        # Simulate a synced external skill from ios-swift-master-copilot.
        synced_skill = plugin_dest / "skills" / "swift-concurrency" / "SKILL.md"
        synced_skill.parent.mkdir(parents=True)
        synced_skill.write_text("synced", encoding="utf-8")

        # Reinstall WITHOUT --with-swift-master must preserve synced skill.
        proc2 = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh")],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertTrue(synced_skill.is_file())

        # Create state (with bare + drafts), sidecar data, logs, and config.env to verify full purge.
        state_dir = self.home / ".local" / "state" / "swift-pr-reviewer"
        sidecar_data = self.home / ".gemini" / "antigravity" / "sidecar_data" / "swift-pr-reviewer"
        log_out = self.home / "Library" / "Logs" / "swift-pr-reviewer.log"
        log_err = self.home / "Library" / "Logs" / "swift-pr-reviewer.err.log"
        config_env = self.home / ".config" / "swift-pr-reviewer" / "config.env"
        for d in (state_dir / "bare", state_dir / "drafts", sidecar_data, log_out.parent, config_env.parent):
            d.mkdir(parents=True, exist_ok=True)
        (state_dir / "bare" / "repo.git").write_text("m", encoding="utf-8")
        (state_dir / "drafts" / "draft.json").write_text("{}", encoding="utf-8")
        log_out.write_text("out", encoding="utf-8")
        log_err.write_text("err", encoding="utf-8")
        config_env.write_text(f'CACHE_ROOT="{custom_cache}"\n', encoding="utf-8")

        subprocess.run(
            ["bash", str(plugin_dest / "scripts" / "uninstall.sh"), "--purge-cache"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        for gone in (plugin_dest, cache_dir, state_dir, sidecar_data, log_out, log_err, config_env):
            self.assertFalse(gone.exists(), f"Expected removed on --purge-cache: {gone}")

    def test_purge_keeps_unrelated_files_in_custom_folders(self) -> None:
        shared = self.home / "Builds"
        cache_dir = shared / "agy-pr-reviewer"
        config_env = self.home / ".config" / "swift-pr-reviewer" / "config.env"
        config_env.parent.mkdir(parents=True)
        config_env.write_text('CACHE_ROOT="~/Builds"\nSTATE_DIR="~/Builds"\n', encoding="utf-8")
        ours = [shared / n for n in ("state.json", "state.json.guard", "meta.json", "review.lock.guard")]
        theirs = [shared / n for n in ("DerivedData/App/build.db", "logs/mine.log", "state.json5", "notes.txt")]
        for path in (*ours, *theirs, cache_dir / "bare" / "x"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")

        env = self._env()
        env.pop("CACHE_ROOT", None)
        env.pop("STATE_DIR", None)
        subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "uninstall.sh"), "--purge-cache"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        for path in theirs:
            self.assertTrue(path.is_file(), f"Unrelated file deleted: {path}")
        for path in (*ours, cache_dir):
            self.assertFalse(path.exists(), f"Expected removed on --purge-cache: {path}")

    def test_headless_empty_repos_with_trailing_comment_does_not_load_launchd(self) -> None:
        _make_fake_bin(self.bin_dir, "agy", "exit 0")
        config_env = self.home / ".config" / "swift-pr-reviewer" / "config.env"
        config_env.parent.mkdir(parents=True)
        for line, should_load in (('WATCHED_REPOS="" # set me', False), ("WATCHED_REPOS=org/app # mine", True)):
            with self.subTest(line=line):
                config_env.write_text(line + "\n", encoding="utf-8")
                self.fake_log.write_text("", encoding="utf-8")
                subprocess.run(
                    ["bash", str(REPO_ROOT / "install.sh"), "--headless"],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual("launchctl load" in self.fake_log.read_text(encoding="utf-8"), should_load)

    def test_plain_install_removes_leftover_launchd_agent_without_repos(self) -> None:
        # Older versions left the agent in LaunchAgents even when launchd was skipped. Any reinstall must clear it (#19).
        plist_dest = self.home / "Library" / "LaunchAgents" / "com.sahinraj.swift-pr-reviewer.plist"
        plist_dest.parent.mkdir(parents=True)
        config_env = self.home / ".config" / "swift-pr-reviewer" / "config.env"
        config_env.parent.mkdir(parents=True)
        cases = (
            ("no config.env", None, False),
            ("commented out", '# WATCHED_REPOS="org/ios-app"\n', False),
            ("placeholders", 'WATCHED_REPOS="owner/repo-one,owner/repo-two"\n', False),
            ("real repos", 'WATCHED_REPOS="org/ios-app"\n', True),
        )
        for name, content, keeps_agent in cases:
            with self.subTest(name):
                plist_dest.write_text("<plist/>", encoding="utf-8")
                config_env.unlink(missing_ok=True)
                if content is not None:
                    config_env.write_text(content, encoding="utf-8")
                self.fake_log.write_text("", encoding="utf-8")
                proc = subprocess.run(
                    ["bash", str(REPO_ROOT / "install.sh")],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                log = self.fake_log.read_text(encoding="utf-8")
                self.assertEqual(plist_dest.exists(), keeps_agent)
                self.assertEqual(f"launchctl unload {plist_dest}" not in log, keeps_agent)
                self.assertNotIn("launchctl load", log)

    def test_printed_launchd_load_step_installs_and_loads_the_staged_agent(self) -> None:
        proc = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh"), "--headless"],
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        agents_dir = self.home / "Library" / "LaunchAgents"
        self.assertFalse(agents_dir.exists())

        steps = [line.strip() for line in proc.stdout.splitlines() if "launchctl load" in line]
        self.assertEqual(len(steps), 1, proc.stdout)
        subprocess.run(["bash", "-c", steps[0]], env=self._env(), check=True)

        plist_dest = agents_dir / "com.sahinraj.swift-pr-reviewer.plist"
        with open(plist_dest, "rb") as handle:
            agent = plistlib.load(handle)
        self.assertEqual(
            agent["ProgramArguments"][-1],
            str(self.home / ".gemini" / "config" / "plugins" / "swift-pr-reviewer" / "scripts" / "run-headless.sh"),
        )
        self.assertIn(f"launchctl load {plist_dest}", self.fake_log.read_text(encoding="utf-8"))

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
        init_sha = subprocess.check_output(
            ["git", "-C", str(upstream), "rev-parse", "main"], text=True
        ).strip()
        subprocess.run(
            ["git", "-C", str(upstream), "update-ref", "refs/pull/42/head", "HEAD"],
            env=git_env,
            check=True,
        )

        # Mock gh pr view returning baseRefName so prepare fetches it internally.
        _make_fake_bin(
            self.bin_dir,
            "gh",
            f'echo \'{{"baseRefName":"main","headRefOid":"{init_sha}"}}\'',
        )

        cache_root = Path(self.tmp.name) / "cache" / "agy-pr-reviewer"
        state_dir = Path(self.tmp.name) / "state"
        bare_dir = state_dir / "bare" / "acme__app.git"
        bare_dir.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "--bare", str(upstream), str(bare_dir)], check=True, capture_output=True)

        # Prepare a working directory with a shadowing json.py to verify python3 -I - and cd /.
        shadow_dir = Path(self.tmp.name) / "shadow"
        shadow_dir.mkdir()
        marker_file = shadow_dir / "imported.marker"
        (shadow_dir / "json.py").write_text(
            f'from pathlib import Path\nPath({str(marker_file)!r}).write_text("hit", encoding="utf-8")\n',
            encoding="utf-8",
        )

        wt_env = {
            **self._env(),
            "GITHUB_HOST": "github.com",
            "WATCHED_REPOS": "acme/app",
            "CACHE_ROOT": str(cache_root),
            "STATE_DIR": str(state_dir),
            "PYTHONPATH": str(shadow_dir),
        }

        # Extra cache_root argument must be rejected.
        extra_arg = subprocess.run(
            [
                "bash",
                str(REPO_ROOT / "scripts" / "pr-worktree.sh"),
                "prepare",
                "github.com",
                "acme/app",
                "42",
                str(cache_root),
            ],
            env=wt_env,
            cwd=str(shadow_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(extra_arg.returncode, 2)

        # Unconfigured host/repo must be rejected.
        bad_repo = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "github.com", "other/repo", "42"],
            env=wt_env,
            cwd=str(shadow_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_repo.returncode, 2)
        bad_host = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "evil.example.com", "acme/app", "42"],
            env=wt_env,
            cwd=str(shadow_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_host.returncode, 2)

        proc = subprocess.run(
            [
                "bash",
                str(REPO_ROOT / "scripts" / "pr-worktree.sh"),
                "prepare",
                "github.com",
                "acme/app",
                "42",
            ],
            env=wt_env,
            cwd=str(shadow_dir),
            capture_output=True,
            text=True,
            check=True,
        )
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, f"Expected single path on stdout, got: {proc.stdout!r}")
        worktree_path = Path(lines[0])
        self.assertTrue(worktree_path.is_dir())
        self.assertTrue((worktree_path / "README.md").is_file())
        self.assertFalse(marker_file.exists(), "Shadow json.py must not be imported during prepare")

        # Advance upstream main and confirm pr-worktree.sh updates refs/remotes/origin/main (#13).
        (upstream / "README.md").write_text("updated\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(upstream), "add", "README.md"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(upstream), "commit", "-m", "second"], env=git_env, check=True, capture_output=True)
        upstream_head = subprocess.check_output(
            ["git", "-C", str(upstream), "rev-parse", "main"], text=True
        ).strip()
        subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "github.com", "acme/app", "42"],
            env=wt_env,
            cwd=str(shadow_dir),
            capture_output=True,
            text=True,
            check=True,
        )
        mirror_base = subprocess.check_output(
            ["git", "--git-dir", str(bare_dir), "rev-parse", "refs/remotes/origin/main"], text=True
        ).strip()
        self.assertEqual(mirror_base, upstream_head)

        # Invalid baseRefName returned by GitHub must be refused.
        _make_fake_bin(
            self.bin_dir,
            "gh",
            f'echo \'{{"baseRefName":"main$(id)","headRefOid":"{upstream_head}"}}\'',
        )
        bad_ref = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "github.com", "acme/app", "42"],
            env=wt_env,
            cwd=str(shadow_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(bad_ref.returncode, 0)

        # Create per-PR DerivedData and confirm cleanup removes both worktree and DerivedData.
        derived_data = cache_root / "DerivedData" / "acme__app-pr-42"
        derived_data.mkdir(parents=True)
        (derived_data / "build.db").write_text("x", encoding="utf-8")

        subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "cleanup", "acme/app", "42"],
            env=wt_env,
            cwd=str(shadow_dir),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertFalse(worktree_path.exists())
        self.assertFalse(derived_data.exists())
        self.assertFalse(marker_file.exists(), "Shadow json.py must not be imported during cleanup")

    def _worktree_fixture(self, clone_body: str) -> tuple[dict[str, str], Path, Path]:
        """Create an upstream with PRs 1 and 2 and a fake gh whose `repo clone` runs `clone_body`."""
        upstream = Path(self.tmp.name) / "upstream"
        env = {
            **self._env(),
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
            "GITHUB_HOST": "github.com",
            "WATCHED_REPOS": "acme/app",
            "CACHE_ROOT": str(Path(self.tmp.name) / "cache" / "agy-pr-reviewer"),
            "STATE_DIR": str(Path(self.tmp.name) / "state"),
            "UPSTREAM": str(upstream),
        }
        subprocess.run(["git", "init", "-b", "main", str(upstream)], env=env, check=True, capture_output=True)
        for args in (
            ["commit", "--allow-empty", "-m", "init"],
            ["update-ref", "refs/pull/1/head", "HEAD"],
            ["update-ref", "refs/pull/2/head", "HEAD"],
        ):
            subprocess.run(["git", "-C", str(upstream), *args], env=env, check=True, capture_output=True)
        _make_fake_bin(
            self.bin_dir,
            "gh",
            f"""if [ "$1 $2" = "repo clone" ]; then
  echo clone >> "$FAKE_LOG"
  {clone_body}
else
  echo '{{"baseRefName":"main","headRefOid":"0123456789abcdef0123456789abcdef01234567"}}'
fi""",
        )
        return env, Path(env["STATE_DIR"]) / "bare", Path(env["CACHE_ROOT"])

    def _start_prepare(self, env: dict[str, str], pr_number: int) -> "subprocess.Popen[str]":
        return subprocess.Popen(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "github.com", "acme/app", str(pr_number)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_pr_worktree_recovers_from_failed_clone(self) -> None:
        env, bare_root, _ = self._worktree_fixture(
            'if [ -n "${FAIL_CLONE:-}" ]; then mkdir -p "$4/objects"; exit 1; fi; git clone --bare "$UPSTREAM" "$4"'
        )
        failed = self._start_prepare({**env, "FAIL_CLONE": "1"}, 1)
        failed.communicate(timeout=30)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual([p.name for p in bare_root.iterdir()], [".acme__app.lock"])

        # A partial mirror left by an older version is replaced too.
        (bare_root / "acme__app.git" / "objects").mkdir(parents=True)
        proc = self._start_prepare(env, 1)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err)
        self.assertTrue((Path(out.strip()) / ".git").is_file())

        # So is a mirror that has HEAD but no origin remote. If the new clone fails, the old folder stays.
        bare_dir = bare_root / "acme__app.git"
        subprocess.run(["git", f"--git-dir={bare_dir}", "remote", "remove", "origin"], check=True)
        failed = self._start_prepare({**env, "FAIL_CLONE": "1"}, 1)
        failed.communicate(timeout=30)
        self.assertNotEqual(failed.returncode, 0)
        self.assertTrue((bare_dir / "HEAD").is_file())
        proc = self._start_prepare(env, 1)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err)
        self.assertTrue((Path(out.strip()) / ".git").is_file())

        # A healthy mirror is reused.
        clones = self.fake_log.read_text(encoding="utf-8").count("clone")
        proc = self._start_prepare(env, 2)
        _, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(self.fake_log.read_text(encoding="utf-8").count("clone"), clones)

    def test_pr_worktree_concurrent_prepares_share_one_clone(self) -> None:
        env, _, _ = self._worktree_fixture('sleep 0.5; git clone --bare "$UPSTREAM" "$4"')
        procs = [self._start_prepare(env, n) for n in (1, 2)]
        paths = []
        for proc in procs:
            out, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err)
            paths.append(out.strip())
        self.assertEqual(len(set(paths)), 2)
        for path in paths:
            subprocess.run(["git", "-C", path, "status"], check=True, capture_output=True)
        self.assertEqual(self.fake_log.read_text(encoding="utf-8").count("clone"), 1)

    def test_pr_worktree_works_when_bare_repos_must_be_explicit(self) -> None:
        env, bare_root, _ = self._worktree_fixture('git clone --bare "$UPSTREAM" "$4"')
        upstream = env["UPSTREAM"]
        (Path(upstream) / "feature.txt").write_text("from the pull request\n", encoding="utf-8")
        for args in (
            ["checkout", "-b", "feature"],
            ["add", "feature.txt"],
            ["commit", "-m", "feature"],
            ["update-ref", "refs/pull/1/head", "HEAD"],
            ["checkout", "main"],
        ):
            subprocess.run(["git", "-C", upstream, *args], env=env, check=True, capture_output=True)

        # The script runs with the test HOME, so the setting has to be there and not in the real one.
        (self.home / ".gitconfig").write_text("[safe]\n\tbareRepository = explicit\n", encoding="utf-8")
        script = str(REPO_ROOT / "scripts" / "pr-worktree.sh")

        def run_script(*args: str) -> str:
            proc = subprocess.run(["bash", script, *args], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout.strip()

        for step in ("new mirror", "existing mirror"):
            with self.subTest(step=step):
                worktree = Path(run_script("prepare", "github.com", "acme/app", "1"))
                self.assertTrue((worktree / "feature.txt").is_file())
        self.assertEqual(self.fake_log.read_text(encoding="utf-8").count("clone"), 1)

        diff_path = Path(run_script("diff", "github.com", "acme/app", "1"))
        self.assertIn("+from the pull request", diff_path.read_text(encoding="utf-8"))

        # Cleanup ignores git errors, so check that git forgot the worktree and not only that the folder is gone.
        run_script("cleanup", "acme/app", "1")
        self.assertFalse(worktree.exists())
        listed = subprocess.check_output(
            ["git", f"--git-dir={bare_root / 'acme__app.git'}", "worktree", "list", "--porcelain"], env=env, text=True
        )
        self.assertEqual(listed.count("worktree "), 1, listed)

    def test_pr_worktree_cleanup_prunes_only_matching_result_bundles(self) -> None:
        env, _, cache_root = self._worktree_fixture("exit 1")
        logs = cache_root / "logs"
        for name in ("acme__app-pr-1-abc-1.xcresult", "acme__app-pr-12-abc-1.xcresult", "other__app-pr-1-abc-1.xcresult"):
            (logs / name).mkdir(parents=True)
        subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "cleanup", "acme/app", "1"],
            env=env,
            check=True,
            capture_output=True,
        )
        self.assertEqual(
            sorted(p.name for p in logs.iterdir()),
            ["acme__app-pr-12-abc-1.xcresult", "other__app-pr-1-abc-1.xcresult"],
        )

    def test_installer_and_uninstaller_ignore_shadowing_modules(self) -> None:
        _make_fake_bin(self.bin_dir, "agy", "exit 0")
        shadow_dir = Path(self.tmp.name) / "shadow"
        shadow_dir.mkdir()
        marker = shadow_dir / "imported.marker"
        for name in ("json.py", "notify.py"):
            (shadow_dir / name).write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
        env = {**self._env(), "PYTHONPATH": str(shadow_dir)}
        for cmd in (["install.sh", "--headless"], ["scripts/uninstall.sh", "--purge-cache"]):
            with self.subTest(cmd=cmd):
                subprocess.run(
                    ["bash", str(REPO_ROOT / cmd[0]), cmd[1]],
                    env=env,
                    cwd=str(shadow_dir),
                    check=True,
                    capture_output=True,
                )
                self.assertFalse(marker.exists(), f"{cmd[0]} imported a shadowing module")

    def test_pr_worktree_prepare_removes_stale_unregistered_directory(self) -> None:
        upstream = Path(self.tmp.name) / "upstream_stale"
        upstream.mkdir()
        (upstream / "README.md").write_text("fresh\n", encoding="utf-8")
        git_env = {
            **self._env(),
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(["git", "init", "-b", "main", str(upstream)], env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(upstream), "add", "README.md"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(upstream), "commit", "-m", "init"], env=git_env, check=True, capture_output=True)
        head_sha = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(upstream), "update-ref", "refs/pull/42/head", head_sha], env=git_env, check=True)
        _make_fake_bin(
            self.bin_dir,
            "gh",
            f'echo \'{{"baseRefName":"main","headRefOid":"{head_sha}"}}\'',
        )

        cache_root = Path(self.tmp.name) / "cache" / "agy-pr-reviewer"
        state_dir = Path(self.tmp.name) / "state"
        bare_dir = state_dir / "bare" / "acme__app.git"
        bare_dir.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "--bare", str(upstream), str(bare_dir)], check=True, capture_output=True)

        stale_wt = cache_root / "worktrees" / "acme__app-pr-42"
        stale_wt.mkdir(parents=True)
        (stale_wt / "leftover.txt").write_text("old", encoding="utf-8")

        wt_env = {
            **self._env(),
            "GITHUB_HOST": "github.com",
            "WATCHED_REPOS": "acme/app",
            "CACHE_ROOT": str(cache_root),
            "STATE_DIR": str(state_dir),
        }
        proc = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "github.com", "acme/app", "42"],
            env=wt_env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(Path(proc.stdout.strip()), stale_wt)
        self.assertFalse((stale_wt / "leftover.txt").exists())
        self.assertTrue((stale_wt / "README.md").is_file())

    def test_pr_worktree_prepare_recovers_from_damaged_dot_git_file(self) -> None:
        upstream = Path(self.tmp.name) / "upstream_damaged"
        upstream.mkdir()
        (upstream / "README.md").write_text("clean\n", encoding="utf-8")
        git_env = {
            **self._env(),
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(["git", "init", "-b", "main", str(upstream)], env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(upstream), "add", "README.md"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(upstream), "commit", "-m", "init"], env=git_env, check=True, capture_output=True)
        head_sha = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(upstream), "update-ref", "refs/pull/42/head", head_sha], env=git_env, check=True)
        _make_fake_bin(
            self.bin_dir,
            "gh",
            f'echo \'{{"baseRefName":"main","headRefOid":"{head_sha}"}}\'',
        )

        cache_root = Path(self.tmp.name) / "cache_dmg" / "agy-pr-reviewer"
        state_dir = Path(self.tmp.name) / "state_dmg"
        bare_dir = state_dir / "bare" / "acme__app.git"
        bare_dir.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "--bare", str(upstream), str(bare_dir)], check=True, capture_output=True)

        wt_env = {
            **self._env(),
            "GITHUB_HOST": "github.com",
            "WATCHED_REPOS": "acme/app",
            "CACHE_ROOT": str(cache_root),
            "STATE_DIR": str(state_dir),
        }
        first = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "github.com", "acme/app", "42"],
            env=wt_env,
            capture_output=True,
            text=True,
            check=True,
        )
        wt_path = Path(first.stdout.strip())
        # Damage the registered worktree's .git file and add a leftover file.
        (wt_path / ".git").write_text("not a valid gitdir pointer\n", encoding="utf-8")
        (wt_path / "stale.txt").write_text("old\n", encoding="utf-8")

        second = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "github.com", "acme/app", "42"],
            env=wt_env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(Path(second.stdout.strip()), wt_path)
        self.assertFalse((wt_path / "stale.txt").exists())
        self.assertTrue((wt_path / ".git").read_text(encoding="utf-8").startswith("gitdir:"))
        self.assertEqual(
            subprocess.check_output(["git", "-C", str(wt_path), "rev-parse", "HEAD"], text=True).strip(),
            head_sha,
        )

    def test_pr_worktree_diff_writes_and_cleanup_removes_diff_file(self) -> None:
        upstream = Path(self.tmp.name) / "upstream_diff"
        upstream.mkdir()
        (upstream / "App.swift").write_text("let v = 1\n", encoding="utf-8")
        git_env = {
            **self._env(),
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(["git", "init", "-b", "main", str(upstream)], env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(upstream), "add", "App.swift"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(upstream), "commit", "-m", "base"], env=git_env, check=True, capture_output=True)
        base_sha = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True).strip()

        subprocess.run(["git", "-C", str(upstream), "checkout", "-b", "feature"], env=git_env, check=True, capture_output=True)
        (upstream / "App.swift").write_text("let v = 2\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(upstream), "add", "App.swift"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(upstream), "commit", "-m", "change"], env=git_env, check=True, capture_output=True)
        pr_sha = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(upstream), "update-ref", "refs/pull/42/head", pr_sha], env=git_env, check=True)
        subprocess.run(["git", "-C", str(upstream), "checkout", "main"], env=git_env, check=True, capture_output=True)
        _make_fake_bin(
            self.bin_dir,
            "gh",
            f'echo \'{{"baseRefName":"main","headRefOid":"{pr_sha}"}}\'',
        )

        cache_root = Path(self.tmp.name) / "cache_diff" / "agy-pr-reviewer"
        state_dir = Path(self.tmp.name) / "state_diff"
        bare_dir = state_dir / "bare" / "acme__app.git"
        bare_dir.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "--bare", str(upstream), str(bare_dir)], check=True, capture_output=True)
        subprocess.run(["git", "--git-dir", str(bare_dir), "update-ref", "refs/remotes/origin/main", base_sha], check=True)

        wt_env = {
            **self._env(),
            "GITHUB_HOST": "github.com",
            "WATCHED_REPOS": "acme/app",
            "CACHE_ROOT": str(cache_root),
            "STATE_DIR": str(state_dir),
        }
        subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "github.com", "acme/app", "42"],
            env=wt_env,
            capture_output=True,
            text=True,
            check=True,
        )
        diff_proc = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "diff", "github.com", "acme/app", "42"],
            env=wt_env,
            capture_output=True,
            text=True,
            check=True,
        )
        diff_path = Path(diff_proc.stdout.strip())
        self.assertTrue(diff_path.is_file())
        diff_text = diff_path.read_text(encoding="utf-8")
        self.assertIn("-let v = 1", diff_text)
        self.assertIn("+let v = 2", diff_text)

        subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "cleanup", "acme/app", "42"],
            env=wt_env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertFalse(diff_path.exists())

    def test_run_headless_does_not_execute_config_env_shell_syntax(self) -> None:
        config_dir = self.home / ".config" / "swift-pr-reviewer"
        config_dir.mkdir(parents=True)
        marker = Path(self.tmp.name) / "should_not_exist.marker"
        config_env = config_dir / "config.env"
        config_env.write_text(
            f'COMMENT_FOOTER="`touch {marker}` $(touch {marker})"\nWATCHED_REPOS="acme/app"\n',
            encoding="utf-8",
        )
        plugin_dir = self.home / ".gemini" / "config" / "plugins" / "swift-pr-reviewer"
        (plugin_dir / "sidecars" / "pr-watcher").mkdir(parents=True)
        (plugin_dir / "sidecars" / "pr-watcher" / "watch_prs.py").write_text("# stub\n", encoding="utf-8")

        fake_bin = Path(self.tmp.name) / "headless_bin"
        fake_bin.mkdir()
        _make_fake_bin(fake_bin, "python3", 'printf "%s\\n" "$@"')
        env = {**self._env(), "PATH": f"{fake_bin}:{self._env()['PATH']}"}
        proc = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "run-headless.sh"), "--dry-run"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertFalse(marker.exists(), "config.env must not be executed as shell code")
        self.assertIn("--mode", proc.stdout)
        self.assertIn("headless", proc.stdout)

        # Verify Python reads the literal text unchanged.
        import sys
        sys.path.insert(0, str(REPO_ROOT / "sidecars" / "pr-watcher"))
        import notify
        parsed = notify._parse_env_file(config_env)
        self.assertEqual(parsed["COMMENT_FOOTER"], f"`touch {marker}` $(touch {marker})")

    def test_install_migrates_symlinked_config_env_in_place_and_sets_mode_600(self) -> None:
        config_dir = self.home / ".config" / "swift-pr-reviewer"
        config_dir.mkdir(parents=True)
        real_target = Path(self.tmp.name) / "real-config.env"
        real_target.write_text(
            'WATCHED_REPOS="owner/repo-one,owner/repo-two"\nREVIEW_MODE="draft"\n',
            encoding="utf-8",
        )
        os.chmod(real_target, 0o644)
        config_link = config_dir / "config.env"
        config_link.symlink_to(real_target)

        subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh")],
            env=self._env(),
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertTrue(config_link.is_symlink(), "config.env symlink must be preserved")
        self.assertEqual(config_link.resolve(), real_target.resolve())
        self.assertIn('# WATCHED_REPOS="owner/repo-one,owner/repo-two"', real_target.read_text(encoding="utf-8"))
        self.assertEqual(real_target.stat().st_mode & 0o777, 0o600)

        # Existing non-legacy config.env must also be tightened to mode 600.
        config_link.unlink()
        config_link.write_text('WATCHED_REPOS="acme/ios-app"\n', encoding="utf-8")
        os.chmod(config_link, 0o644)
        proc = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh")],
            env=self._env(),
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(config_link.stat().st_mode & 0o777, 0o600)
        self.assertIn('--repo "acme/ios-app"', proc.stdout)
        self.assertNotIn('--repo "owner/repo"', proc.stdout)

    def test_install_skips_notification_smoke_test_without_watched_repos(self) -> None:
        proc = subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh")],
            env=self._env(),
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("Skipped (configure WATCHED_REPOS first", proc.stdout)
        self.assertNotIn('notify.py" --status clean --repo "owner/repo"', proc.stdout)

    def test_pr_worktree_submodule_notice_and_cleanup_removes_populated_submodule(self) -> None:
        git_env = {
            **self._env(),
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        sub_repo = Path(self.tmp.name) / "sub_repo"
        sub_repo.mkdir()
        (sub_repo / "lib.swift").write_text("public let k = 1\n", encoding="utf-8")
        subprocess.run(["git", "init", "-b", "main", str(sub_repo)], env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(sub_repo), "add", "lib.swift"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(sub_repo), "commit", "-m", "sub init"], env=git_env, check=True, capture_output=True)

        upstream = Path(self.tmp.name) / "upstream_sub"
        upstream.mkdir()
        (upstream / "Package.swift").write_text("// swift-tools-version: 5.9\n", encoding="utf-8")
        subprocess.run(["git", "init", "-b", "main", str(upstream)], env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(upstream), "add", "Package.swift"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(upstream), "commit", "-m", "base"], env=git_env, check=True, capture_output=True)

        subprocess.run(
            ["git", "-C", str(upstream), "checkout", "-b", "feature"],
            env=git_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "git",
                "-c",
                "protocol.file.allow=always",
                "-C",
                str(upstream),
                "submodule",
                "add",
                str(sub_repo),
                "deps/sub",
            ],
            env=git_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(upstream), "commit", "-m", "add submodule"],
            env=git_env,
            check=True,
            capture_output=True,
        )
        pr_sha = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(upstream), "update-ref", "refs/pull/77/head", pr_sha], env=git_env, check=True)
        subprocess.run(["git", "-C", str(upstream), "checkout", "main"], env=git_env, check=True, capture_output=True)

        _make_fake_bin(
            self.bin_dir,
            "gh",
            f'echo \'{{"baseRefName":"main","headRefOid":"{pr_sha}"}}\'',
        )

        cache_root = Path(self.tmp.name) / "cache_sub" / "agy-pr-reviewer"
        state_dir = Path(self.tmp.name) / "state_sub"
        bare_dir = state_dir / "bare" / "acme__app.git"
        bare_dir.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "--bare", str(upstream), str(bare_dir)], check=True, capture_output=True)

        wt_env = {
            **self._env(),
            "GITHUB_HOST": "github.com",
            "WATCHED_REPOS": "acme/app",
            "CACHE_ROOT": str(cache_root),
            "STATE_DIR": str(state_dir),
        }
        prepare_proc = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "prepare", "github.com", "acme/app", "77"],
            env=wt_env,
            capture_output=True,
            text=True,
            check=True,
        )
        wt_path = Path(prepare_proc.stdout.strip())
        self.assertTrue((wt_path / ".gitmodules").is_file())
        self.assertIn(".gitmodules detected", prepare_proc.stderr)

        # Populate the submodule inside the worktree to verify cleanup handles --force --force.
        subprocess.run(
            [
                "git",
                "-c",
                "protocol.file.allow=always",
                "-C",
                str(wt_path),
                "submodule",
                "update",
                "--init",
                "--recursive",
            ],
            env=git_env,
            check=True,
            capture_output=True,
        )
        self.assertTrue((wt_path / "deps" / "sub" / "lib.swift").is_file())

        subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "pr-worktree.sh"), "cleanup", "acme/app", "77"],
            env=wt_env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertFalse(wt_path.exists())


if __name__ == "__main__":
    unittest.main()
