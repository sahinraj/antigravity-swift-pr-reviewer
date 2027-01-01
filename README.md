# Antigravity Swift PR Auto-Reviewer

[![Validate](https://github.com/sahinraj/antigravity-swift-pr-reviewer/actions/workflows/validate.yml/badge.svg)](https://github.com/sahinraj/antigravity-swift-pr-reviewer/actions/workflows/validate.yml)
[![Release](https://img.shields.io/github/v/release/sahinraj/antigravity-swift-pr-reviewer?color=a78bfa)](https://github.com/sahinraj/antigravity-swift-pr-reviewer/releases/latest)
[![Website](https://img.shields.io/badge/docs-GitHub%20Pages-63a8ff)](https://sahinraj.github.io/antigravity-swift-pr-reviewer/)
[![License: MIT](https://img.shields.io/badge/license-MIT-62e6bd)](LICENSE)

An open-source, all-in-one **Google Antigravity plugin + scheduled sidecar** for macOS that automatically reviews iOS and Swift pull requests like a **Principal Software Engineer**.

- **Zero-token hourly polling** — a lightweight Python script checks GitHub / GitHub Enterprise Server via `gh` and only invokes Antigravity when a **new PR or new HEAD commit** arrives where you are a requested reviewer.
- **Isolated local builds & unit tests** — checks out every PR into a temporary `git worktree` with per-PR `DerivedData` (removed during cleanup), auto-selects an iPad or iPhone simulator (with `SIMULATOR_NAME` override), provides a local diff fallback (`pr-worktree.sh diff`) for >20,000-line PRs, runs builds only for same-repository PRs or authors in `TRUSTED_AUTHORS` via `scripts/pr-build.py`, and **never touches your active Xcode branch**.
- **Principal-level reviews** — pairs built-in review rules with optional synced skills from [ios-swift-master-copilot](https://github.com/sahinraj/ios-swift-master-copilot) (Swift 6.4, Concurrency, SwiftUI, SwiftData, Accessibility, Security, Testing).
- **Polite, actionable inline comments & instant pings** — posts line-specific findings inline inside `comments[]` (with `commit_id` and GitHub suggestion blocks where a drop-in fix exists) through `scripts/pr-github.py` (enforcing `REVIEW_MODE` and allowing only pending drafts or `COMMENT` reviews), reserves the top-level summary for overview, `Coverage:`, build/test results, and non-diff notes, and sends you a macOS / Slack / Teams notification whether issues were found **or** the PR passed cleanly.
- **Live settings, Open PRs dashboard & updates while enabled** — click **Scan Open PRs** (auto-scans on open) to view every open PR across your watched repos with **Requested** / **Open** / **Clean** / **Attention** filters, toggle `REVIEW_MODE`, `DEVICE_FAMILY` (`auto` / `iPhone` / `iPad`), `NOTIFY_CHANNEL`, `INCLUDE_DRAFTS`, set run schedules (**24×7**, **Weekdays 8–5**, or **Custom**), **Pause / Resume** polling, trigger **Run Now** or per-PR **Review now** (picked up within ~1 minute in the Antigravity App), edit repo/build/timeout fields, reset tracked PRs, send a test notification, and update or switch between published releases anytime from the interactive **PR Reviewer Settings** panel (MCP App) — or use the **`/swift-pr-config`** chat skill — without disabling the plugin.
- **Enterprise ready** — supports GitHub Enterprise Server (`GH_HOST`), scoped `agent_permissions`, JSON-encoded PR metadata, lockfiles, and a headless macOS `launchd` fallback.

**[Website & Quickstart →](https://sahinraj.github.io/antigravity-swift-pr-reviewer/)**

---

## Why a Plugin + Scheduled Sidecar?

| Approach | Verdict | Why |
| :--- | :--- | :--- |
| **Global Plugin + Scheduled Sidecar** *(Default)* | **Best** | One-command install, built-in UI setup dialog (`arguments`), scoped permission review (`agent_permissions`), Automations status & logs, zero-token polling. |
| **Headless `launchd` + `agy -p`** *(Included fallback)* | **Best for build Macs** | Reuses the exact same plugin with no desktop GUI required — ideal for an always-on office Mac Mini. |
| **Plain `/automation` prompt** | Good for solo | Fast for one personal reminder, harder to share, version, or bundle with Swift review skills and pre-filter scripts. |
| **GitHub Actions runner** | Poor fit here | Loses your local Antigravity session, Xcode Simulator cache, and macOS enterprise tooling. |

---

## Architecture

```mermaid
flowchart TD
    A["Sidecar Tick (every min, 0 tokens)\nhourly scan + ~1m Review now"] --> B["sidecars/pr-watcher/watch_prs.py\n--mode sidecar --sidecar-tick"]
    B -->|"gh pr list --search review-requested:@me"| C{"New PR or new HEAD SHA\nnot in state.json?"}
    C -->|"No"| D["Exit silently"]
    C -->|"Yes (atomic review.lock)"| E["agentapi new-conversation\n(or agy -p in headless mode)"]
    E --> F["scripts/pr-worktree.sh\n~/Library/Caches/agy-pr-reviewer/worktrees/"]
    F --> G["scripts/pr-build.py\n(trust & HEAD check; per-PR DerivedData)"]
    G --> H["Analyze diff with swift-pr-review skill\n+ synced ios-swift-master skills"]
    H --> I{"Any valid, high-signal\nissues or improvements?"}
    I -->|"Yes"| J["scripts/pr-github.py\n(dry-run | draft | COMMENT only)"]
    I -->|"No (Clean + Passed)"| K["Do NOT auto-approve\nSummarize checks passed"]
    J --> L["notify.py (macOS / Slack / Teams)\nwith clickable PR link"]
    K --> L
    L --> M["Record HEAD SHA in state.json\nClean worktree + DerivedData & release lock"]
```

---

## Sequence Flow

```mermaid
sequenceDiagram
    actor Dev as Team Member
    participant GH as GitHub / GHES
    participant Watch as watch_prs.py (Hourly)
    participant Agy as Antigravity Reviewer
    participant Xcode as Worktree + Simulator
    actor You as Reviewer (You)

    Dev->>GH: Opens PR & requests your review
    Watch->>GH: gh pr list (review-requested:@me)
    GH-->>Watch: PR #42 @ head SHA abc1234
    Watch->>Watch: SHA not in state.json → acquire lock
    Watch->>Agy: Launch review with encoded PR metadata JSON
    Agy->>Xcode: pr-worktree.sh prepare
    Agy->>Xcode: pr-build.py test (trust check + per-PR DerivedData)
    Xcode-->>Agy: Test results + xcresult (or diff-only if untrusted)
    Agy->>Agy: Review diff (Concurrency, SwiftUI, SwiftData, Security, A11y)
    alt Issues or improvements found
        Agy->>GH: pr-github.py draft-create / comment (never APPROVE)
        Agy->>You: notify.py → "Review Posted: repo#42"
    else Clean & all checks pass
        Agy->>You: notify.py → "Ready for Review: repo#42"
    end
    Agy->>Watch: --mark-reviewed repo#42 --sha abc1234 (releases lock)
```

---

## One-Command Install (macOS)

### Option A: One-line bootstrap (recommended)
```bash
curl -fsSL https://sahinraj.github.io/antigravity-swift-pr-reviewer/install.sh | bash
```

To also sync all 9 Swift 6.4 / SwiftUI / SwiftData skills from [ios-swift-master-copilot](https://github.com/sahinraj/ios-swift-master-copilot):
```bash
curl -fsSL https://sahinraj.github.io/antigravity-swift-pr-reviewer/install.sh | bash -s -- --with-swift-master
```

### Option B: Clone and inspect first
```bash
git clone https://github.com/sahinraj/antigravity-swift-pr-reviewer.git
cd antigravity-swift-pr-reviewer
./install.sh --with-swift-master
```

### Option C: Headless Mac Mini / CI Mac (`launchd`)
```bash
./install.sh --with-swift-master --headless
# Then edit ~/.config/swift-pr-reviewer/config.env with your WATCHED_REPOS
```

### Prerequisites
- macOS with **Google Antigravity** (App for sidecars, or `agy` CLI for headless mode)
- **GitHub CLI (`gh`)** authenticated (`gh auth login`, or `gh auth login --hostname github.yourcompany.com` for GHES). For a stronger repository boundary, use a fine-grained token without `contents: write` access.
- **Xcode Command Line Tools** / **Xcode** (for `xcodebuild` / `swift test`)
- **Python 3** (macOS built-in or Homebrew — **zero `pip` packages required**)
- Optional: `brew install terminal-notifier` for clickable macOS notification banners

---

## First-Time Setup in Antigravity App

1. Open **Antigravity → Plugins → Installed**.
2. Click **More actions (⋮) → Enable** on **Swift PR Auto-Reviewer**.
3. Fill in the **Set up** dialog:
   - `WATCHED_REPOS`: comma-separated `owner/repo` list (e.g., `acme/ios-app,acme/design-system`)
   - `GITHUB_HOST`: `github.com` or your GitHub Enterprise Server host
   - `GITHUB_USERNAME`: your GitHub handle (leave as `(none)` if unused)
   - `REVIEW_MODE`: start with **`draft`** (or `dry-run`) for your first week, then switch to **`comment`**
   - `NOTIFY_CHANNEL`: `macos`, `slack`, `teams`, or `macos,slack`
   - `WEBHOOK_URL`: optional Slack or Microsoft Teams incoming webhook URL (leave as `(none)` if using `macos` only)
   - `XCODE_SCHEME`: optional default Xcode scheme (leave as `auto` to auto-detect)
   - `TRUSTED_AUTHORS`: optional comma-separated GitHub handles allowed to run builds/tests on cross-repository PRs (leave as `(none)` if unused)
4. Review and approve the **scoped permissions** dialog (read PRs plus bundled helper subcommands only — no raw `gh api`, `python3`, `xcodebuild`, `swift test`, push, merge, or approve grants).
5. Check **Automations → Swift PR Auto-Reviewer** to confirm the hourly sidecar is active (plugin-bundled sidecar entries in **Automations** don't show a **Run Now** button; use **Run Now** in **PR Reviewer Settings** — which starts immediately when `agentapi` or an installed headless launchd job is available, or queues a one-time run for the next poll — or run `watch_prs.py --mode sidecar --dry-run` / `/swift-pr-review review ORG/REPO#PR in dry-run mode`). Sidecar logs are stored under `~/.gemini/antigravity/sidecar_data/swift-pr-reviewer/pr-watcher/logs/`.
6. In **Settings → General → Application**, enable **Prevent sleep** and **Keep in menu bar** so hourly checks fire even when app windows are closed.

### Changing Settings Live (While Enabled)
You don't need to disable and re-enable the plugin to toggle settings:
- **Interactive UI panel (MCP App):** Run `/swift-pr-config` and ask to open the settings panel (or launch **PR Reviewer Settings** from the Plugins / side panel menu in Antigravity App; if using the Knowledge Work layout, switch **Settings → General → Interface Layout** to **Software Engineering**). Click **Scan Open PRs** (auto-scans on open when missing or >5 min old; also `pr-config.py scan-open-prs`) to list all open PRs across `WATCHED_REPOS` cached in `STATE_DIR/open-prs-cache.json`, filter with the **Requested** KPI card/pill (including team requests), **Open**, **In Progress**, **Clean**, **Attention**, **Closed/Merged**, repo dropdown, or search, and click **Review now** on any open PR. Use **Schedule & Controls** to **Pause / Resume** polling, click **Run Now** (bypasses pause or schedule once), or choose **24×7**, **Weekdays 8–5**, or **Custom** days/hours/timezone. Toggle `REVIEW_MODE` (`dry-run` / `draft` / `comment`), `DEVICE_FAMILY` (`auto` / `iPhone` / `iPad`), `NOTIFY_CHANNEL`, `INCLUDE_DRAFTS`, repo/build/timeout fields, click **Reset** on tracked PRs, or send a test notification.
- **Chat skill (`/swift-pr-config`):** Ask in chat, e.g. `/swift-pr-config set REVIEW_MODE=draft NOTIFY_CHANNEL=macos,teams`, `run-now`, or `review-pr org/repo#42`.
- All changes are validated and saved atomically to `~/.config/swift-pr-reviewer/config.env` (mode `600`), never echoing `WEBHOOK_URL`, and apply immediately on the next run. Neither the MCP server nor `scripts/pr-config.py` is granted in `sidecar.json`, and the settings tools that make changes are only for the panel. Approve settings changes one at a time rather than always allowing them.
- **Save** stores only the fields you changed, so the rest keep following the App's setup dialog. Clearing a field also overrides the setup dialog. Click **undo** next to a field (or run `pr-config.py unset KEY`) to use the setup dialog's value again.
- **Pause / Resume** skips automatic polls when paused without disabling the plugin. If a manual **Run Now** or **Review now** is triggered while a review is already running, it is queued in `STATE_DIR/meta.json` and runs ahead of normal polling on the next cycle (even while paused or outside your schedule).
- **Reset** makes the next run review a tracked PR again. **Review now** resets the PR and immediately starts (or queues) a targeted re-review. Both are refused while that PR is being reviewed.
- **Update** installs the newest release. To use a specific release, pick its number in the dropdown and click **Install this release**. See [Updating and Choosing a Release](#updating-and-choosing-a-release).
- On headless Macs, the `deny` rules below also cover the settings tools, so run `pr-config.py` in Terminal there.

### Updating and Choosing a Release
The **Version** section at the top of the settings panel shows the installed release. After installing another one, quit and reopen Antigravity to start using it.

- Your settings, tracked PRs and synced skills are kept. If the install fails, the current release stays in place.
- A release you pick from the dropdown stays until you click **Update** or pick another one. Antigravity may still replace it if it updates the plugin itself; the panel tells you when that happened.
- Releases 1.1.1 and older don't have the Update button or the dropdown. To come back from one, run the installer again in Terminal:
  ```bash
  curl -fsSL https://sahinraj.github.io/antigravity-swift-pr-reviewer/install.sh | bash
  ```
- Installing is refused while a review is running.
- Opening the panel asks github.com for this repository's release tags, using `git`. No settings are sent.

**Publishing a release:** the panel lists tags named `vMAJOR.MINOR.PATCH`. Set the same `version` in `plugin.json` first, because a release that doesn't match its tag is not installed.

---

## Configuration Reference

Settings resolve in this order: **Environment variables → `~/.config/swift-pr-reviewer/config.env` → `~/.gemini/config/config.json` (`argumentValues`)**. Empty values (such as unconfigured `WATCHED_REPOS`) are skipped so App settings are never overridden — except `COMMENT_FOOTER`, which honors an explicit empty string (`COMMENT_FOOTER=""`) to omit the footer. `config.env` is parsed as plain data (never sourced by the shell); both `export KEY=value` and trailing `# comments` are supported.

App sidecar and headless `launchd` modes share `~/.local/state/swift-pr-reviewer` (override with `STATE_DIR` in `config.env`) so a PR is not reviewed twice if you switch modes. When syncing optional Swift Master skills, `scripts/sync-swift-master-skills.sh` fetches a pinned commit SHA (`PINNED_REF`); to update it, run `git ls-remote https://github.com/sahinraj/ios-swift-master-copilot.git HEAD` and update `PINNED_REF` (or pass `IOS_SWIFT_MASTER_REF=<sha>` for a one-off sync).

| Key | Default | Description |
| :--- | :--- | :--- |
| `WATCHED_REPOS` | *(required)* | Comma-separated `owner/repo` repositories to watch |
| `GITHUB_HOST` | `github.com` | Custom hostname for GitHub Enterprise Server (`GH_HOST` + `--repo HOST/OWNER/REPO` + `--hostname HOST`) |
| `GITHUB_USERNAME` | `""` | Your GitHub handle (skips your own PRs; adds optional `cc @handle`) |
| `REVIEW_MODE` | `draft` | `dry-run` (local report only), `draft` (pending review), or `comment` (live `COMMENT` review) — enforced in `scripts/pr-github.py` |
| `NOTIFY_CHANNEL` | `macos` | `macos`, `slack`, `teams`, or comma-separated list (e.g. `macos,slack`) |
| `WEBHOOK_URL` | `""` | Slack incoming webhook URL, or Microsoft Teams **Workflows** webhook URL (Adaptive Card; Office 365 Connectors were retired in May 2026) |
| `XCODE_SCHEME` | *(auto)* | Optional default scheme override for `xcodebuild test`. When set, an Xcode workspace or project is built even if the repo also has a root `Package.swift` |
| `DEVICE_FAMILY` | `auto` | Simulator device family when `SIMULATOR_NAME` is unset: `auto` (detects `TARGETED_DEVICE_FAMILY`), `iphone`, or `ipad` (selectable in the settings panel, or `--device-family` on `pr-build.py test`) |
| `SIMULATOR_NAME` | *(auto)* | Optional iOS Simulator name override (otherwise picks an iPad simulator for iPad-only `TARGETED_DEVICE_FAMILY = 2` schemes, and iPhone otherwise) |
| `REVIEWER_PAUSED` | `false` | Pause automatic polling without disabling the plugin (`true` / `false`; toggle live with **Pause / Resume** in the settings panel) |
| `SCHEDULE_DAYS` | `mon,tue,wed,thu,fri,sat,sun` | Comma-separated active days for automatic polling (e.g. `mon,tue,wed,thu,fri`) |
| `SCHEDULE_START` | `00:00` | Active window start time in 24-hour `HH:MM` format (e.g. `08:00`) |
| `SCHEDULE_END` | `24:00` | Active window end time in 24-hour `HH:MM` format or `24:00` (e.g. `17:00`; supports overnight windows when start > end) |
| `SCHEDULE_TIMEZONE` | *(local)* | Optional IANA timezone (e.g. `America/Los_Angeles`); empty or `local` uses system local time |
| `TRUSTED_AUTHORS` | `""` | Optional comma-separated GitHub handles allowed to run builds/tests on cross-repository PRs (same-repository PRs are trusted by default) |
| `REVIEW_TIMEOUT_MINUTES` | `45` | Timeout passed to `agy -p --print-timeout` in headless mode (with a 2-minute subprocess grace buffer); lock/pending TTLs scale above this automatically |
| `BUILD_TIMEOUT_MINUTES` | `180` | Maximum run time for a single `scripts/pr-build.py test` run before stopping the build process group and heartbeats |
| `GH_TIMEOUT_SECONDS` | `60` | Subprocess timeout for `gh pr list` / `gh pr view` polling calls |
| `MAX_RETRY_ATTEMPTS` | `3` | Retry cap per PR commit before marking `gave_up` and notifying once |
| `POLL_ERROR_COOLDOWN_SECONDS` | `21600` | Minimum seconds between repeated polling-error alerts (default: 6 hours) |
| `INCLUDE_DRAFTS` | `false` | Set `true` to also review draft PRs |
| `MAX_PRS_PER_RUN` | `1` | Caps launch attempts per hourly tick (failed launches count toward the limit) |
| `CACHE_ROOT` | `~/Library/Caches/agy-pr-reviewer` | Root for temporary worktrees, per-PR `DerivedData`, logs, and review payloads. A custom location gets its own `agy-pr-reviewer` subfolder, and `--purge-cache` deletes only that subfolder. Run `install.sh` again after changing it so the agent is allowed to use the new folder |
| `STATE_DIR` | `~/.local/state/swift-pr-reviewer` | Folder for `state.json`, `review.lock`, bare mirrors (`bare/`), and draft baselines (`drafts/`), shared by App and headless modes (not in the App form) |
| `COMMENT_FOOTER` | *enabled* | Transparent footer appended to review bodies |

### Headless Mode Permissions (`~/.gemini/antigravity-cli/settings.json`)

Sidecar `agent_permissions` apply only to conversations launched by `agentapi` inside the Antigravity App. For headless `launchd` runs (`agy -p`), add these scoped `allow` and `deny` rules to `~/.gemini/antigravity-cli/settings.json` (otherwise unattended runs exit `0` without calling `--mark-reviewed`, which the watcher detects and records as `failed`).

> **Upgrading existing headless setups:** Adding the new rules is **not** enough — you must **delete** the old broad rules (`command(gh api)`, `command(python3)`, `command(xcodebuild)`, `command(xcrun simctl)`, `command(swift test)`, and bare `command(.../scripts/pr-worktree.sh)`) from `~/.gemini/antigravity-cli/settings.json` so they no longer match.

```json
{
  "permissions": {
    "allow": [
      "command(gh pr view)",
      "command(gh pr diff)",
      "command(gh pr list)",
      "command(/Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-worktree.sh prepare)",
      "command(/Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-worktree.sh diff)",
      "command(/Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-worktree.sh cleanup)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-build.py list)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-build.py test)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-github.py read-reviews)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-github.py read-review-comments)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-github.py draft-create)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-github.py draft-replace)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-github.py comment)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/sidecars/pr-watcher/notify.py)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/sidecars/pr-watcher/watch_prs.py --mark-reviewed)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/sidecars/pr-watcher/watch_prs.py --heartbeat)",
      "read_file(/Users/YOUR_USER/Library/Caches/agy-pr-reviewer/worktrees)",
      "write_file(/Users/YOUR_USER/Library/Caches/agy-pr-reviewer/reviews)"
    ],
    "deny": [
      "write_file(/Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer)",
      "write_file(/Users/YOUR_USER/.config/swift-pr-reviewer)",
      "write_file(/Users/YOUR_USER/.local/state/swift-pr-reviewer)",
      "write_file(/Users/YOUR_USER/Library/Caches/agy-pr-reviewer/worktrees)",
      "write_file(/Users/YOUR_USER/.gemini/antigravity-cli/settings.json)",
      "write_file(/Users/YOUR_USER/.gemini/config/config.json)",
      "command(python3 /Users/YOUR_USER/.gemini/config/plugins/swift-pr-reviewer/scripts/pr-config.py)",
      "mcp(swift-pr-reviewer_settings/*)"
    ]
  }
}
```

### Troubleshooting (Enterprise & macOS)

- **`HTTP 403` OAuth App restriction on org repos:** If Antigravity's built-in **GitHub** plugin is enabled, its `gh` wrapper takes precedence over `/opt/homebrew/bin/gh` and may hit organization OAuth App access restrictions (`Access request pending`). Disable **Plugins → Installed → GitHub** in Antigravity so `gh` uses your local `/opt/homebrew/bin/gh` (first-party `gh auth login` or a fine-grained PAT without `contents: write`), then open a new conversation.
- **Large PR diffs (>20,000 lines, `HTTP 406`):** `gh pr diff` hits GitHub's 20,000-line limit on very large PRs. Run `scripts/pr-worktree.sh diff <host> <owner/repo> <pr_number>` after `prepare` to generate `<CACHE_ROOT>/worktrees/<slug>-pr-<pr>.diff` locally (`cleanup` deletes it).
- **Microsoft Teams Workflows setup:** Create a Power Automate flow with trigger **When a Teams webhook request is received** (**Who can trigger the flow?** set to **`Anyone`**) and one action **Post card in a chat or channel** (*Post as:* `Flow bot`, *Post in:* `Chat with Flow bot`, *Recipient:* your email). Set the **Adaptive Card** field using the expression `triggerOutputs()?['body']?['attachments']?[0]?['content']` (wrap with `string(...)` if your connector expects string input).
- **Clicking a macOS notification opens Script Editor:** That happens when `terminal-notifier` isn't installed and `notify.py` falls back to `osascript` (macOS always routes `osascript` notification clicks to Script Editor). Install `brew install terminal-notifier` so clicks open the PR URL directly (`notify.py` checks `PATH`, `/opt/homebrew/bin`, and `/usr/local/bin` automatically), or uncheck **macOS** and use **Slack** / **Teams** only.

---

## Important Design Details & Enterprise Guardrails

1. **Why out-of-band notifications matter (GitHub self-mention quirk)**
   When posting with your own `gh` credentials, GitHub posts the comment **as you** and **suppresses notifications when you `@mention` yourself**. That's why this plugin always runs `notify.py` (macOS banner / Slack / Teams) on completion — both when issues are found **and** when a PR is clean and ready for your approval.
2. **Enforced review boundaries**
   `scripts/pr-github.py` validates `GITHUB_HOST` and `WATCHED_REPOS`, reads `REVIEW_MODE` from settings itself, stores draft baselines under `STATE_DIR/drafts`, requires payload files inside `CACHE_ROOT`, and accepts only pending drafts (`draft-create`, `draft-replace` with baseline match) or `COMMENT` reviews. Pair this with a fine-grained GitHub token without `contents: write` access as a second barrier.
3. **Build gating & local isolation**
   `scripts/pr-build.py` checks `GITHUB_HOST`, `WATCHED_REPOS`, `isCrossRepository`, `author`, worktree `HEAD`, and worktree cleanliness (including untracked and ignored files) before running `xcodebuild -list`, `xcodebuild test`, or `swift test` (with `--scratch-path` under per-PR `DerivedData`). Cross-repository PRs from unlisted authors receive a diff-only review. Note that builds for **trusted** PRs still run with the current macOS user's account access; for stronger isolation, run the reviewer under a dedicated macOS user account or VM.
4. **Encoded PR metadata & clean command arguments**
   Watcher prompts encode PR metadata as ASCII JSON inside `<pr_metadata>` with `<`, `>`, and `&` escaped and control characters stripped. The agent fetches diffs directly via `gh pr diff`, and helper scripts receive only validated host, repo, PR number, and commit SHA values (`pr-worktree.sh` and `notify.py` look up branch names, titles, and URLs themselves).
5. **Zero branch disruption & per-PR DerivedData**
   `scripts/pr-worktree.sh` keeps bare mirrors under `STATE_DIR/bare` (outside agent file grants) and checks out PRs with `git worktree add --detach` inside `~/Library/Caches/agy-pr-reviewer/worktrees/`. A per-repo lock keeps parallel reviews of the same repo from colliding on the mirror. Per-PR `DerivedData`, worktrees, and `.xcresult` bundles are removed during cleanup.
6. **Stale-safe multi-PR locking & HEAD SHA deduplication**
   `state.json` stores `{ "owner/repo#42": { "head_sha": "...", "status": "...", "attempts": 1 } }` so each commit is tracked cleanly, while `review.lock` tracks `owner` and `active_prs` so concurrent App reviews do not unlock each other early (default 120-minute TTL, scaling above `REVIEW_TIMEOUT_MINUTES`).

---

## Quick Smoke Tests

```bash
# Preview which PRs would trigger a review (zero tokens, no side effects)
python3 ~/.gemini/config/plugins/swift-pr-reviewer/sidecars/pr-watcher/watch_prs.py \
  --repos "owner/repo" --dry-run

# Test macOS / Slack / Teams notification formatting (use a repo from your WATCHED_REPOS)
python3 ~/.gemini/config/plugins/swift-pr-reviewer/sidecars/pr-watcher/notify.py \
  --status clean --repo "owner/repo" --pr 42 --title "Fix SwiftData migration" \
  --url "https://github.com/owner/repo/pull/42" \
  --summary "All 48 unit tests passed. Ready for manual review." --dry-run
```

## Uninstall

```bash
./scripts/uninstall.sh                # Keeps cache, state, logs, and config.env
./scripts/uninstall.sh --purge-cache  # Removes plugin, launchd agent, cache, state, sidecar data, logs, and config.env
```

---

## Repository Structure

```text
antigravity-swift-pr-reviewer/
├── plugin.json                                     # Antigravity plugin manifest ($schema, logo, suggestedPrompts)
├── mcp_config.json                                 # Local stdio MCP App registration (settings panel)
├── assets/logo.svg                                 # 1:1 Marketplace icon (light & dark theme safe)
├── CHANGELOG.md                                    # Release notes (Keep a Changelog)
├── SECURITY.md                                     # Security policy & reporting instructions
├── rules/AGENTS.md                                 # Principal Engineer tone & hard guardrails
├── agents/swift-pr-reviewer.md                     # Custom reviewer agent
├── skills/
│   ├── swift-pr-review/
│   │   ├── SKILL.md                                # End-to-end PR review workflow
│   │   └── references/
│   │       ├── comment-style-guide.md              # Severity prefixes & feedback templates
│   │       └── review-checklist.md                 # Swift 6 / Concurrency / SwiftUI / SwiftData checklist
│   └── swift-pr-config/
│       └── SKILL.md                                # Live settings chat skill (/swift-pr-config)
├── sidecars/pr-watcher/
│   ├── sidecar.json                                # Hourly cron, UI arguments (string_arg), scoped permissions
│   ├── validators.py                               # Shared validators, JSON metadata encoder, trust check
│   ├── watch_prs.py                                # Zero-token gh poller, lockfile, timeouts, callback check
│   └── notify.py                                   # macOS / Slack / Teams notifier
├── launchd/com.sahinraj.swift-pr-reviewer.plist.template
├── scripts/
│   ├── pr-worktree.sh                              # Isolated bare mirror, detached worktree, local diff & cleanup
│   ├── pr-build.py                                 # Trust-gated build/test runner (iPad/iPhone sim, per-PR DerivedData)
│   ├── pr-github.py                                # Mode-enforced GitHub review helper
│   ├── pr-config.py                                # Validated config.env / state.json helper (interactive only)
│   ├── pr-config-mcp.py                            # Stdio MCP App server for PR Reviewer Settings
│   ├── pr-config-ui.html                           # Self-contained MCP App settings UI panel
│   ├── plugin_update.py                            # Release list and installer for the panel's Update button
│   ├── sync-swift-master-skills.sh                 # Syncs all 9 skills from ios-swift-master-copilot (pinned SHA)
│   ├── run-headless.sh                             # Headless runner for launchd
│   └── uninstall.sh
├── tests/                                          # Unit tests, installer tests & manifest validator
├── docs/                                           # GitHub Pages site + bootstrap install.sh
└── install.sh                                      # Atomic one-command macOS installer
```

---

## Local Development & Testing

```bash
python3 tests/validate_repo.py
python3 -m unittest discover -s tests -v
bash -n install.sh docs/install.sh scripts/*.sh
```

## Related Projects
- [ios-swift-master-copilot](https://github.com/sahinraj/ios-swift-master-copilot) — Principal-level Swift 6.4, SwiftUI, and SwiftData skills
- [ios-agent-playbook](https://github.com/sahinraj/ios-agent-playbook) — Planning, slicing, and verification playbook for AI coding agents doing iOS work

## License

MIT © [Sahin Nisar Raj](https://github.com/sahinraj)
