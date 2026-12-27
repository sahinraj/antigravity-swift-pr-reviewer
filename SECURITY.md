# Security Policy

This plugin runs unattended on developer machines and accesses GitHub pull requests. Security and least-privilege defaults are first-class goals.

## Built-in Protections
- **Encoded PR metadata:** Watcher prompts serialize PR metadata as ASCII JSON inside `<pr_metadata>` with `<`, `>`, and `&` escaped and control characters stripped. Diffs are fetched separately with `gh pr diff` and treated as untrusted data. Helper commands receive only validated host, repo, PR number, and commit SHA values.
- **Enforced review boundaries:** `scripts/pr-github.py` reads `REVIEW_MODE` from settings itself, requires payload files inside `CACHE_ROOT`, and permits only pending drafts (with verbatim baseline checks before replacement) or `COMMENT` reviews.
- **Trusted build gate:** `scripts/pr-build.py` checks `isCrossRepository` and `author` from GitHub and verifies the worktree `HEAD` before listing schemes or running tests. Cross-repository PRs from authors not listed in `TRUSTED_AUTHORS` receive a diff-only review.
- **Scoped permissions:** `sidecar.json` grants only read-only `gh pr` commands and explicit bundled helper subcommands, without raw `gh api`, bare `python3`, `xcodebuild`, or `swift test`. Headless setup instructions also include `deny` rules for plugin and configuration files.
- **Defense in depth:** Use a fine-grained GitHub token without `contents: write` access. Builds for trusted PRs still execute with the local macOS user's access; for stronger isolation, run this plugin under a dedicated macOS user account or VM.
- **Safe AppleScript escaping:** `notify.py` escapes quotes, backslashes, and control characters before invoking `osascript`.
- **Isolated worktrees & per-PR DerivedData:** PRs check out in a dedicated cache directory outside active workspaces, and cleanup removes both the worktree and its `DerivedData` directory.
- **Webhook hygiene:** Store `WEBHOOK_URL` locally in Antigravity's `config.json` or `~/.config/swift-pr-reviewer/config.env` (`chmod 600`), never in git.

## Reporting a Vulnerability
Please report security issues privately by opening a GitHub Security Advisory on `sahinraj/antigravity-swift-pr-reviewer` rather than posting exploit details in a public issue.
