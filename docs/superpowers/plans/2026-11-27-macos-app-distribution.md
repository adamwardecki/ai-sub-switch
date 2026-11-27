# Self-contained macOS App Implementation Plan

> **Superseded draft — do not execute.** The revised design adds a standalone core, separate provider/host contracts, capability-gated cross-provider continuation, Sparkle, macOS 15 and per-architecture DMGs. The tasks below retain the earlier scope and must be rewritten after approval of the revised design.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, or superpowers:subagent-driven-development if delegation is selected. Steps use checkbox syntax for tracking.

**Goal:** Distribute one signed, notarized macOS app that includes its runtime, setup interface and recovery helper.

**Architecture:** A Swift menu bar app owns the existing recovery engine, frozen with Python and its dependencies, and an embedded Swift Accessibility helper. The main app registers for login startup and provides structured onboarding and lifecycle controls.

**Tech Stack:** SwiftUI/AppKit, ServiceManagement, Swift 5.9-compatible source, Python 3.12, locked claude-swap 1.2.0, PyInstaller, Developer ID, notarytool, GitHub Actions.

**Spec:** [macOS app distribution design](../specs/2026-11-27-macos-app-distribution-design.md).

**Status:** Proposed build plan; no product implementation has begun. Native onboarding and menu bar controls are confirmed user requirements. Apple Silicon first and manual updates remain planning defaults. Complete the packaging/permission feasibility gate before investing in UI work.

## Global constraints

- macOS 13 minimum; advertise only tested architectures, initially arm64.
- No end-user Python, uv, Xcode, signing certificate, sudo or separate helper installation.
- Preserve claude-swap 1.2.0 and existing recovery safety semantics.
- Preserve existing config, state, baseline, pause preference, credentials and helper intent ledger.
- Production app identifier `com.ai-sub-switch.app`; helper identifier `com.ai-sub-switch.helper`.
- Default Claude profile only for v1, with explicit acknowledgment and no silent fallback from nondefault profiles.
- No automatic updater, provider expansion, OAuth replacement, or Swift rewrite of recovery.
- All mutable state stays outside the signed bundle. No credentials in JSON replies or logs.

## Review focus

- Frozen mode must run with no developer PATH or checkout present, including backend subprocesses (Tasks 1–2).
- Finder and login launches must select the same profile as enrollment; ambiguity leaves recovery paused (Tasks 3–4).
- Legacy processes, duplicate launches and parent crashes must never create simultaneous recovery engines (Task 4).
- Nested helper permission attribution and revoked permission must be tested on the shipped bundle (Tasks 1, 5, 7).
- Interrupted updates/migration must retain uncertain attempts and cannot replay a Retry (Tasks 4, 7).

## Task 1: Prove frozen runtime and permission feasibility

**Files:** Create `packaging/engine.spec`, `packaging/engine_entry.py`, `scripts/build-app.py`, `docs/app-build.md`; extend `scripts/build-helper.py` to accept version/build/architecture inputs. Record experiment evidence under `.context/app-packaging/` without credentials.

**Interfaces:** A frozen executable supporting `engine cli ...` and `engine backend ...`; builder invocation `uv run python scripts/build-app.py --arch arm64 --version VERSION --build BUILD --identity IDENTITY --output PATH`. Contributor mode uses a separate `--development` flag and must never be mistaken for a distributable build.

- [ ] Create a minimal frozen entry point dispatching to `ai_sub_switch.cli.main` and `claude_swap.cli.main`; bundle default config, backend metadata, TLS roots and native dependencies. Pin the selected PyInstaller version in the build dependency group and lockfile.
- [ ] Add a temporary native host that launches the embedded helper and frozen engine from the intended nested bundle layout. Use one stable installed path, with no runtime extraction. This host is a feasibility harness, not production onboarding.
- [ ] Build on arm64 with a Python/toolchain compatible with the macOS 13 floor. Audit Mach-O architectures, deployment targets and dynamic-library paths; reject references to Homebrew, the checkout or build venv.
- [ ] Run frozen `cli --help`, config initialization/validation, read-only status, and backend listing against synthetic HOME with PATH limited to system tools. Exercise backend identity reads and required TLS imports without real credentials.
- [ ] Sign the entire experimental bundle inside out, notarize and test a downloaded copy on a separate Mac. Verify Keychain behavior and actual Accessibility attribution, including revoke/regrant and a same-identity rebuild. Do not substitute ad-hoc signatures for this evidence.
- [ ] Record the exact working bundle layout, dependency hooks, required entitlements (default none), permission holder and launch mechanism in `docs/app-build.md`. Stop the implementation if freezing, notarization or the intended narrow permission design fails; revise this design with the evidence.

**Acceptance:** A copied, read-only bundle runs the engine/backend and signed helper without Python/uv/Xcode on the target machine; no unresolved code-loading or permission-attribution assumptions remain. Commit the build harness and instructions after this gate passes.

## Task 2: Introduce explicit source and bundled runtime paths

**Files:** Create `src/ai_sub_switch/runtime.py`, `tests/test_runtime.py`; modify `providers.py`, `cli.py`, `native_helper.py`, `packaging/engine_entry.py`, `tests/test_local_identity.py`, `tests/test_native_helper.py`.

**Interfaces:** `RuntimePaths` holds engine command prefix, backend command prefix, helper app path and bundled/source mode. `runtime_paths() -> RuntimePaths`; `engine_command(args: list[str]) -> list[str]`. `Cswap` accepts an argv prefix plus explicit `bundled: bool`; keep source CLI executable overrides working.

- [ ] Add failing tests for frozen self-dispatch, paths with spaces, missing embedded backend, empty PATH and malicious external `cswap`. Assert frozen mode never launches `sys.executable -m ...` and never falls back to PATH. Test that bundled identity reads still use `_local_identity()`.
- [ ] Implement bundle-derived paths and explicit backend selection. Update every `Cswap` call site, enrollment invocation and service command construction. Resolve package resources in frozen and source mode.
- [ ] Teach the helper client to verify the bundled helper path, expected publisher and identifier, while preserving socket peer verification and source-mode installation behavior. Do not load a mutable legacy requirement manifest as production publisher authority.
- [ ] Run `uv run --locked pytest -q tests/test_runtime.py tests/test_local_identity.py tests/test_native_helper.py tests/test_service.py`; repeat frozen no-PATH smoke checks. Commit when both source and bundle paths pass.

## Task 3: Build a structured app API and safe enrollment adapter

**Files:** Create `src/ai_sub_switch/app_api.py`, `src/ai_sub_switch/enrollment.py`, `tests/test_app_api.py`, `tests/test_enrollment.py`; modify `setup.py`, `providers.py`, `packaging/engine_entry.py`.

**Interfaces:** `engine app-api` accepts one UTF-8 JSON request on stdin, at most 64 KiB, and returns one reply. Envelope: `{version: 1, id: string, command: string, args: object}`. Reply: `{version: 1, id: string, ok: bool, data: object|null, error: {code: string, message: string}|null}`. Commands: `status`, `diagnostics`, `accounts.list`, `accounts.import`, `enrollment.preview`, `enrollment.confirm`, `pause`, `resume`, `config.validate`.

- [ ] Add failing protocol tests for invalid/oversized input, unknown commands, unsupported versions and secret redaction. Define stable errors including `login_required`, `identity_changed`, `profile_unsupported`, `account_conflict`, `backend_failed`, `busy` and `invalid_request`. stdout must contain only the reply; sanitize stderr too.
- [ ] Implement allowlisted dispatch over reusable application functions, without parsing human CLI output. Bound calls to 30 seconds; the Swift client has a longer cancellation deadline and shows a retryable error instead of hanging.
- [ ] Implement enrollment preview of email/organization and confirmation with an expected identity. Revalidate under the same operation lock as switching, pause recovery safely, and call the pinned backend's noninteractive default-slot adapter. Never set blanket overwrite confirmation or accept arbitrary backend command strings from the app API.
- [ ] Test identity changes between preview and confirm, existing-account refresh, conflicting alias, missing/locked Keychain, backend fallback, no available stdin, and concurrent recovery. Preserve the previous pause preference on all outcomes and reconcile any partial backend write before allowing another capture.
- [ ] Add explicit default-profile validation and saved setup acknowledgment. Test rejection of nondefault shell variables/provenance and an unreconciled active identity. Display storage/fallback disclosure before capture; document cleanup rather than adding bulk deletion.
- [ ] Run `uv run --locked pytest -q tests/test_app_api.py tests/test_enrollment.py tests/test_setup.py tests/test_local_identity.py`; repeat against the frozen engine and commit.

## Task 4: Implement native process ownership and legacy migration

**Files:** Create `native/app/Package.swift`, `native/app/Sources/AppCore/EngineClient.swift`, `RuntimeSupervisor.swift`, `LoginStartup.swift`, `LegacyMigration.swift`, and `native/app/Tests/AppCoreTests/`. Modify `cli.py`, `service.py`, and helper `main.swift` only where lifecycle support is needed.

**Interfaces:** `EngineClient.request(command: String, arguments: [String: JSONValue]) async throws -> AppReply` defines matching Codable envelope types and enforces response bounds. `RuntimeSupervisor.start()`, `stop()` and published health own child processes. `LoginStartup.setEnabled(_:)` wraps `SMAppService.mainApp`. `LegacyMigration.inspect()` returns verified owned jobs; `migrate()` produces a persisted rollback record before mutation.

- [ ] Test readiness ordering, duplicate start, bounded restart policy (three in five minutes), hung child termination, and exit during an uncertain Retry. Implement async process I/O so a full stdout/stderr pipe cannot deadlock the UI.
- [ ] Implement validated bundle launch, controlled environment and parent-liveness handling in children. Retain monitor/helper locks. On stop, terminate monitor before helper; on parent crash, both workers cease work. Probe existing locks before starting, never kill by process name.
- [ ] Implement login-item registration/status and separate persistent recovery-enabled preference. Test denied/revoked login approval and login launch before setup completion. Closing a window does not stop the app; quitting does.
- [ ] Add migration tests using owned and unrelated plists. Require user initiation, back up exact owned plist content and settings, stop known legacy jobs, verify workers stopped, then enable app ownership. On failure, restore the previous integration where possible and clearly leave recovery stopped otherwise; never run both.
- [ ] Run `swift test --package-path native/app`, Python lifecycle tests and an integration harness that kills the native parent and confirms both children exit. Commit after migration and crash tests pass.

## Task 5: Build setup and everyday controls

**Files:** Create `native/app/Sources/SwitcherApp/SwitcherApp.swift`, `SetupView.swift`, `AccountsView.swift`, `StatusMenu.swift`, `SettingsView.swift`; add app-model tests under `native/app/Tests/AppCoreTests/` and bundle resources under `packaging/app/`.

**Interfaces:** A single main-actor app model consumes Tasks 3–4; views never read credentials or launch shell command strings. Setup states: installation needed, prerequisite check, profile acknowledgment, accounts, permission, recovery consent, ready/degraded.

- [ ] Add model tests for each setup transition, including cancellation, no subscriptions, failed enrollment, permission denial, unsupported Conductor and migration failure. Saving an account must not implicitly enable recovery.
- [ ] Implement first launch with installation guidance, Conductor compatibility checks, default-profile explanation and storage disclosure. List/import existing accounts; preview and save the current normal Claude login with a user-chosen label. Explain how to sign into the next account in Claude's normal flow.
- [ ] Implement permission guidance using the actual identity demonstrated in Task 1. Query live permission status; block recovery until prerequisites pass. Do not request broad Python permission or reset TCC automatically.
- [ ] Implement status/waiting reasons, pause/resume, account enable/order controls backed by validated config updates, launch-at-login toggle, diagnostics and Quit. Add structured API commands/tests for account enable/order updates here, preserving organization identities and concurrent-edit detection.
- [ ] Add remove-background-integration and manual update guidance. Diagnostics export excludes tokens, credential files and raw backend stderr; explain retained state/credentials and scoped cleanup.
- [ ] Run Swift model tests and manually walk fresh/existing-user setup in a built app. Verify no Terminal is needed for this app's setup, while external Claude sign-in remains outside it. Commit.

## Task 6: Assemble and publish the complete signed app

**Files:** Extend `scripts/build-app.py`, `scripts/build-helper.py`, `packaging/engine.spec`, `pyproject.toml`, `uv.lock`; create `scripts/verify-app.py`, `.github/workflows/release.yml`; modify `.github/workflows/ci.yml`, `docs/releasing.md`, `README.md`; include runtime/dependency license notices in app Resources.

**Interfaces:** One version/build input populates all component Info.plists and a release manifest containing commit, toolchain, architecture, backend/runtime versions and protocol versions. Verification rejects mixed build versions. Release output: `AI-Subscription-Switcher-VERSION-macos-arm64.zip`, `SHA256SUMS`, source archive and dependency/build manifest.

- [ ] Make assembly deterministic with respect to declared inputs, fail on missing resources, and sign every nested native artifact before its containing bundle. Verify production Team ID and identifiers. Never modify contents after final signing except Apple's ticket stapling.
- [ ] Add automated bundle checks for architecture/deployment floor, forbidden absolute paths, version consistency, runtime libraries/resources, signatures and no credentials/secrets. Verify package resources and dependency licenses are present.
- [ ] Keep PR builds free of signing secrets. Add a protected tag/manual release job with temporary keychain import, cleanup on failure, pinned actions and minimal permissions. Notarize the whole app, wait for acceptance, inspect failures, staple and validate, then ZIP with symlink-preserving tooling. Compute hashes of final bytes.
- [ ] Create a draft release only after automated verification; require the Task 7 acceptance record before publication. PyPI is no longer an installation prerequisite. Do not expose certificate private keys or notarization credentials in build output.
- [ ] Update README with download, install, open, enroll, authorize, enable, update and uninstall. Move source-wheel/helper-building instructions to contributor docs. State architecture/OS and Conductor compatibility explicitly. Document credential fallback and scoped cleanup without deleting shared account directories.
- [ ] Run `uv run --locked pytest -q`, ruff checks/format checks, both Swift test suites and the release artifact verifier. Commit workflow/docs after a draft signed artifact passes verification.

## Task 7: Validate the actual shipped experience

**Files:** Create `docs/testing/macos-app-release.md`; record sanitized release evidence/checklist for the specific commit and artifact hash. Fix only demonstrated failures in their owning tasks.

- [ ] Download the release ZIP through a browser onto a clean Mac without Python/uv/Xcode or prior app permissions. Keep quarantine. Install under both supported locations, including a username/path with spaces. Check launch under the minimum advertised OS and target architecture.
- [ ] Verify Gatekeeper assessment, stapled ticket and nested signatures. Walk setup with no enrolled accounts, existing shared accounts, a rejected nondefault profile, Keychain denial and revoked Accessibility. Verify useful recovery instructions and no credential leakage.
- [ ] Test login-item enable/disable/denial, logout/login, lock/unlock, closing setup, pause/resume, Quit, child crash, parent crash and duplicate launch. Confirm workers are absent after Quit/crash and remain singleton after restart.
- [ ] Exercise migration from existing CLI/helper install. Inject interruption after stopping legacy jobs and before new startup; recover without deleting state or shared accounts. Keep prior install usable until migration commits.
- [ ] Complete a real native Retry on a disposable quota-blocked Claude chat. Verify a Conductor receipt and same-turn duplicate prevention across restart; synthetic tests alone cannot satisfy this gate.
- [ ] Quit, replace with a same-publisher update and reopen. Confirm pause preference, baseline, account identities, queue and helper ledger persist; permission loss is handled explicitly. Test rollback with unchanged schema and safe refusal of unknown schemas.
- [ ] Remove background integration and delete the app. Verify no running workers and no login resurrection; retained credentials/state match documented paths. Finish the release record with pass/fail results and publish only after every required row passes.

## Completion criteria

A new user installs one verified app and can configure/recover without installing a language runtime or building anything. Maintainers have one documented release pipeline and a clean-Mac acceptance record for the actual archive. The source CLI remains a contributor tool; there is no separate end-user helper or Python release dependency.
