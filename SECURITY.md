# Security Policy

This plugin runs unattended on developer machines and accesses GitHub pull requests. Security and least-privilege defaults are first-class goals.

## Built-in Protections
- **Encoded PR metadata:** Watcher prompts serialize PR metadata as ASCII JSON inside `<pr_metadata>` with `<`, `>`, and `&` escaped and control characters stripped. Diffs are fetched separately with `gh pr diff` (or `scripts/pr-worktree.sh diff` for large PRs) and treated as untrusted data. Helper commands receive only validated host, repo, PR number, and commit SHA values.
- **Enforced review boundaries:** `scripts/pr-github.py` validates `GITHUB_HOST` and `WATCHED_REPOS`, reads `REVIEW_MODE` from settings itself, stores draft baselines under `STATE_DIR/drafts`, requires payload files inside `CACHE_ROOT`, and permits only pending drafts (with baseline checks before replacement) or `COMMENT` reviews.
- **Trusted build gate:** `scripts/pr-build.py` checks `GITHUB_HOST`, `WATCHED_REPOS`, `isCrossRepository`, `author`, worktree `HEAD`, and worktree cleanliness (including untracked and ignored files) before listing schemes or running tests. Cross-repository PRs from authors not listed in `TRUSTED_AUTHORS` receive a diff-only review.
- **Scoped permissions:** `sidecar.json` leaves `workspace_uris` empty and grants only read-only `gh pr` commands, explicit bundled helper subcommands, `read_file(${CACHE_ROOT}/worktrees)`, and `write_file(${CACHE_ROOT}/reviews)`. Bare mirrors and draft baselines live under `STATE_DIR`, outside agent file grants. Headless setup instructions also include `deny` rules for plugin, config, state, and worktree writes.
- **Live settings boundary:** `mcp_config.json`, `scripts/pr-config.py`, and `scripts/pr-config-mcp.py` are intended for interactive user configuration only and are never granted in `sidecar.json` or headless `settings.json`. `scripts/pr-config.py` validates an allowlist of 20 keys, writes atomically to the resolved `config.env` target (`chmod 600`), and never echoes `WEBHOOK_URL`. Tools that change settings are visible only to the panel, headless `deny` rules cover them, and both scripts are read-only during headless reviews.
- **Updates from published releases only:** The panel's Update button and release dropdown install only `vMAJOR.MINOR.PATCH` tags from this repository's fixed URL, after checking that the tag matches its `plugin.json` version. They follow the same rules as the tools that change settings.
- **Defense in depth:** Use a fine-grained GitHub token without `contents: write` access. Builds for trusted PRs still execute with the local macOS user's access; for stronger isolation, run this plugin under a dedicated macOS user account or VM.
- **Safe AppleScript escaping:** `notify.py` escapes quotes, backslashes, and control characters before invoking `osascript`.
- **Isolated worktrees & per-PR DerivedData:** PRs check out in a dedicated cache directory outside active workspaces, and cleanup removes both the worktree and its `DerivedData` directory.
- **Webhook hygiene:** Store `WEBHOOK_URL` locally in Antigravity's `config.json` or `~/.config/swift-pr-reviewer/config.env` (`chmod 600`), never in git.

## Reporting a Vulnerability
Please report security issues privately by opening a GitHub Security Advisory on `sahinraj/antigravity-swift-pr-reviewer` rather than posting exploit details in a public issue.
