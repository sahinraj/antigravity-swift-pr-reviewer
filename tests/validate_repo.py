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
    assert_true(isinstance(sidecar.get("arguments"), list) and len(sidecar["arguments"]) >= 1, "sidecar arguments missing")
    grants = sidecar.get("agent_permissions", {}).get("access_grants", [])
    assert_true(isinstance(grants, list) and grants, "sidecar access_grants missing")
    for forbidden in ("gh pr merge", "gh pr review --approve", "git push"):
        assert_true(all(forbidden not in g for g in grants), f"forbidden grant found: {forbidden}")

    skill_md = ROOT / "skills" / "swift-pr-review" / "SKILL.md"
    assert_true(skill_md.is_file(), "skills/swift-pr-review/SKILL.md missing")
    skill_text = skill_md.read_text(encoding="utf-8")
    assert_true(skill_text.startswith("---\n"), "SKILL.md missing YAML frontmatter")
    assert_true("name: swift-pr-review" in skill_text, "SKILL.md name mismatch")

    agent_md = ROOT / "agents" / "swift-pr-reviewer.md"
    assert_true(agent_md.is_file(), "agents/swift-pr-reviewer.md missing")
    agent_text = agent_md.read_text(encoding="utf-8")
    assert_true(agent_text.startswith("---\n"), "agent markdown missing YAML frontmatter")
    assert_true("name: swift-pr-reviewer" in agent_text, "agent name mismatch")

    for rel in (
        "rules/AGENTS.md",
        "docs/index.html",
        "docs/styles.css",
        "docs/install.sh",
        "docs/assets/social-preview.svg",
        "launchd/com.sahinraj.swift-pr-reviewer.plist.template",
        "install.sh",
        "scripts/run-headless.sh",
        "scripts/sync-swift-master-skills.sh",
        "scripts/uninstall.sh",
        "sidecars/pr-watcher/watch_prs.py",
        "sidecars/pr-watcher/notify.py",
    ):
        assert_true((ROOT / rel).is_file(), f"required file missing: {rel}")

    print("[ok] All plugin manifests, frontmatter, guardrails, and required files validated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
