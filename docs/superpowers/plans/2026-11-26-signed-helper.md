# Signed Helper Implementation Plan

> Execute natively in this existing worktree using test-driven development and final verification.

**Goal:** Replace the shared Python Accessibility grant with a signed native app exposing only validated same-chat recovery.
**Architecture:** Swift core + AppKit helper server; private local socket; Python client and lifecycle commands. Preserve existing queue and account coordinator.
**Spec:** ../specs/2026-11-26-signed-helper-design.md

## Tasks

1. Write failing Swift tests for exact protocol keys/UUIDs, valid/changed/cancelled/nonquota source turns, button matching and durable duplicate intents. Implement core in `native/helper/Sources/HelperCore`; run `swift test --package-path native/helper`.
2. Implement signed-app executable: own launchd lifetime, private bounded socket, peer-UID checks, fixed Conductor validation and constrained native Retry. Build with hardened runtime using `scripts/build-helper.py`; verify signature and app metadata.
3. Write failing Python tests for client requests, missing helper, forbidden handoffs and helper permission status. Implement `native_helper.py`, route normal recovery through it, remove low-level Python UI runtime, add helper lifecycle commands and build/installation documentation. Run full Python and Swift suites.
4. Build/install signed helper and updated wheel, preserve current queue, check non-mutating status from actual launchd processes. Request the helper's permission prompt only. Check tests/lint/build and review the permission boundary. Commit; report any unverified live interaction or signing/distribution limitations.

## Review focus

Strict protocol must reject arbitrary actions/paths/text; signed process must own permission independently of Python; stale user turns must never click; uncertain dispatch must survive restart; no silent fallback to shared-interpreter Accessibility. Local same-user callers remain able to request the narrowly allowed operation.

## Execution evidence

Implemented natively and installed on November 26. 68 Python tests and 4 Swift tests pass. Ruff lint/format, wheel/sdist build, twine metadata validation and codesign verification pass. The helper was certificate-signed using the personal Apple Development identity with hardened runtime and no exception entitlements; the corporate Developer ID identity was not used. It is a local arm64 app, not a notarized distribution.

The installed app runs under its own LaunchAgent. Actual IPC status reports `accessibility_trusted: true`; the Python monitor reports `Native helper Accessibility: allowed`. Live negative probes reject unknown commands and extra script fields. The installed Python environment no longer contains PyObjC UI-control dependencies. No Python UI fallback remains.

A native Retry click has not been verified live. Two older queued failures are in attention because the Claude login changed externally; this migration preserves those rows and does not force a replay. Independent reviewer dispatch has not completed; do not treat this implementation as security-audited.

Implementation choices: source checks use the fixed local Conductor database, the target's current Apple signing team is pinned, valid cached account readings retain the existing five-minute bound, and optional model/provider handoffs are explicitly unavailable in the native helper. Same-user clients can request the constrained operation; the private socket does not isolate hostile programs running as the same user.
