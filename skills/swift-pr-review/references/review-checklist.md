# iOS & Swift Principal PR Review Checklist

Focus your attention on high-impact areas relevant to the changed files. Skip sections that don't apply to the diff.

## 1. Correctness & Functionality
- Does the change match the PR description and handle empty, nil, error, offline, and retry states?
- Are force-unwraps (`!`), `try!`, or unchecked array subscripts introduced in production paths?
- Are integer/date/locale/timezone calculations safe across DST boundaries and non-US locales?
- Are user-facing error paths surfaced gracefully instead of silently swallowed (`catch {}`)?

## 2. Swift Concurrency & Isolation
- Are `@MainActor` boundaries respected for UI state and UIKit/SwiftUI updates?
- Do captured closures in `Task {}`, `@Sendable`, or GCD blocks avoid unintended retain cycles or non-`Sendable` mutations?
- Is `Task.isCancelled` / cooperative cancellation handled for long-running work and `.task` modifiers?
- Are `actor` re-entrancy assumptions valid (state re-checked after `await`)?
- Are legacy `DispatchQueue` / completion handlers bridged cleanly with `withChecked(Throwing)Continuation` (resumed **exactly once** on every path)?

## 3. SwiftUI State, Identity & Performance
- Is `@Observable` used cleanly (with `@State` for ownership, not `@StateObject` mixed inconsistently)?
- Are `ForEach` / `List` items given stable `Identifiable` IDs (not array indices or `UUID()` generated inside `body`)?
- Is heavy parsing, formatting, or sorting kept out of `View.body`?
- Are `NavigationStack` / `sheet` / `alert` bindings driven cleanly without duplicate navigation state?

## 4. SwiftData & Persistence
- Do schema changes preserve backwards compatibility for existing stores (lightweight migration vs explicit `VersionedSchema` / `SchemaMigrationPlan`)?
- Are `@Attribute(.unique)` and relationships CloudKit-compatible if the app uses sync?
- Are writes saved safely and not performed unexpectedly on the wrong `ModelContext`?

## 5. Architecture & API Design
- Does the change follow existing repository conventions and module boundaries?
- Are new protocols/abstractions justified by multiple conformances or test seams (not speculative boilerplate)?
- Are public APIs documented concisely where behavior or thread-safety isn't obvious?

## 6. Security, Privacy & Enterprise Readiness
- No hardcoded API keys, tokens, credentials, internal URLs, or PII in logs (`Logger` privacy annotations used: `.private` vs `.public`).
- Tokens/secrets stored in Keychain, never `UserDefaults` or plaintext files.
- Network calls validate TLS properly and avoid leaking sensitive headers on redirects.

## 7. Accessibility & Localization
- Interactive custom views provide meaningful `accessibilityLabel`, traits, and minimum touch target size.
- Text scales cleanly with Dynamic Type (no brittle fixed heights clipping text).
- User-facing strings use `String(localized:)` / String Catalogs where the repo localizes.

## 8. Unit Tests & Verification
- Is new branching logic and bug-fix behavior covered by focused unit tests (Swift Testing `@Test` or `XCTest`)?
- Do tests assert meaningful outcomes (not just "didn't crash")?
- Are async tests deterministic (avoid `Task.sleep` timing flakiness where possible)?

## 9. Docs, Plans, Specs & ADRs
- Do changed `.md` files, design docs, PRDs, plans, ADRs, and comments match the actual code in the PR (symbol names, file paths, flags, API behavior, error states)?
- Are there contradictory claims, missing migration/rollout steps, broken relative links, or acceptance criteria marked done when the implementation omits them?
- For planning/spec-only PRs, are edge cases, risks, dependencies, testing strategy, and rollback/open questions clear and actionable?

## 10. Build Config, CI, Scripts & Submodules
- Do `Package.swift`, `*.xcodeproj`, `*.xcworkspace`, entitlements, and plists include the right targets, dependency constraints, and safe defaults?
- Are CI workflow and script changes safe, deterministic, and properly error-checked?
- For `.gitmodules` or submodule pointer updates (`mode 160000`), does the bumped ref align with the PR description, avoid unsafe/local URLs, and pass build/tests against the updated submodule commit?
