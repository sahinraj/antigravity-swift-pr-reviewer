# Changelog

All notable changes to **Swift PR Auto-Reviewer** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- **Git's explicit bare repository setting:** `scripts/pr-worktree.sh` stopped with "cannot use bare repository" on machines where git has `safe.bareRepository=explicit`. It now names its mirror with `--git-dir`, so preparing, diffing and cleaning up a PR work with that setting on.
- **Leftover `launchd` agent:** Running `install.sh` without `--headless` kept an agent that an older version had left in `~/Library/LaunchAgents`, so headless reviews could still start at login with the App's repos. Every install now unloads and removes that agent when `WATCHED_REPOS` isn't set in `config.env`.

## [1.5.0] - 2027-01-01

### Added
- **Default inline code comments:** Updated `swift-pr-review` skill, `comment-style-guide.md`, `rules/AGENTS.md`, `agents/swift-pr-reviewer.md`, and the `watch_prs.py` review prompt to set `commit_id` to the PR `HEAD` SHA and post every finding tied to a changed diff line inside `comments[]` (`path`, `line`, `side: "RIGHT"`, optional `start_line`/`start_side`, `"side": "LEFT"` for deleted lines, and GitHub ```` ```suggestion ```` blocks for drop-in fixes). Top-level `body` is reserved for the summary, `Coverage:` line, build/test results, and non-diff-line notes, moving only rejected findings to `body` on HTTP 422 line-anchor errors.
- **Fast `Review now` / `Run Now` pickup in App mode:** Switched `sidecar.json` to run `watch_prs.py --mode sidecar --sidecar-tick` every minute with zero LLM tokens and zero GitHub calls when idle. Queued **Review now** PRs start within ~1 minute via targeted `only_queued` checks (without scanning every repo), **Run Now** runs a full scan within ~1 minute, failed queued dispatches apply a 10-minute backoff (cleared on a fresh click), and scheduled full scans remain hourly.

### Improved
- **Clearer queued status copy:** Updated `trigger_run_now()`, `format_snapshot_text()`, `pr-config-ui.html`, and `README.md` to reflect ~1-minute pickup in the Antigravity App and hourly pickup in headless `launchd` mode.

## [1.4.0] - 2026-12-30

### Added
- **Live Open PRs dashboard & Scan Open PRs:** Added a parallel read-only GitHub scanner (`scan_open_prs` app-only MCP tool and `pr-config.py scan-open-prs`, up to 100 open PRs per repo with a limit notice) cached to `STATE_DIR/open-prs-cache.json` (`0600`), with an **auto-scan** on panel load when missing or stale (>5 minutes), a **Scan Open PRs** button, a **Requested** KPI card & filter pill (including team review requests), PR titles and authors, `draft` / `review requested` / `your PR` / `reviewer assigned` / `no reviewer` badges, search across title and author, and one-click **Review now** on every open PR.
- **App-only dashboard snapshot tool:** Added `get_dashboard_snapshot` (`visibility: ["app"]`) for panel refreshes and scoped `get_settings`, `open_settings`, and `format_snapshot_text()` to summary fields.

### Fixed
- **Stale review & lifecycle accuracy:** Compared cached `head_sha` against `state.json` to display **new commits since review** instead of an outdated review status (without counting it as **Clean**), and preferred newer `CLOSED`/`MERGED` lifecycle states from `state.json` over older scan caches.
- **Resilient scanning:** Preserved previously cached entries for repositories that fail during a rescan, added Homebrew paths to the `gh` lookup used by `scan_open_prs()`, and surfaced scan errors in the dashboard warning banner.
- **Queued retry limit:** Removed queued PRs from `force_review_prs` in `watch_prs.py` once they reach `max_retry_attempts` so they stop retrying and notifying every hour.

## [1.3.1] - 2026-12-30

### Improved
- **Dashboard status & queued Run Now clarity:** Separated schedule status parts with ` · `, surfaced queued PR counts, added a tooltip on **Run Now**, clarified queued **Run Now** / **Review now** messaging for both App sidecar and headless `launchd` setups, and noted `review-requested:@me` in the empty PR Dashboard state.
- **Shared `agentapi` lookup:** Added `find_agentapi()` checking `PATH` and executable `ANTIGRAVITY_AGENTAPI_EXE` (normalized to an absolute path).

### Fixed
- **Failed manual sidecar dispatch recovery:** When `agentapi` exits non-zero during an `--only-pr` or `--ignore-schedule` run (and retries remain), `watch_prs.py` now queues the PR in `meta.json` so the next hourly poll retries it even while paused or outside the active schedule.

## [1.3.0] - 2026-12-29

### Added
- **Schedule & Controls** in the settings panel (`REVIEWER_PAUSED`, `SCHEDULE_DAYS`, `SCHEDULE_START`, `SCHEDULE_END`, `SCHEDULE_TIMEZONE`) with **24×7**, **Weekdays 8–5**, and **Custom** presets, instant **Pause / Resume**, and **Run Now** (launches immediately when `agentapi` or `agy` is on `PATH`, or queues a one-time run for the next poll).
- **Review now** button next to **Reset** on each tracked PR (plus `run_now` and `review_pr_now` app-only MCP tools, `pr-config.py run-now` / `review-pr`, and `watch_prs.py --ignore-schedule` / `--only-pr`).
- **DEVICE_FAMILY** selector (`auto` | `iPhone` | `iPad`) in the settings panel (`scripts/pr-config.py` and `scripts/pr-config-ui.html`).
- **Live PR Dashboard & auto-refresh** in the settings panel: automatic polling (`15s` / `30s` / `60s`, pauses when hidden and preserves unsaved edits), KPI summary cards (`Open Tracked`, `In Progress`, `Clean`, `Attention`, `Queued`), status filter pills, repo filter, search box, clickable PR links, relative timestamps, attempt counts, and inline failure details.
- **Submodule support for trusted PR builds:** `scripts/pr-build.py` initializes and updates git submodules recursively (with hooks/fsmonitor disabled, `protocol.file.allow=never`, `GIT_TERMINAL_PROMPT=0`, and heartbeat/timeout support) when `.gitmodules` is present, and `scripts/pr-worktree.sh` uses `worktree remove --force --force` to clean up populated submodules.
- **Full-PR coverage & docs/plans checklist:** Updated `swift-pr-review` skill, `review-checklist.md`, `comment-style-guide.md`, `rules/AGENTS.md`, `agents/swift-pr-reviewer.md`, and `watch_prs.py` prompt to inventory and review every changed file (code, tests, docs, plans, specs, configs, scripts, and submodule updates) and include a `Coverage: Reviewed X/Y changed files` line in the review body.

### Improved
- **Evidence-based comment filtering:** Required verifying every draft finding against surrounding context in the isolated worktree and dropping speculative, pre-existing, duplicate, and stylistic comments.

### Fixed
- **Simulator device family selection:** Stripped quotes from `TARGETED_DEVICE_FAMILY` values, searched all available iOS runtimes for the preferred family before falling back to any simulator, and added `DEVICE_FAMILY` / `--device-family` (`auto` | `iphone` | `ipad`).

## [1.2.1] - 2026-12-28

### Fixed
- Look up `terminal-notifier` in `/opt/homebrew/bin` and `/usr/local/bin` when not on `PATH` (for minimal Dock/launchd environments), and log a stderr tip to install it when falling back to `osascript`.

## [1.2.0] - 2026-12-28

### Added
- **Update button and release dropdown** in the settings panel. Update installs the newest release. The dropdown installs any published release, including an older one, and stays on it until you change it. Settings, tracked PRs and synced skills are kept.

### Fixed
- Rebuild a bare mirror that is damaged or has lost its `origin` remote, instead of failing on every run.
- Send the failure alert and continue with the next PR when `agy` itself exits with 130 or 143. Only a signal to the watcher now stops the cycle.
- Clearing a field in the settings panel now takes effect when the App's setup dialog also has a value, and the panel says so when an environment variable still wins.
- **Save** in the settings panel stores only the changed fields, and **undo** removes a single override, so other settings keep following the App's setup dialog.
- **Reset** keeps the PR tracked, so it is reviewed again even after GitHub has dropped the review request.
- Notifier output no longer mixes with the settings server's replies.

### Changed
- Settings tools that make changes are now only for the panel. In chat, `/swift-pr-config` uses `scripts/pr-config.py`. Headless setups should add the two new `deny` rules from the README.
- Disabled git hooks and `fsmonitor` inside `scripts/plugin_update.py` `_git()` to match the other helper scripts.

## [1.1.1] - 2026-12-28

### Fixed
- **Headless signal cleanup (#28):** Forwarded `SIGTERM`/`SIGINT` in headless mode to stop the `agy` child process group, record failure, release `review.lock`, and skip launching further PRs; `SIGTERM` during polling also releases the lock.
- **State & concurrency reliability (#29, #31, #36, #40):** Marked deleted/inaccessible tracked PRs as `NOT_FOUND` (re-tracking if they reappear), deduplicated `WATCHED_REPOS` case-insensitively, serialized state read-modify-write under one lock, passed `--limit 100` to `gh pr list`, and started the polling-error alert cooldown only after successful delivery.
- **Isolated mirror locking & cleanup (#30, #39):** Added per-repo locking and atomic temp-clone replacement for bare mirrors; preferred an Xcode project when `XCODE_SCHEME` is set even with a root `Package.swift`; selected simulators by exact UDID and numeric runtime version; handled `SIGINT` during builds; generated unique `.xcresult` bundle names and deleted them during PR cleanup.
- **Notifications & GitHub helper (#32, #33, #34, #38):** Anchored restored draft comments consistently and omitted dropped inline comments from the baseline, accepted 64-bit GitHub review IDs (up to 19 digits), caught `http.client.HTTPException` on malformed webhook responses, and validated `http(s)` URLs before passing to `terminal-notifier -open`.
- **Prompt, installer & docs (#35, #37, #41):** Quoted the worktree script path in `watch_prs.py` prompts, passed `-I` to inline `python3` invocations in `install.sh` and `scripts/uninstall.sh` (enforced in `tests/validate_repo.py`), and corrected the `CACHE_ROOT` description in `sidecar.json`.

## [1.1.0] - 2026-12-28

### Added
- **Live settings panel (MCP App):** Bundled `mcp_config.json`, `scripts/pr-config-mcp.py`, and `scripts/pr-config-ui.html` to toggle `REVIEW_MODE`, `NOTIFY_CHANNEL`, `INCLUDE_DRAFTS`, repo/build/timeout options, write-only `WEBHOOK_URL`, test notifications, and tracked PR resets while the plugin stays enabled.
- **`/swift-pr-config` skill:** Interactive chat skill backed by `scripts/pr-config.py` (allowlisted validation, atomic writes to mode `600` `config.env`, never echoes `WEBHOOK_URL`).
- **Marketplace packaging:** Added `$schema`, bundled 1:1 `assets/logo.svg`, concise Marketplace `description`, `suggestedPrompts`, and `CHANGELOG.md`.
- **iPad simulator auto-detection & override:** `scripts/pr-build.py` detects iPad-only `TARGETED_DEVICE_FAMILY = 2` schemes and adds `SIMULATOR_NAME` override support.
- **Local diff helper:** `scripts/pr-worktree.sh diff` provides a local diff fallback for pull requests exceeding GitHub's 20,000-line `HTTP 406` API limit.
- **Scoped review & build helpers:** Added `scripts/pr-github.py` (enforces `REVIEW_MODE`, allows only pending drafts or `COMMENT` reviews), `scripts/pr-build.py` (enforces `TRUSTED_AUTHORS` / same-repo gating, worktree cleanliness, `HEAD` verification, per-PR `DerivedData`, and `BUILD_TIMEOUT_MINUTES`), and shared `sidecars/pr-watcher/validators.py`.
- **Microsoft Teams Workflows support:** Adaptive Card payload formatting with proper escaping and Power Automate setup documentation.

### Changed
- Pre-filled optional `sidecar.json` defaults with `(none)` or `auto` so the Antigravity setup dialog proceeds without manual placeholder edits.
- Stored bare git mirrors and draft baselines under `STATE_DIR` (`~/.local/state/swift-pr-reviewer`) outside agent file grants.
- Replaced raw `gh api`, `python3`, `xcodebuild`, `xcrun simctl`, and `swift test` grants with explicit bundled helper subcommands in `sidecar.json` and headless setup docs.
- Parsed `config.env` as plain data in `scripts/run-headless.sh` instead of sourcing it in the shell, and preserved symlinked `config.env` targets during migration.
- Pinned GitHub Actions workflows to full commit SHAs, gated Pages deployment on `validate-linux`, moved `validate-macos` to an optional workflow, and pinned `scripts/sync-swift-master-skills.sh` to a specific upstream commit SHA.

### Security
- Encoded PR metadata as ASCII JSON inside `<pr_metadata>` with `<`, `>`, and `&` escaped and control characters stripped.
- Escaped Slack and Teams webhook fields for untrusted text.
- Enforced `GITHUB_HOST` and `WATCHED_REPOS` allowlists across helpers and ran inline Python with `-I` inside `scripts/pr-worktree.sh`.
- Kept `pr-config.py`, `pr-config-mcp.py`, and `mcp(` out of `sidecar.json` and headless `settings.json` grants.

## [1.0.0] - 2026-12-27

### Added
- Initial public release of **Swift PR Auto-Reviewer**: Antigravity plugin, hourly zero-token `watch_prs.py` sidecar, headless macOS `launchd` fallback, isolated git worktree helper, Principal-level `swift-pr-review` skill and rules, macOS/Slack notifier, one-command installer, and GitHub Pages documentation site.
