#!/usr/bin/env python3
"""Validate Antigravity plugin structure, JSON manifests, frontmatter, and guardrails."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def assert_true(cond: bool, msg: str) -> None:
    if not cond:
        print(f"[FAIL] {msg}", file=sys.stderr)
        raise SystemExit(1)


def main() -> int:
    plugin_json_path = ROOT / "plugin.json"
    assert_true(plugin_json_path.is_file(), "plugin.json missing")
    plugin = json.loads(plugin_json_path.read_text(encoding="utf-8"))
    for key in ("name", "displayName", "version", "description", "license"):
        assert_true(bool(plugin.get(key)), f"plugin.json missing {key}")

    sidecar_path = ROOT / "sidecars" / "pr-watcher" / "sidecar.json"
    assert_true(sidecar_path.is_file(), "sidecar.json missing")
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    assert_true(sidecar.get("builtin") == "schedule", "sidecar must use builtin: schedule")
    assert_true(isinstance(sidecar.get("args"), list) and len(sidecar["args"]) >= 3, "sidecar args invalid")

    arguments = sidecar.get("arguments")
    assert_true(isinstance(arguments, list) and len(arguments) >= 1, "sidecar arguments missing")
    for entry in arguments:
        assert_true(isinstance(entry, dict), "sidecar argument entry must be an object")
        key = entry.get("key")
        assert_true(bool(key), "sidecar argument missing key")
        assert_true(key not in ("PLUGIN_ROOT", "PLUGIN_DATA"), f"reserved argument key used: {key}")
        assert_true("label" not in entry, f"argument {key} uses unsupported 'label'; use 'description'")
        assert_true(
            "default_value" not in entry,
            f"argument {key} uses top-level 'default_value'; nest inside 'string_arg'",
        )
        assert_true(bool(entry.get("description")), f"argument {key} missing description")
        string_arg = entry.get("string_arg")
        assert_true(isinstance(string_arg, dict), f"argument {key} missing string_arg object")
        assert_true("default_value" in string_arg, f"argument {key} string_arg missing default_value")

    grants = sidecar.get("agent_permissions", {}).get("access_grants", [])
    assert_true(isinstance(grants, list) and grants, "sidecar access_grants missing")
    assert_true(
        any("pr-worktree.sh" in g for g in grants),
        "sidecar access_grants must include pr-worktree.sh",
    )
    for forbidden in ("gh pr merge", "gh pr review --approve", "git push"):
        assert_true(all(forbidden not in g for g in grants), f"forbidden grant found: {forbidden}")

    skill_md = ROOT / "skills" / "swift-pr-review" / "SKILL.md"
    assert_true(skill_md.is_file(), "skills/swift-pr-review/SKILL.md missing")
    skill_text = skill_md.read_text(encoding="utf-8")
    assert_true(skill_text.startswith("---\n"), "SKILL.md missing YAML frontmatter")
    assert_true("name: swift-pr-review" in skill_text, "SKILL.md name mismatch")
    assert_true("git -C " not in skill_text, "SKILL.md should use pr-worktree.sh instead of raw git -C")
    assert_true(
        "$PLUGIN_DIR/scripts/pr-worktree.sh" not in skill_text,
        "SKILL.md must invoke literal WORKTREE_SCRIPT path without $PLUGIN_DIR",
    )
    assert_true("--hostname" in skill_text, "SKILL.md must pass --hostname for GHES gh api calls")
    assert_true("${GITHUB_HOST}/${REPO}" in skill_text, "SKILL.md must pass HOST/OWNER/REPO to gh pr commands")
    assert_true("--data-dir" in skill_text, "SKILL.md must pass --data-dir to --mark-reviewed")

    for required_arg in (
        "WATCHED_REPOS",
        "GITHUB_HOST",
        "GITHUB_USERNAME",
        "REVIEW_MODE",
        "NOTIFY_CHANNEL",
        "WEBHOOK_URL",
        "XCODE_SCHEME",
        "REVIEW_TIMEOUT_MINUTES",
        "INCLUDE_DRAFTS",
        "MAX_PRS_PER_RUN",
        "CACHE_ROOT",
        "COMMENT_FOOTER",
    ):
        assert_true(
            any(e.get("key") == required_arg for e in arguments),
            f"sidecar.json missing argument {required_arg}",
        )

    agent_md = ROOT / "agents" / "swift-pr-reviewer.md"
    assert_true(agent_md.is_file(), "agents/swift-pr-reviewer.md missing")
    agent_text = agent_md.read_text(encoding="utf-8")
    assert_true(agent_text.startswith("---\n"), "agent markdown missing YAML frontmatter")
    assert_true("name: swift-pr-reviewer" in agent_text, "agent name mismatch")
    assert_true("inheritMcp" not in agent_text, "remove undocumented inheritMcp from agent frontmatter")

    docs_install = (ROOT / "docs" / "install.sh").read_text(encoding="utf-8")
    assert_true("exec bash" not in docs_install, "docs/install.sh must not use exec (skips EXIT trap)")

    sync_script = (ROOT / "scripts" / "sync-swift-master-skills.sh").read_text(encoding="utf-8")
    assert_true(">/dev/null 2>&1" not in sync_script, "sync-swift-master-skills.sh must not hide git clone errors")

    docs_html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    assert_true("social-preview.png" in docs_html, "docs/index.html must reference social-preview.png")

    install_sh = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert_true("agy plugin validate --strict" in install_sh, "install.sh must run strict validation")
    assert_true(
        'agy plugin validate --strict "$PLUGIN_DEST" || true' not in install_sh
        and 'agy plugin validate --strict "$STAGE_DIR" || true' not in install_sh,
        "install.sh must not ignore agy plugin validate failures",
    )

    for rel in (
        "rules/AGENTS.md",
        "docs/index.html",
        "docs/styles.css",
        "docs/install.sh",
        "docs/assets/social-preview.svg",
        "docs/assets/social-preview.png",
        "launchd/com.sahinraj.swift-pr-reviewer.plist.template",
        "install.sh",
        "scripts/pr-worktree.sh",
        "scripts/run-headless.sh",
        "scripts/sync-swift-master-skills.sh",
        "scripts/uninstall.sh",
        "sidecars/pr-watcher/watch_prs.py",
        "sidecars/pr-watcher/notify.py",
    ):
        assert_true((ROOT / rel).is_file(), f"required file missing: {rel}")

    print("[ok] All plugin manifests, sidecar schema, frontmatter, guardrails, and required files validated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
