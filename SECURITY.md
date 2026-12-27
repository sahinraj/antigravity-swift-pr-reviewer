# Security Policy

This plugin runs unattended on developer machines and accesses GitHub pull requests. Security and least-privilege defaults are first-class goals.

## Built-in Protections
- **Untrusted PR fencing:** PR titles, descriptions, branch names, and diffs are treated strictly as data inside `<pr_metadata>` blocks.
- **No auto-approve or auto-merge:** Rules and permission grants forbid approving, merging, or pushing.
- **Scoped permissions:** `sidecar.json` declares minimal `access_grants` rather than wildcard shell execution.
- **Safe AppleScript escaping:** `notify.py` escapes quotes, backslashes, and control characters before invoking `osascript`.
- **Isolated worktrees:** PRs execute in a dedicated cache directory outside active workspaces.
- **Webhook hygiene:** Store `WEBHOOK_URL` locally in Antigravity's `config.json` or `~/.config/swift-pr-reviewer/config.env` (`chmod 600`), never in git.

## Reporting a Vulnerability
Please report security issues privately by opening a GitHub Security Advisory on `sahinraj/antigravity-swift-pr-reviewer` rather than posting exploit details in a public issue.
