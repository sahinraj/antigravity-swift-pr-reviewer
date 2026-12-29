#!/usr/bin/env python3
"""Validate Antigravity plugin structure, JSON manifests, frontmatter, and guardrails."""

from __future__ import annotations

import json
import os
import re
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
    for key in ("name", "displayName", "version", "description", "license", "logo"):
        assert_true(bool(plugin.get(key)), f"plugin.json missing {key}")
    assert_true(
        plugin.get("$schema") == "https://antigravity.google/schemas/v1/plugin.json",
        "plugin.json must declare official Antigravity $schema URL",
    )
    assert_true(
        bool(re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", str(plugin["name"]))),
        f"plugin.json name must be lowercase kebab-case: {plugin['name']!r}",
    )
    display_name = str(plugin["displayName"])
    for banned_word in ("Plugin", "MCP", "Antigravity", "Gemini", "Claude", "Cursor"):
        assert_true(banned_word not in display_name, f"plugin.json displayName should omit {banned_word!r}")
    assert_true(
        len(str(plugin["description"])) <= 180,
        f"plugin.json description too long for Marketplace cards ({len(str(plugin['description']))} chars)",
    )
    logo_path = ROOT / str(plugin["logo"])
    assert_true(logo_path.is_file(), f"plugin.json logo file missing: {plugin['logo']}")
    suggested_prompts = plugin.get("suggestedPrompts")
    assert_true(
        isinstance(suggested_prompts, list)
        and 1 <= len(suggested_prompts) <= 3
        and all(isinstance(p, str) and p.strip() for p in suggested_prompts),
        "plugin.json suggestedPrompts must contain 1-3 non-empty strings",
    )
    author = plugin.get("author")
    assert_true(
        isinstance(author, dict) and bool(author.get("name")) and str(author.get("url", "")).startswith("https://"),
        "plugin.json author must have name and https:// url",
    )
    for url_key in ("homepage", "repository"):
        assert_true(str(plugin.get(url_key, "")).startswith("https://"), f"plugin.json {url_key} must use https://")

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
        if key != "WATCHED_REPOS":
            assert_true(
                bool(str(string_arg.get("default_value", "")).strip()),
                f"optional argument {key} must have a non-empty default_value so Antigravity setup can proceed",
            )
        if key == "CACHE_ROOT":
            assert_true(
                "bare mirrors" not in entry.get("description", "").lower(),
                "CACHE_ROOT description must not mention bare mirrors (stored under STATE_DIR)",
            )

    perms = sidecar.get("agent_permissions", {})
    assert_true(perms.get("workspace_uris") == [], "sidecar workspace_uris must stay empty")
    grants = perms.get("access_grants", [])
    assert_true(isinstance(grants, list) and grants, "sidecar access_grants missing")
    expected_grants = [
        "command(gh pr view)",
        "command(gh pr diff)",
        "command(gh pr list)",
        "command(${PLUGIN_ROOT}/scripts/pr-worktree.sh prepare)",
        "command(${PLUGIN_ROOT}/scripts/pr-worktree.sh diff)",
        "command(${PLUGIN_ROOT}/scripts/pr-worktree.sh cleanup)",
        "command(python3 ${PLUGIN_ROOT}/scripts/pr-build.py list)",
        "command(python3 ${PLUGIN_ROOT}/scripts/pr-build.py test)",
        "command(python3 ${PLUGIN_ROOT}/scripts/pr-github.py read-reviews)",
        "command(python3 ${PLUGIN_ROOT}/scripts/pr-github.py read-review-comments)",
        "command(python3 ${PLUGIN_ROOT}/scripts/pr-github.py draft-create)",
        "command(python3 ${PLUGIN_ROOT}/scripts/pr-github.py draft-replace)",
        "command(python3 ${PLUGIN_ROOT}/scripts/pr-github.py comment)",
        "command(python3 ${PLUGIN_ROOT}/sidecars/pr-watcher/notify.py)",
        "command(python3 ${PLUGIN_ROOT}/sidecars/pr-watcher/watch_prs.py --mark-reviewed)",
        "command(python3 ${PLUGIN_ROOT}/sidecars/pr-watcher/watch_prs.py --heartbeat)",
        "read_file(${CACHE_ROOT}/worktrees)",
        "write_file(${CACHE_ROOT}/reviews)",
    ]
    assert_true(grants == expected_grants, f"sidecar access_grants drift detected: {grants!r}")

    broad_forbidden = (
        "command(gh api)",
        "command(python3)",
        "command(bash)",
        "command(sh)",
        "command(git)",
        "command(swift test)",
        "command(xcodebuild)",
        "command(xcrun simctl)",
        "gh pr merge",
        "gh pr review",
        "git push",
        "pr-config",
        "mcp(",
    )
    for forbidden in broad_forbidden:
        assert_true(all(forbidden not in g for g in grants), f"broad/forbidden grant found: {forbidden}")

    mcp_config_path = ROOT / "mcp_config.json"
    assert_true(mcp_config_path.is_file(), "mcp_config.json missing")
    mcp_config = json.loads(mcp_config_path.read_text(encoding="utf-8"))
    settings_server = mcp_config.get("mcpServers", {}).get("settings")
    assert_true(isinstance(settings_server, dict), "mcp_config.json missing mcpServers.settings")
    assert_true(
        settings_server.get("command") == "python3"
        and any("${PLUGIN_ROOT}/scripts/pr-config-mcp.py" in str(a) for a in settings_server.get("args", [])),
        "mcp_config.json settings server must launch ${PLUGIN_ROOT}/scripts/pr-config-mcp.py",
    )

    readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
    installer_text = (ROOT / "install.sh").read_text(encoding="utf-8")
    for doc_name, doc_text in (("README.md", readme_text), ("install.sh", installer_text)):
        deny_rules = doc_text.split('"deny": [', 1)[-1].split("]", 1)[0]
        assert_true("mcp(swift-pr-reviewer_settings/*)" in deny_rules, f"{doc_name} deny rules must cover the settings server")
        assert_true("scripts/pr-config.py)" in deny_rules, f"{doc_name} deny rules must cover pr-config.py")

    config_skill_md = ROOT / "skills" / "swift-pr-config" / "SKILL.md"
    assert_true(config_skill_md.is_file(), "skills/swift-pr-config/SKILL.md missing")
    config_skill_text = config_skill_md.read_text(encoding="utf-8")
    assert_true(config_skill_text.startswith("---\n"), "swift-pr-config SKILL.md missing YAML frontmatter")
    assert_true("name: swift-pr-config" in config_skill_text, "swift-pr-config SKILL.md name mismatch")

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
    assert_true("gh api " not in skill_text, "SKILL.md must use scripts/pr-github.py instead of raw gh api")
    assert_true("$PR_TITLE" not in skill_text and "$PR_URL" not in skill_text, "SKILL.md must not pass PR title/URL in commands")
    assert_true("<BASE_REF>" not in skill_text, "SKILL.md must not pass base_ref in commands")
    assert_true("pr-build.py" in skill_text, "SKILL.md must invoke scripts/pr-build.py")
    assert_true("pr-github.py" in skill_text, "SKILL.md must invoke scripts/pr-github.py")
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
        "TRUSTED_AUTHORS",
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
    assert_true(
        re.search(r'^PINNED_REF="[0-9a-f]{40}"$', sync_script, re.MULTILINE) is not None,
        "sync-swift-master-skills.sh must define a 40-character PINNED_REF commit SHA",
    )

    run_headless = (ROOT / "scripts" / "run-headless.sh").read_text(encoding="utf-8")
    run_headless_code = "\n".join(
        line for line in run_headless.splitlines() if line.strip() and not line.lstrip().startswith("#")
    )
    assert_true(
        re.search(r"(^|[;&|]\s*)(source|\.)\s+", run_headless_code, re.MULTILINE) is None,
        "run-headless.sh must not source config.env",
    )

    for wf_name in ("validate.yml", "validate-macos.yml", "pages.yml"):
        wf_text = (ROOT / ".github" / "workflows" / wf_name).read_text(encoding="utf-8")
        uses_refs = re.findall(r"uses:\s*([^\s#]+)", wf_text)
        assert_true(bool(uses_refs), f"{wf_name} has no action references")
        for ref in uses_refs:
            assert_true(
                re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$", ref) is not None,
                f"{wf_name} action must be pinned to a full commit SHA: {ref}",
            )
    pages_wf = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    assert_true("workflow_run:" in pages_wf and 'workflows: ["Validate"]' in pages_wf, "pages.yml must wait for Validate")
    assert_true(
        "github.event.workflow_run.conclusion == 'success'" in pages_wf,
        "pages.yml must require Validate success",
    )
    assert_true(
        "github.event.workflow_run.head_sha" in pages_wf,
        "pages.yml must check out the validated head_sha",
    )

    worktree_sh = (ROOT / "scripts" / "pr-worktree.sh").read_text(encoding="utf-8")
    assert_true("python3 - " not in worktree_sh, "pr-worktree.sh must use python3 -I - for inline Python")
    assert_true("core.hooksPath=/dev/null" in worktree_sh, "pr-worktree.sh must disable git hooks")
    assert_true("core.fsmonitor=false" in worktree_sh, "pr-worktree.sh must disable git fsmonitor")
    assert_true('rm -rf "$WORKTREE_DIR"' in worktree_sh, "pr-worktree.sh prepare must clear stale worktree folder")

    docs_html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    assert_true("social-preview.png" in docs_html, "docs/index.html must reference social-preview.png")

    install_sh = (ROOT / "install.sh").read_text(encoding="utf-8")
    uninstall_sh = (ROOT / "scripts" / "uninstall.sh").read_text(encoding="utf-8")
    for name, text in (("install.sh", install_sh), ("uninstall.sh", uninstall_sh)):
        assert_true("python3 - " not in text, f"{name} must use python3 -I - for inline Python")
    assert_true("agy plugin validate --strict" in install_sh, "install.sh must run strict validation")
    assert_true(
        'agy plugin validate --strict "$PLUGIN_DEST" || true' not in install_sh
        and 'agy plugin validate --strict "$STAGE_DIR" || true' not in install_sh,
        "install.sh must not ignore agy plugin validate failures",
    )
    readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert_true("delete" in readme_text.lower() and "gh api" in readme_text, "README.md must tell headless users to delete old broad rules")
    for grant in expected_grants:
        headless_grant = grant.replace("${PLUGIN_ROOT}", "${PLUGIN_DEST}")
        readme_grant = grant.replace("${PLUGIN_ROOT}", "/Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer").replace(
            "${CACHE_ROOT}", "/Users/YOUR_USER/Library/Caches/agy-pr-reviewer"
        )
        assert_true(headless_grant in install_sh, f"install.sh headless snippet missing grant: {headless_grant}")
        assert_true(readme_grant in readme_text, f"README.md headless snippet missing grant: {readme_grant}")
    for forbidden in broad_forbidden:
        assert_true(f'"{forbidden}"' not in install_sh, f"install.sh contains broad/forbidden grant: {forbidden}")
        assert_true(f'"{forbidden}"' not in readme_text, f"README.md contains broad/forbidden grant: {forbidden}")

    for rel in (
        "assets/logo.svg",
        "CHANGELOG.md",
        "mcp_config.json",
        "rules/AGENTS.md",
        "docs/index.html",
        "docs/styles.css",
        "docs/install.sh",
        "docs/assets/social-preview.svg",
        "docs/assets/social-preview.png",
        "launchd/com.sahinraj.swift-pr-reviewer.plist.template",
        "install.sh",
        "scripts/pr-worktree.sh",
        "scripts/pr-build.py",
        "scripts/pr-github.py",
        "scripts/pr-config.py",
        "scripts/pr-config-mcp.py",
        "scripts/plugin_update.py",
        "scripts/pr-config-ui.html",
        "scripts/run-headless.sh",
        "scripts/sync-swift-master-skills.sh",
        "scripts/uninstall.sh",
        "sidecars/pr-watcher/validators.py",
        "sidecars/pr-watcher/watch_prs.py",
        "sidecars/pr-watcher/notify.py",
    ):
        assert_true((ROOT / rel).is_file(), f"required file missing: {rel}")

    for script in sorted((ROOT / "scripts").glob("*.sh")) + sorted((ROOT / "scripts").glob("*.py")):
        assert_true(os.access(script, os.X_OK), f"script must be executable (0755): {script.relative_to(ROOT)}")

    print("[ok] All plugin manifests, sidecar schema, frontmatter, guardrails, and required files validated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
