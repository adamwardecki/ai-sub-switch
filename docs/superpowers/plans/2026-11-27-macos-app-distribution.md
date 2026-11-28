# Standalone Cross-Provider Switcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development if delegation is selected, or superpowers:executing-plans for inline execution. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a standalone macOS subscription manager that automatically continues exhausted Claude work with an eligible provider when the connected host supports a verifiable handoff.

**Architecture:** A Swift menu bar app owns a frozen Python engine and an optional embedded Swift Accessibility helper. The engine coordinates independent provider backends and capability-based host integrations; Conductor is the first host, Claude/cswap the first rotating backend, and an existing Codex subscription the first cross-provider destination. Native host receipts and durable intents prevent automatic duplicate submission after uncertain outcomes.

**Tech Stack:** Python 3.12, pinned claude-swap 1.2.0, SQLite, SwiftUI/AppKit, ServiceManagement, PyInstaller, Sparkle 2, Developer ID, notarytool, GitHub Actions. Pin exact packaging/updater versions after feasibility checks against official documentation; do not infer current APIs from this plan.

**Spec:** [Standalone switcher and macOS distribution design](../specs/2026-11-27-macos-app-distribution-design.md).

**Status:** Ready for implementation review; replaces the earlier seven-task packaging-only plan. The user's request to write this plan approves proceeding from the revised design. No implementation or live handoff validation is claimed here.

## Global Constraints

- macOS 15 minimum, including helper Package.swift. Separate arm64 and x86_64 DMGs. Intel copy: “beta, live recovery not verified on Intel”.
- arm64 live recovery and signed Sparkle update acceptance on macOS 15 and 26; Intel-runner freeze/launch/API/signature smoke coverage.
- App `com.ai-sub-switch.app`; helper `com.ai-sub-switch.helper`. No end-user Python, uv, Xcode, signing certificate or separate helper download.
- Default Claude profile only; Conductor profile acknowledgment applies only when enabling that integration. Standalone operation requires neither Conductor nor Accessibility permission.
- v1 providers: rotating Claude accounts via cswap, one existing authenticated Codex destination. No Codex rotation or Codex-origin automatic recovery; no paid API-key fallback.
- Conductor is the only shipped host. VS Code/Cursor/CLI and Hermes remain design appendices; no push server, hook installer or dynamic plugin loader.
- Preserve source-turn, quota, identity, foreground/unlock, pause and duplicate-prevention protections. Filter destinations by host capability before applying user order.
- One cross-host mutation/recovery lock, separate from the lifetime engine singleton lock; preserve config, baseline, pause preference, credentials, queue and helper ledger through migration, crash and update.
- Standalone auto-switch defaults off. Automatic cross-provider recovery requires saved consent covering the configured destination providers and transcript transfer.
- At most three submitted recovery attempts per originating turn in five minutes, including destination chats. Unknown quota is not capacity; unknown submission outcome is never permission to replay.
- All mutable state lives outside signed bundles. No secrets in app replies, receipts, logs, fixtures or diagnostics; do not rewrite OAuth or claim backend base64 storage is encryption.
- Sparkle per-architecture feeds and EdDSA keys; installs wait for the engine maintenance gate. Uncertain intents block updates. Manual rollback must respect schema compatibility.

## Review Focus

- A Codex CLI reports a valid account but Conductor uses a different profile: destination is ineligible, not silently relabeled (Tasks 1, 5).
- A crash occurs after native chat creation or Send but before acknowledgment: reconcile the original intent without creating another chat (Tasks 1, 4, 8).
- An earlier fallback has no supported model/transition but a later one does: skip the earlier candidate and select the later one (Task 6).
- Finder strips shell configuration, or Conductor/Accessibility is absent: standalone features remain available and integration-specific ambiguity is explicit (Tasks 5, 9–11).
- An update, enrollment or second host races a recovery operation: one mutation owner wins, and durable uncertain state survives (Tasks 4, 7, 10, 12).

## File Map and Dependency Order

Existing responsibilities: `providers.py` contains Cswap/Codex; `recovery.py` combines Queue and Conductor; `coordinator.py` implements Claude-centered orchestration; `rules.py` selects accounts/models; `config.py`, `setup.py`, `cli.py` expose config and lifecycle; `native_helper.py` wraps signed-helper IPC. Preserve compatibility exports during extraction so existing tests and source CLI keep working.

New responsibilities:

| Path | Responsibility |
| --- | --- |
| `src/ai_sub_switch/contracts.py` | Typed provider/host contracts and recovery records |
| `src/ai_sub_switch/backends/{__init__,claude,codex}.py` | Provider registry, pinned backend adapters and verified identity/quota |
| `src/ai_sub_switch/adapters/{__init__,conductor}.py` | Host registry and Conductor observation/binding/receipts |
| `src/ai_sub_switch/{queue,migrations,operations}.py` | Versioned persistence, migration and cross-process mutation ownership |
| `src/ai_sub_switch/{runtime,app_api,enrollment}.py` | Bundle paths, framed engine commands and safe account capture |
| `native/helper/Sources/HelperCore/Continuation.swift` | Narrow continuation validation and intent state |
| `native/app/Sources/AppCore/` | Typed engine client, supervisor, login/migration, app model and updater |
| `native/app/Sources/SwitcherApp/` | Native setup, account/settings views and status menu |
| `packaging/{engine.spec,engine_entry.py,app/}` | Frozen engine and bundle metadata/resources |
| `scripts/{build-app,verify-app,build-release}.py` | Build, verification and final DMG/appcast pipeline |

Use one integrated plan because persistence/receipts, engine ownership and update safety share interfaces. Checkpoints are independently testable: core/source CLI (Tasks 3–7), native recovery (8), self-contained app (9–11), signed distribution (12–14). Execute in numbered order. Tasks 1–2 are feasibility gates; failure revises the design rather than silently dropping cross-provider recovery. Do not create another worktree or rename the current branch. Preserve the existing unrelated edit to `tests/test_background.py`; baseline it before implementation and stage only owned changes.

## Task 1: Prove native continuation and destination binding

**Files:** Create `docs/feasibility/conductor-cross-provider.md`, sanitized `tests/fixtures/conductor/continuation/`, `tests/test_continuation_evidence.py`. Read `recovery.py`, `providers.py`, `native_helper.py`, `native/helper/Sources/RecoveryHelper/NativeUI.swift`. Exploratory captures go under `.context/continuation/`.

**Interfaces:** Evidence contract for later tasks: `RecoveryKey(host_instance, workspace_id, session_id, turn_id)`; `Binding(provider, account_id, scope_id, executable, profile, verified_at)`; `Receipt(intent_id, destination_session, workspace_id, source_turn, transcript_ref, model, sent_event_id)`. No credentials in these records. Task 3 defines their production types.

- [ ] Inspect the installed Conductor version, Accessibility tree and available host APIs read-only. Record the exact native new-chat retry steps, provider/model/effort choices, transcript behavior and how Conductor's Codex executable/profile is selected. Prefer a documented host API only if it preserves the required native continuation semantics.
- [ ] On a user-authorized disposable blocked chat, exercise the native flow, recording source turn, destination creation, selected model, attachment and sent event. This step submits work to another provider; do not run it against an ordinary user chat without authorization. If no fixture/signing/test account is available, record the prerequisite as unmet, never fabricate evidence.
- [x] Prove an identity read from the selected Codex runtime/profile matches the identity actually used by that host. The verified Conductor 0.100.0 managed Codex 0.169.0 route exposes a process for the exact unsent draft. The preflight matches that launch and its stable file-backed profile against the configured subscription. See [the live verification](../../feasibility/conductor-cross-provider.md#verified-destination-subscription-and-synthetic-continuation).
- [ ] Build sanitized fixtures for success, draft-only, wrong workspace/model/profile, and missing transcript. Implement `test_draft_is_not_sent_receipt` and `test_wrong_profile_is_not_bound`, asserting `receipt is None` and `binding_verified is False` respectively in a test-only evidence decoder.
- [ ] Demonstrate crash correlation at creation and submission boundaries. Specify the exact marker or host-native linkage later production code will use. If evidence is ambiguous, the only allowed result is attention without replay; record whether this still permits the successful native path to be verified.
- [ ] Run `uv run --locked pytest -q tests/test_continuation_evidence.py`; expected all fixtures pass. Commit the sanitized evidence/tests as `docs: prove Conductor continuation and credential binding`. Stop dependent work if successful handoff/identity cannot be verified.

## Task 2: Prove frozen bundle, signatures and permissions

**Files:** Create `packaging/engine.spec`, `packaging/engine_entry.py`, `scripts/build-app.py`, `docs/app-build.md`; modify `scripts/build-helper.py`, `native/helper/Package.swift`, `pyproject.toml`, `uv.lock`, `.github/workflows/ci.yml`.

**Interfaces:** `engine cli ARGS`, `engine backend claude ARGS`; `uv run python scripts/build-app.py --arch arm64|x86_64 --version VERSION --build BUILD --output PATH` with exactly one of `--development` or `--identity IDENTITY`. Build manifest records bundle layout, deployment floor, Python/backend/tool versions and permission holder.

- [ ] Establish baseline with `uv run --locked pytest -q` and `swift test --package-path native/helper`; record existing failures separately. Pin PyInstaller, freeze package resources/metadata/TLS roots and dispatch the two engine commands without copying a venv or relying on PATH.
- [ ] Build a minimal native hosting experiment using a non-extracting bundle and the existing helper; raise deployment floor to 15. Inspect all Mach-O architectures, library paths and deployment targets; reject build-machine/Homebrew references.
- [ ] Run read-only backend identity/list and CLI validation from a copied bundle, synthetic home, empty developer PATH and path containing spaces; expected no external Python/cswap resolution. Use a task-specific temporary-home variable, never repurpose shell HOME.
- [ ] Sign inside out and notarize a test bundle. On a separate Mac verify actual TCC attribution, Keychain behavior and revoke/regrant. Record the working launch/layout; if outer-app attribution violates the required boundary, investigate independent embedded-helper launch before continuing.
- [ ] Add x86_64 freeze/launch/API smoke on a verified Intel runner (assert `uname -m`), and arm64 smoke on its matching runner. Verify runner availability during implementation; an unavailable runner is an unmet release prerequisite, not simulated Intel coverage.
- [ ] Record evidence and commit as `build: establish frozen macOS bundle feasibility`. Expected gate: both architectures freeze/launch, signed arm64 bundle works without developer runtime, permission identity is known.

## Task 3: Extract provider and host contracts

**Files:** Create `contracts.py`, `backends/__init__.py`, `backends/claude.py`, `backends/codex.py`, `adapters/__init__.py`, `adapters/conductor.py` under `src/ai_sub_switch/`; modify `domain.py`, `providers.py`, `recovery.py`; create `tests/test_contracts.py`.

**Interfaces:** Use existing `Account`, `Availability`, `ModelChoice`, `BlockedTurn` types; extend blocked turns with `host_instance` and `origin_key`. Define Task 1 records plus `Capabilities(same_chat_retry: bool, transcript_handoff: bool)`, `Candidate(account: Account, model: ModelChoice, binding: Binding, action: Literal['retry','continue_new_chat'])`, `HostStatus(installed: bool, compatible: bool, reason: str)`, `PreparedAction(intent_id: str, destination_session: str|None)` and `RecoveryIntent(id: str, key: RecoveryKey, origin_key: RecoveryKey, candidate: Candidate)`.

`ProviderBackend`: `enrolled() -> tuple[Account, ...]`, `active(scope_id: str) -> str|None`, `usage(account: Account, binding: Binding) -> Availability`, `fresh_for(account: Account) -> timedelta`, `can_activate(account: Account) -> bool`, `activate(account: Account, binding: Binding) -> None`.

`HostAdapter`: `detect() -> HostStatus`, `observe(since: datetime) -> tuple[BlockedTurn, ...]`, `binding(account: Account) -> Binding|None`, `capabilities(turn: BlockedTurn) -> Capabilities`, `supports(turn: BlockedTurn, candidate: Candidate) -> bool`, `busy(scope_id: str) -> bool|None`, `revalidate(turn: BlockedTurn) -> bool`, `prepare(intent: RecoveryIntent) -> PreparedAction`, `submit(intent: RecoveryIntent, prepared: PreparedAction) -> None`, `reconcile(intent: RecoveryIntent) -> Receipt|None`. Unknown busy blocks shared-login activation. Registries map explicit built-in IDs to implementations; no dynamic imports from user config.

- [ ] Write `test_unknown_capability_is_unavailable` asserting both capability flags are false by default; `test_existing_provider_imports_remain_valid` verifies compatibility imports. Run `uv run --locked pytest -q tests/test_contracts.py` and confirm new-contract failures.
- [ ] Introduce the types/protocols and move implementations behind wrappers without enabling new live behavior. Preserve read-only Conductor DB access and existing source CLI call signatures through compatibility exports.
- [ ] Run `uv run --locked pytest -q tests/test_contracts.py tests/test_capacity.py tests/test_local_identity.py tests/test_recovery.py`; expected pass with existing retry behavior unchanged. Commit as `refactor: separate provider and host contracts`.

## Task 4: Version state and serialize operations

**Files:** Create `queue.py`, `migrations.py`, `operations.py` under `src/ai_sub_switch/`; modify `domain.py`, `config.py`, `recovery.py`, `examples/config.toml`, `setup.py`; create `tests/test_migrations.py`, `tests/test_operations.py`.

**Interfaces:** `migrate_state(config_path: Path, state_path: Path, legacy_host: str) -> None`; config schema 2 stores `adapters`, per-host bindings and consent; queue schema 2 keys by RecoveryKey and tracks origin, selected destination and intent. `OperationGate.acquire(kind: str)` returns a context manager; `begin_maintenance() -> str` returns a lease or raises `BusyError`; `end_maintenance(lease: str) -> None`. `Queue.create_intent(turn: BlockedTurn, candidate: Candidate) -> RecoveryIntent`; `Queue.reconcile_receipt(intent: RecoveryIntent, receipt: Receipt) -> bool`; `Queue.has_uncertain() -> bool`.

- [ ] Write migration tests using legacy pending/preparing/submitting/retrying/verified rows and colliding session IDs from two hosts. Assert preserved pause/baseline, unique host keys and untouched uncertain states. Write `test_two_processes_cannot_mutate_together` asserting maximum simultaneous owners equals 1. Run `uv run --locked pytest -q tests/test_migrations.py tests/test_operations.py`; expect failures before implementation.
- [ ] Implement backup plus journaled, restartable config/SQLite migration under the lock; SQLite transactions alone do not atomically replace TOML. Preserve source identity/order/mappings; ambiguous legacy host mapping leaves recovery paused. Record schema version before use and reject future versions. Coordinate helper-ledger migration in Task 8.
- [ ] Implement interprocess operation locking, separate lifetime engine ownership, and maintenance lease cleanup on owner death. Do not delete intents on lock release. Record intent before UI creation, and count submitted/uncertain submissions against the chain-wide three-per-five-minute budget; preparation failures cannot masquerade as successful submissions.
- [ ] Test interruption between each migration write, failed restore, unknown schema and update-gate acquisition during mutation or uncertainty. Run `uv run --locked pytest -q tests/test_migrations.py tests/test_operations.py tests/test_config.py tests/test_recovery.py`; expected pass. Commit as `feat: persist scoped recovery intents and operation ownership`.

## Task 5: Implement provider identity and quota binding

**Files:** Modify `backends/claude.py`, `backends/codex.py`, `adapters/conductor.py`, `providers.py`, `setup.py`; create `tests/test_bindings.py`; extend `tests/test_capacity.py`, `tests/test_local_identity.py`.

**Interfaces:** Implement Task 3 backend methods and `HostAdapter.binding`. `verify_binding(expected: Binding, observed: Binding) -> bool` in `contracts.py` compares provider/account/scope/executable/profile; timestamps record freshness but cannot establish identity alone. Standalone Claude scope is an explicit default-profile binding, independent of any host.

- [ ] Write `test_other_codex_profile_is_ineligible`, `test_stale_usage_is_unknown`, `test_codex_cannot_activate` and `test_standalone_without_conductor`, asserting false binding verification, unknown capacity, false activation support and available Claude listing respectively. Run `uv run --locked pytest -q tests/test_bindings.py`; expect failures.
- [ ] Wrap cswap identity, quota and activation with verified post-switch identity; retain five-minute Claude quota freshness. Bind the Codex probe to the exact executable/profile proven in Task 1, require matching subscription identity, and retain sixty-second freshness. Distinguish reauthentication, exhausted and unknown; exclude API-key accounts. No PATH guess substitutes for a missing host binding.
- [ ] Use backend-owned quota semantics/reset aggregation; validate numeric windows and timestamps. Keep provider-specific refresh logic out of the core. Do not refresh credentials merely to identify a destination.
- [ ] Run `uv run --locked pytest -q tests/test_bindings.py tests/test_capacity.py tests/test_local_identity.py`; expected pass, including mismatched organizations, missing identity, malformed quota and unsupported profiles. Commit as `feat: verify provider bindings before fallback`.

## Task 6: Select capability-compatible fallbacks

**Files:** Modify `rules.py`, `domain.py`, `config.py`; create `tests/test_capability_selection.py`; extend `tests/test_rules.py`.

**Interfaces:** `eligible_candidates(turn: BlockedTurn, config: Config, host: HostAdapter, providers: Mapping[str, ProviderBackend], now: datetime) -> tuple[Candidate, ...]`; `select_recovery(turn: BlockedTurn, candidates: tuple[Candidate, ...]) -> Candidate|None`. Diagnostics retain reasons per rejected candidate. Original-account recovery keeps priority when fresh post-failure capacity proves it usable; remaining candidates follow configured order.

- [ ] Write `test_skips_unsupported_first_fallback` with `[unsupported_codex, eligible_claude]`, asserting the Claude target is chosen; `test_retry_only_host_rejects_cross_provider` asserts no Codex candidate; `test_handoff_requires_mapping_and_consent` asserts none when either is missing. Run `uv run --locked pytest -q tests/test_capability_selection.py`; expect failures.
- [ ] Implement filtering before ranking: backend present, enabled account, verified binding, fresh capacity, explicit cross-provider model/effort mapping, allowed host transition and saved destination-provider consent. Use `supports()` for pair-specific limits beyond the two broad capability flags. Same-chat rotation also requires backend activation support.
- [ ] Preserve reset/wait reporting when no candidate qualifies; skip unmapped destinations instead of terminating selection early. Validate mapping changes against host choices; no hard-coded current model names in policy. Expanded provider consent requires explicit save, not an implicit config default.
- [ ] Run `uv run --locked pytest -q tests/test_capability_selection.py tests/test_rules.py tests/test_config.py`; expected pass for reordered targets, stale/future readings, unavailable host, recovered original and later eligible target. Commit as `feat: select fallbacks by host capability`.

## Task 7: Coordinate standalone and host recovery

**Files:** Modify `coordinator.py`, `cli.py`, `operations.py`, `queue.py`; create `tests/test_generic_coordinator.py`, `tests/test_standalone.py`; extend existing background/recheck tests without overwriting pre-existing edits.

**Interfaces:** `tick_hosts(hosts: Sequence[HostAdapter], providers: Mapping[str, ProviderBackend], config: Config, queue: Queue, gate: OperationGate, now: datetime) -> dict[str, str]`; `switch_account(account: Account, binding: Binding, providers: Mapping[str, ProviderBackend], gate: OperationGate) -> None`. One engine owns mutations. Source-mode CLI commands acquire the same operation lock and refuse mutations with an explicit app-owned status while the native app engine is running; read-only CLI status remains available. Native app mutations use the private stdin/stdout channel introduced in Task 9, avoiding an unspecified second command transport.

- [ ] Write fake-host tests for two hosts sharing one credential scope, a stale source, missing host, unknown busy and independent Codex handoff. Assert one activation at a time, no mutation after revalidation failure, no Conductor dependency for standalone, and no Claude activation for an independent Codex target. Run `uv run --locked pytest -q tests/test_generic_coordinator.py tests/test_standalone.py`; expect failures.
- [ ] Replace hard-coded Claude coordination with contract-based observation, selection, intent creation, preparation, submission and receipt reconciliation. Collect observations before mutation so one switch cannot relabel another failure. Recheck pause/source/binding immediately before submission; unknown outcomes stay durable and block replay.
- [ ] Add manual switching and opt-in exhaustion-only standalone auto-switch; preserve UI-independent status/quota. Shared-login operations inspect all enabled consumers and expose the unobservable external-turn limitation. In v1 a blocked Codex destination requires manual action; enforce chain-wide attempt budget for implemented transitions.
- [ ] Run `uv run --locked pytest -q tests/test_generic_coordinator.py tests/test_standalone.py tests/test_background.py tests/test_recheck.py tests/test_recovery.py`; expected pass for crash/restart reconciliation and prior recovery safety. Commit as `feat: coordinate standalone and host recovery`.

## Task 8: Implement constrained native Conductor handoff

**Files:** Create `native/helper/Sources/HelperCore/Continuation.swift`, `native/helper/Tests/HelperCoreTests/ContinuationTests.swift`, `tests/test_native_continuation.py`; modify helper `Core.swift`, `NativeUI.swift`, `main.swift`, `native_helper.py`, `adapters/conductor.py`.

**Interfaces:** Helper protocol 2 actions `conductor.retry`, `conductor.continue_new_chat`, `conductor.reconcile`; status/permission remain narrow lifecycle commands. Recovery requests carry intent ID, RecoveryKey, allowed destination model and binding reference, never arbitrary UI text/selectors. Responses map to PreparedAction/Receipt or stable blocked/uncertain errors. Keep existing protocol compatibility only where explicitly validated; refuse mismatched bundled components.

- [ ] Write Swift fixture tests for wrong source/workspace/model, missing transcript, user-edited dialog, draft-only receipt and duplicate intent; assert zero Send calls in invalid cases and one Send for repeated identical intent. Python tests assert unconfirmed submission is never retried automatically. Run `swift test --package-path native/helper` and `uv run --locked pytest -q tests/test_native_continuation.py`; confirm new cases fail before implementation.
- [ ] Implement Task 1's proven native action and correlation mechanism. Revalidate signature/version, unlocked foreground app, source turn and selected destination; verify transcript attachment and model/effort before Send. Cancel on user interference without replacing choices or destroying a draft.
- [ ] Version/migrate the helper ledger, preserving old retry uncertainty and cross-checking engine intent IDs. Persist intent before creation and submission; reconcile after every crash boundary against authoritative host evidence. Return attention if proof is insufficient; do not infer success solely from an attachment filename or visible dialog.
- [ ] Run `swift test --package-path native/helper` and `uv run --locked pytest -q tests/test_native_helper.py tests/test_native_continuation.py tests/test_generic_coordinator.py`; then authorized disposable arm64 live same-chat Retry and Claude-to-Codex continuation. Expected linked destination, sent receipt, unchanged workspace and no replay across restart. Commit as `feat: add verified Conductor cross-provider continuation`.

## Task 9: Expose bundled runtime and structured app API

**Files:** Create `runtime.py`, `app_api.py`, `enrollment.py`, `tests/test_runtime.py`, `tests/test_app_api.py`, `tests/test_enrollment.py`; modify `cli.py`, `setup.py`, `native_helper.py`, `packaging/engine_entry.py`.

**Interfaces:** `RuntimePaths(engine_argv: tuple[str,...], claude_argv: tuple[str,...], helper_app: Path, bundled: bool)`; `runtime_paths() -> RuntimePaths`. App mode runs one `engine app-server` child with newline-delimited UTF-8 JSON over owned stdin/stdout. Envelope `{version:1,id:string,command:string,args:object}`; reply `{version:1,id:string,ok:bool,data:object|null,error:{code:string,message:string}|null}`. Input cap 64 KiB per frame, output cap 1 MiB, operation timeout 30 seconds. Commands: `status`, `diagnostics`, `accounts.list/import/activate`, `quota.read`, `enrollment.preview/confirm`, `hosts.list/configure`, `policy.get/set`, `pause`, `resume`, `config.validate`, `maintenance.begin/end`.

- [ ] Test empty PATH, malicious sibling executable, spaced paths, oversized frames, unknown command/version, stdout contamination and secret redaction. Test a confirmed enrollment whose identity changed after preview; assert `identity_changed` and no capture. Run `uv run --locked pytest -q tests/test_runtime.py tests/test_app_api.py tests/test_enrollment.py`; expect new functionality failures.
- [ ] Implement explicit frozen dispatch and source-mode compatibility. Never invoke frozen `sys.executable -m` or fall back to external cswap. Validate embedded publisher/identifier and actual socket peer, not a mutable legacy manifest. Codex remains a verified external host runtime, not bundled implicitly. Resolve imported model mappings against the installed host; the model IDs in the existing example config are historical fixtures, not current recommendations.
- [ ] Implement one app engine handling scheduled observations and serialized commands under OperationGate. Long operations cannot prevent pause/status processing; mutations queue or return `busy`. Use bounded async I/O; disconnected UI cannot leave a mutation untracked. Stable errors include `invalid_request`, `busy`, `login_required`, `identity_changed`, `profile_unsupported`, `account_conflict`, `backend_failed`, `unsupported_host`, `uncertain`.
- [ ] Implement noninteractive cswap enrollment with expected identity, no blanket overwrite confirmation, storage disclosure recorded before capture and reconciliation of partial writes. Preserve prior pause preference. Policy writes include expected config revision and reject concurrent edits; host enablement stores default-profile acknowledgment separately from standalone settings.
- [ ] Run `uv run --locked pytest -q tests/test_runtime.py tests/test_app_api.py tests/test_enrollment.py tests/test_setup.py tests/test_service.py`, and frozen framed-API smoke. Expected one mutation owner, no secrets and source CLI compatibility. Commit as `feat: expose bundled engine API and safe enrollment`.

## Task 10: Own native lifecycle and migrate legacy services

**Files:** Create `native/app/Package.swift`, `native/app/Sources/AppCore/{EngineClient,RuntimeSupervisor,LoginStartup,LegacyMigration}.swift`, `native/app/Tests/AppCoreTests/LifecycleTests.swift`; modify `service.py`, `cli.py`, helper `main.swift`; create `tests/test_parent_liveness.py`.

**Interfaces:** `EngineClient.request(command: String, arguments: [String: JSONValue]) async throws -> AppReply` uses Task 9 frames and Codable types defined alongside it. `RuntimeSupervisor.start() async throws`, `stop() async`; `LoginStartup.setEnabled(_ enabled: Bool) throws`; `LegacyMigration.inspect() throws -> [OwnedJob]`, `migrate() async throws`, with OwnedJob storing verified label/path and exact rollback content.

- [ ] Test concurrent launches, full stdout/stderr pipes, unresponsive children, restart limit of three in five minutes and parent crash during uncertainty. Assert one engine, bounded shutdown and intact intent. Test unrelated launchd labels/paths are untouched. Run `swift test --package-path native/app` and `uv run --locked pytest -q tests/test_parent_liveness.py`; expect failures until lifecycle exists.
- [ ] Implement bundle-verified child launch with controlled environment, readiness and singleton ownership. Start helper only for enabled UI recovery; helper/permission failure degrades that host while standalone functions work. Stop engine before helper with bounded waits and child parent-liveness checks. Focus the existing app on duplicate launch.
- [ ] Implement optional SMAppService.mainApp login startup, separate recovery-enabled preference, denied approval status and safe startup before onboarding. Implement explicit migration of verified `com.ai-sub-switch.agent`/`com.ai-sub-switch.helper` jobs with backup, stop verification and rollback; never run legacy and app-owned engines together.
- [ ] Run `swift test --package-path native/app` and `uv run --locked pytest -q tests/test_parent_liveness.py tests/test_service.py`, then kill a built native parent and verify both workers stop. Commit as `feat: own app processes and legacy migration`.

## Task 11: Build standalone onboarding and everyday controls

**Files:** Create `native/app/Sources/AppCore/AppModel.swift`, `native/app/Sources/SwitcherApp/{SwitcherApp,SetupView,AccountsView,StatusMenu,SettingsView}.swift`, `native/app/Tests/AppCoreTests/AppModelTests.swift`, `packaging/app/Info.plist`, `packaging/app/Resources/`.

**Interfaces:** `@MainActor AppModel` consumes EngineClient and RuntimeSupervisor; state includes installation, accounts, enabled hosts, recovery status, policy revision and consent. Views never handle credential bytes or launch command strings. Setup supports a standalone-ready state independently of host permission/compatibility.

- [ ] Write model tests for Conductor absent, denied Accessibility, cancelled capture, unsupported profile, reordered fallback, unmapped model, migration failure and added destination requiring consent. Assert standalone-ready remains reachable and saving an account does not enable recovery. Run `swift test --package-path native/app`; expect new-model failures.
- [ ] Implement installation guidance for DMG/translocated/temporary launch, both Applications locations, normal external sign-in instructions, enrollment preview and storage disclosure. Display account identities/quota/reset times and manual switching. Do not collect provider passwords.
- [ ] Implement optional Conductor setup using proven permission identity, compatibility/binding status and profile acknowledgment. Add explicit fallback order/model/effort editing and automatic transcript-transfer consent. Standalone auto-switch stays off until enabled with shared-login explanation.
- [ ] Implement status/reasons, source-to-destination links, pause/resume, launch at login, diagnostics, background removal and Quit. Closing settings leaves the menu app running. Explain retained state/credentials and identity-scoped cleanup; exclude raw backend stderr from exports.
- [ ] Run model tests and a built-app walkthrough for fresh and existing users with/without Conductor. Expected no Terminal required for this product's setup, standalone usable without TCC, clear blocked handoff reasons. Commit as `feat: add standalone setup and recovery controls`.

## Task 12: Integrate Sparkle with an atomic maintenance gate

**Files:** Create `native/app/Sources/AppCore/UpdaterController.swift`, `native/app/Tests/AppCoreTests/UpdaterTests.swift`, `tests/test_maintenance.py`; modify `native/app/Package.swift`, app model/menu, `operations.py`, `app_api.py`, `packaging/app/Info.plist`, `docs/releasing.md`.

**Interfaces:** `UpdaterController.checkForUpdates()` and updater delegate callbacks use `maintenance.begin/end`. `maintenance.begin` returns `{lease:string}` only after recovery is quiescent; gate acquisition blocks new mutations atomically. Lease remains held through ordered shutdown/install or is explicitly released on cancellation; process exit releases live ownership but retains all durable uncertainty.

- [ ] Write `test_update_cannot_race_new_handoff` asserting one operation wins and the loser receives busy; `test_uncertain_blocks_update` asserts no lease; Swift tests assert user cancellation releases lease and no relaunch happens before engine/helper stop. Run `uv run --locked pytest -q tests/test_maintenance.py` and `swift test --package-path native/app`; expect new tests fail.
- [ ] Pin Sparkle 2 and implement the selected documented delegate flow. Bake distinct HTTPS SUFeedURL values and the public EdDSA key into each architecture's build. Disable system profiling, ask before automatic checks and add Check for Updates.
- [ ] Sign the required nested Sparkle components according to the selected framework layout; verify rather than assume which updater/service bundles ship. Maintenance waits for active work and blocks unresolved intents; permission loss remains actionable after update.
- [ ] Run `uv run --locked pytest -q tests/test_maintenance.py` and `swift test --package-path native/app`, followed by a signed local-feed rehearsal between two same-publisher builds. Expected correct architecture, postponed relaunch, preserved state and cancellation recovery. Commit as `feat: gate Sparkle updates on recovery quiescence`.

## Task 13: Produce signed DMGs and architecture-specific feeds

**Files:** Extend `scripts/build-app.py`, `scripts/build-helper.py`, `packaging/engine.spec`; create `scripts/verify-app.py`, `scripts/build-release.py`, `.github/workflows/release.yml`; modify `.github/workflows/ci.yml`, `docs/releasing.md`, `README.md`, `pyproject.toml`, `uv.lock`; include dependency licenses under app Resources.

**Interfaces:** `uv run python scripts/verify-app.py --app PATH --arch arm64|x86_64 --production` checks manifest, architectures/deployment floor, signatures/publisher, components/resources and forbidden build paths. `uv run python scripts/build-release.py --app PATH --arch ARCH --version VERSION --output PATH` emits `AI-Subscription-Switcher-VERSION-macos-ARCH.dmg`, checksums, build/dependency manifest and per-architecture appcast candidate. Release secrets come through protected environment/keychain, never command-line values.

- [ ] Add verifier fixtures/tests in `tests/test_release_verification.py` for mixed builds, wrong arch/feed, unsigned nested code, embedded build paths and missing licenses; assert each is rejected. Run `uv run --locked pytest -q tests/test_release_verification.py`; expect failures before verifier implementation.
- [ ] Assemble using one version/build input; enumerate/sign nested Python/native/Sparkle code inside out with hardened runtime and no unproven exception entitlements. Freeze all resources before final signatures. Record toolchain, commit, runtime/backend versions and protocols; do not claim reproducible timestamped signatures.
- [ ] In protected release jobs, import signing credentials into a temporary keychain, notarize/staple the app, create/notarize/staple DMG, verify tickets, then sign final update bytes and generate appcasts/checksums. Clean up secrets on success/failure. PR builds get no signing secrets. Feed hosting uses stable GitHub Pages URLs; document release-only EdDSA backup/rotation and bootstrap public-key distribution.
- [ ] Create draft artifacts without changing the live feed. Update download/setup/uninstall docs and Intel beta labeling; move source contributor instructions out of primary installation flow. Document manual rollback with schema refusal and old backup restoration only after stopping current workers.
- [ ] Run full Python tests, `uv run --locked ruff check src tests`, `uv run --locked ruff format --check src tests`, both Swift suites and production verifier on both artifacts. Expected all checks pass; commit as `build: produce signed DMGs and Sparkle feeds`. Publishing remains contingent on Task 14 and explicit release authorization.

## Task 14: Validate the shipped experience and record release evidence

**Files:** Create `docs/testing/macos-app-release.md`; update `docs/app-build.md`, `docs/releasing.md`. Store screenshots and sanitized captures in `.context/`; commit only sanitized durable evidence.

**Interfaces:** Release record identifies commit, both artifact hashes, OS/CPU, host version, provider bindings, observed permission holder, test results and unmet prerequisites. Required rows cannot be marked passed from synthetic coverage.

- [ ] Download quarantined arm64 DMGs on macOS 15 and 26 without Python/uv/Xcode; verify Gatekeeper, tickets, nested signatures and install under both Applications locations with spaced paths. Test initial launch from the mounted DMG and installation guidance.
- [ ] Walk standalone setup with Conductor absent; then optional Conductor setup with no accounts, existing accounts, unsupported profile, Keychain denial, revoked Accessibility and consent changes. Expected standalone remains usable and secrets never appear in export/logs.
- [ ] On authorized disposable chats, verify same-chat Retry and Claude-to-Codex new-chat continuation with correct transcript/model/workspace and sent receipt. Inject crashes before/after creation and Send, source edits, user dialog interaction and repeated exhaustion; expected no automatic duplicate and chain-budget enforcement. Preserve original chat/files.
- [ ] Exercise pause, lock/unlock, window close, Quit, duplicate launch, child/parent crashes, login approval denial and interrupted legacy/schema migration. Verify single ownership, stopped workers after Quit/crash and recoverable preserved state.
- [ ] Complete a real Sparkle update between two signed builds on both arm64 OS versions. Test active-operation delay, unresolved-intent refusal, cancellation and revoked permissions. Verify pause/baselines/accounts/queue/ledger survive; test manual rollback for supported schema and refusal of unknown schema.
- [ ] On a real Intel runner validate freeze, launch, API and production signatures; retain the exact beta disclaimer. Do not mark Intel live recovery tested without separate evidence.
- [ ] Remove background integration/delete app; verify no worker or login resurrection and documented retained state. Record passes/failures, then commit as `docs: record signed app release acceptance`. Once all required rows pass and publishing is authorized, publish immutable DMGs first and update feeds last so no feed points to a missing or unapproved artifact.

## Completion and Self-Review

Coverage: core/provider/host separation (3–7); native handoff and identity evidence (1, 5, 8); persistence/duplicate protection (4, 7, 8); standalone behavior (5, 7, 9, 11); bundle/permissions (2, 9, 10); onboarding/lifecycle/migration (9–11); updates and release (12–14). Future-host work stays design-only. Task 1's evidence supplies host-specific details; Task 3 defines shared types; subsequent tasks consume those exact contracts.

Before implementation, review this plan and choose inline execution or task-by-task subagents. No product code, dependency installation, live session action or release is authorized merely by writing this document. Implementation completion requires the actual gated checks above, not just passing unit tests or generating a DMG.
