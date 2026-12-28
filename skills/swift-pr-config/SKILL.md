---
name: swift-pr-config
description: >-
  View or change Swift PR Auto-Reviewer settings live without disabling the
  plugin. Opens the interactive settings panel in Antigravity App or updates
  validated overrides in ~/.config/swift-pr-reviewer/config.env (mode 600),
  resets tracked PR state, and sends test notifications.
---

# Swift PR Auto-Reviewer Live Settings

Use this skill whenever the user wants to inspect or toggle Swift PR Auto-Reviewer settings while the plugin stays enabled.

## Safety Rules
- **Interactive user requests only.** Never change settings during an automated PR review run.
- **Never read or echo `WEBHOOK_URL`** from `config.env` or `config.json`. Only report whether it is configured (`configured` / `not set`).
- Prefer the plugin's **`settings` MCP tools** when available (especially `open_settings` in the Antigravity App, which opens the interactive UI panel), or run `scripts/pr-config.py` directly.

## Common Workflows

### Open the interactive panel (Antigravity App)
Call the `open_settings` tool from the `swift-pr-reviewer_settings` MCP server. This opens the clickable settings panel with toggles for `REVIEW_MODE`, `NOTIFY_CHANNEL`, `INCLUDE_DRAFTS`, repo/build/timeout fields, test notification, and tracked PR reset controls.

### View current settings (plain text)
Use `get_settings` (MCP) or:
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py show
```

### Update settings
Use `update_settings` (MCP) or:
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py set REVIEW_MODE=draft NOTIFY_CHANNEL=macos,teams
```
Supported keys: `REVIEW_MODE` (`dry-run` | `draft` | `comment`), `NOTIFY_CHANNEL` (`macos`, `slack`, `teams`), `WEBHOOK_URL` (write-only), `INCLUDE_DRAFTS` (`true` | `false`), `WATCHED_REPOS`, `GITHUB_HOST`, `GITHUB_USERNAME`, `TRUSTED_AUTHORS`, `XCODE_SCHEME`, `SIMULATOR_NAME`, `MAX_PRS_PER_RUN`, `BUILD_TIMEOUT_MINUTES`, `REVIEW_TIMEOUT_MINUTES`, `GH_TIMEOUT_SECONDS`.

### Remove an override (fall back to App `config.json` / default)
Use `unset_settings` (MCP) or:
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py unset REVIEW_MODE
```

### Reset a tracked PR so it can be re-reviewed
Use `reset_pr_state` (MCP) or:
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py reset-pr "owner/repo#42"
```

### Send a test notification
Use `send_test_notification` (MCP) or:
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py test-notify
```

Changes are saved atomically to `~/.config/swift-pr-reviewer/config.env` (mode `600`) and take effect immediately on the next review run.
