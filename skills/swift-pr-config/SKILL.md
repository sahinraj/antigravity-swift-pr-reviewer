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
- Only make a change the user asked for in this conversation.
- Use the **`settings` MCP tools** `open_settings` (opens the panel in the Antigravity App) and `get_settings` to view settings. Make changes with `scripts/pr-config.py`, or let the user make them in the panel.

## Common Workflows

### Open the interactive panel (Antigravity App)
Call the `open_settings` tool from the `swift-pr-reviewer_settings` MCP server. This opens the clickable settings panel with toggles for `REVIEW_MODE`, `NOTIFY_CHANNEL`, `INCLUDE_DRAFTS`, repo/build/timeout fields, test notification, and tracked PR reset controls.

### View current settings (plain text)
Use `get_settings` (MCP) or:
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py show
```

### Update settings
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py set REVIEW_MODE=draft NOTIFY_CHANNEL=macos,teams
```
Supported keys: `REVIEW_MODE` (`dry-run` | `draft` | `comment`), `NOTIFY_CHANNEL` (`macos`, `slack`, `teams`), `WEBHOOK_URL` (write-only), `INCLUDE_DRAFTS` (`true` | `false`), `REVIEWER_PAUSED` (`true` | `false`), `SCHEDULE_DAYS` (e.g. `mon,tue,wed,thu,fri`), `SCHEDULE_START` (`HH:MM`, default `00:00`), `SCHEDULE_END` (`HH:MM` or `24:00`, default `24:00`), `SCHEDULE_TIMEZONE` (IANA timezone or empty/`local`), `WATCHED_REPOS`, `GITHUB_HOST`, `GITHUB_USERNAME`, `TRUSTED_AUTHORS`, `XCODE_SCHEME`, `DEVICE_FAMILY` (`auto` | `iphone` | `ipad`), `SIMULATOR_NAME`, `MAX_PRS_PER_RUN`, `BUILD_TIMEOUT_MINUTES`, `REVIEW_TIMEOUT_MINUTES`, `GH_TIMEOUT_SECONDS`.

To clear a setting, set it to an empty value, such as `TRUSTED_AUTHORS=` or `SCHEDULE_TIMEZONE=`. This also overrides the App's setup dialog.

### Remove an override (fall back to App `config.json` / default)
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py unset REVIEW_MODE
```

### Pause, resume, or run outside schedule
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py set REVIEWER_PAUSED=true
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py set REVIEWER_PAUSED=false
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py set SCHEDULE_DAYS=mon,tue,wed,thu,fri SCHEDULE_START=08:00 SCHEDULE_END=17:00
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py run-now
```

### Reset or immediately re-review a tracked PR
The PR stays tracked and the next run reviews it again. Both are refused while it is being reviewed.
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py reset-pr "owner/repo#42"
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py review-pr "owner/repo#42"
```

### Send a test notification
```bash
python3 ~/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py test-notify
```

### Update the plugin or change its release
Open the panel and let the user click **Update**, or pick a release in the dropdown and click **Install this release**. Don't install releases from chat.

Changes are saved atomically to `~/.config/swift-pr-reviewer/config.env` (mode `600`) and take effect immediately on the next review run.
