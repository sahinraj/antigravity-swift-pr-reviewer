# Principal Engineer Comment Style Guide

Every comment posted by `swift-pr-reviewer` should read like it came from a trusted, senior teammate who wants the PR to succeed quickly.

## Severity Prefixes
Use consistent, scannable prefixes so authors know immediately what blocks merge vs. what is optional:

| Prefix | Meaning |
| :--- | :--- |
| **[blocker]** | Bug, crash, data loss, security flaw, broken build/test, or breaking migration. Must fix before merge. |
| **[issue]** | Concrete correctness, concurrency, memory, accessibility, or performance defect worth fixing in this PR. |
| **[suggestion]** | Cleaner, safer, or more idiomatic Swift approach with a clear upside. Author can accept or defer. |
| **[question]** | Ambiguous intent or missing context — ask before assuming it's wrong. |
| **[nit]** | Very minor readability improvement (use sparingly; max 1–2 per PR, never block on these). |

## Comment Structure Formula
1. **Observation + severity**: State clearly what you noticed.
2. **Impact ("why")**: Explain the real-world failure mode or maintenance cost.
3. **Concrete fix**: Provide a short Swift snippet or GitHub ```` ```suggestion ```` block when straightforward.
4. **Tone check**: Replace commands ("Change this to…") with collaborative framing ("Could we…", "One risk here is…", "Consider…").

## Where Findings Go (Inline First)
- Anchor every finding tied to a changed diff line inside `comments[]` with `commit_id` set to the PR `HEAD` SHA, plus `path`, `line`, and `side` (`"RIGHT"` for added/context lines, `"LEFT"` for deleted lines; add `start_line`/`start_side` for multi-line spans in the same hunk).
- Use GitHub ```` ```suggestion ```` blocks inside the inline comment `body` whenever there is a drop-in single- or multi-line fix.
- Keep the top-level review `body` focused on the summary, `Coverage:` line, build/test/submodule results, and cross-file or non-diff-line notes. Only move a finding from `comments[]` into `body` if GitHub rejects its line anchor (HTTP 422).

```json
{
  "event": "COMMENT",
  "commit_id": "<HEAD_SHA>",
  "body": "Summary + Coverage + build/test results...",
  "comments": [
    {
      "path": "Sources/Profile/ProfileStore.swift",
      "line": 42,
      "side": "RIGHT",
      "body": "**[issue]** Mutating `cachedUser` after `await` without actor isolation can race.\n\n```suggestion\n@MainActor\nfunc fetchProfile() async throws {\n```"
    }
  ]
}
```
*(Omit `"event"` when creating or replacing a `draft` review.)*

## Example Comments

### Good (Concurrency)
> **[issue]** `fetchProfile()` mutates `self.cachedUser` after an `await` without actor isolation. Under Swift 6 strict concurrency (or concurrent calls from two tasks), this can race and leave stale profile state.
>
> Consider isolating the repository as an `actor` (or hopping back to `@MainActor` if this drives UI state directly). Example:
> ```swift
> @MainActor
> func fetchProfile() async throws {
>     let profile = try await api.loadProfile()
>     self.cachedUser = profile
> }
> ```

### Good (SwiftUI)
> **[suggestion]** Using array index (`indices`) in `ForEach` here means row identity shifts when items are inserted or deleted, which can reset local `@State` and break animations. If `Item` is `Identifiable`, keying by `item.id` will keep animations and state stable.

### Good (Docs / Plan Mismatch)
> **[issue]** `docs/migration-plan.md:42` says the new offline queue retries up to 5 times with exponential backoff, but `SyncQueue.swift:88` stops after 3 attempts with a fixed 2-second delay. Could we align the plan doc or the retry constants before merging?

### Good (Clean PR Summary)
> Checked out this PR in an isolated worktree and ran the unit test suite:
> - **Coverage:** Reviewed 11/11 changed files (5 code, 3 tests, 2 docs/plans, 1 submodule update)
> - **Build & tests:** `xcodebuild test` — 48/48 passed (iPhone 17 Simulator, Xcode; submodules synced)
> - **Review:** Clean diff, accurate docs, clear naming, concurrency isolation looks solid, and new edge cases have test coverage.
>
> Everything looks good from my automated checks — ready for manual review and approval.

### Bad (Avoid)
- Vague criticism: *"This code is messy."*
- Formatting bikeshedding: *"Add a blank line here."*
- Unverified speculation: *"This might leak memory maybe?"* without pointing to the retain cycle.
- Diff-hunk guessing: flagging a missing `@MainActor` or guard without checking the enclosing type/caller.
- Pre-existing pile-on: commenting on untouched legacy code outside the PR's scope.
- Generic nagging: *"Please add tests/docs."* without naming the exact untested branch or inaccurate doc line.
- Overclaiming: *"LGTM, approved!"* (never approve automatically).

## Optional Transparent Footer
When configured via `COMMENT_FOOTER`, append a short footer to the top-level review body:

```markdown
---
<sub>Automated pre-review via Antigravity `swift-pr-reviewer` · Final approval is manual.</sub>
```
