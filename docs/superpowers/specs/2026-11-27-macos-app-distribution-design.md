# Standalone subscription switcher and macOS app distribution

**Status:** Revised design for review. Incorporates the planning transcript and the confirmed requirement for automatic cross-provider continuation when supported by the IDE/harness. This supersedes the architecture and distribution defaults in the existing implementation plan; that plan must be revised after design approval.

## Intent and scope

Ship `AI Subscription Switcher.app` as a standalone account and recovery manager with independent provider backends and IDE/harness integrations. Users can manage accounts, view quota/reset information and switch supported accounts without Conductor installed. Connected hosts add recovery of blocked work. An exhausted Claude session can automatically continue with another provider when its host supports that transition.

The native menu bar app bundles the existing Python engine and a signed Swift helper. No end-user Python, uv, Xcode, separate helper download or signing certificate is required. External harness installations and their normal sign-in flows remain prerequisites only for the integrations that use them.

Carry forward the transcript's distribution choices: Sparkle 2, separate arm64 and x86_64 builds, notarized and stapled DMGs, macOS 15 minimum, including the helper Package.swift deployment floor. Intel is labeled beta, with CI smoke coverage rather than a claim of verified live recovery. Retain existing source-turn, quota, login, foreground/unlock and duplicate-prevention protections where applicable.

## Approaches

1. One combined plugin per provider/host pair: simple for the existing Claude/Conductor case, but repeats account handling and recovery policy for every combination. Rejected in favor of independent extension points.
2. Provider backends plus capability-based host integrations, coordinated by a standalone core: selected in this conversation. A backend can be reused by multiple hosts; each host advertises only transitions it can perform and verify. Requires explicit credential binding and recovery receipts.
3. A universal credential switch or provider proxy: does not itself transfer a conversation between harnesses/models. It would introduce a separate routing/authentication product and does not fulfill native host continuation. Outside scope.

Keep the previously selected native shell plus frozen Python engine and embedded helper. A full Swift rewrite and one separately signed helper per integration remain deferred. v1 plugins are built-in modules shipped with the signed app, not downloaded third-party executable plugins.

## Core and extension contracts

The core owns accounts, user-configured fallback order and model mappings, quota scheduling, pause/consent, the recovery queue, duplicate protection and one cross-host switch/recovery lock. Provider-specific freshness and quota-window semantics belong to backends rather than hard-coded Claude branches in the selection engine. Unknown or stale capacity is not treated as ready.

**Provider backend:** discover enrolled identities, read/verify the active identity, report quota and reset times with observation timestamps, enroll through supported existing login flows, and activate an account where supported. Declare supported operations and credential scope. A backend need not support account rotation merely to offer an already authenticated destination. cswap is the initial Claude implementation, not the generic provider interface.

**Host integration:** detect installation/version compatibility; observe blocked turns by polling or a future push mechanism; identify source provider/account/model; report relevant busy state; resolve the actual credential binding; describe supported recovery transitions; prepare/submit an action; and reconcile a durable receipt. Unsupported/unknown capabilities are unavailable. Availability depends on installed version, permissions and current session state, not just a static host name.

The credential binding links the host's actual runtime to a backend identity/profile. A successful probe of a different executable or profile does not prove that the destination chat uses that account. Shared-login activation is serialized across all integrations and requires idle checks for observed consumers. A provider change that uses an independently authenticated destination need not mutate the source provider's login.

Capabilities include same-chat retry and new-chat continuation with transcript and provider/model selection. These are separate: supporting a provider never implies that every host can hand work to it. A retry capability alone permits account rotation only when the backend and host binding also support it. Hooks that report a blocked turn alone do not establish continuation capability.

The core first filters candidates by enabled backend, verified identity binding, fresh capacity, explicit model mapping, user policy and host-supported transition. It then applies the fallback order. Skip unsupported candidates with an explanatory status; do not stop before considering later eligible destinations. If none qualifies, wait for capacity or report the actionable reason. Do not guess model equivalence or silently choose a paid API-key path.

## First release and explicit proposals

- Standalone accounts, quota/reset display and manual switching for backends that support activation. Standalone exhaustion-triggered auto-switch is opt-in and off by default because unintegrated CLI/IDE turns are not observable; explain shared-login effects during enablement.
- Conductor is the first and only shipped host integration. Preserve same-chat Claude account recovery and add automatic cross-provider continuation using its native new-chat retry flow.
- **Proposed initial provider coverage:** Claude accounts via the pinned cswap backend, plus one existing authenticated Codex subscription as the first cross-provider destination. This builds on the current Codex quota probe; it does not claim that probe already verifies the identity used by Conductor. Codex enrollment/account rotation and Codex-origin recovery are deferred. Additional providers use the same contract later.
- Configure an ordered fallback list with explicit provider/model/effort choices; no hard-coded preference for another Claude account over another provider. Proposed default: try enrolled Claude accounts before the configured Codex destination. Enabling automatic cross-provider recovery explicitly covers transferring the source transcript to those configured providers; no confirmation is required for every eligible handoff.
- VS Code/Cursor/CLI and Hermes are design-only compatibility cases, not v1 integrations. No push server, hook installer or dynamic plugin loader ships in v1.

The initial provider breadth and default fallback order above are builder proposals for review, not additional user decisions.

## Conductor continuation and duplicate protection

The user reports that Conductor supports “Retry in a new chat” with the prior transcript attached and provider selection in the dialog. Use that native workflow; its automation and receipt semantics must be proven on a supported installed version before advertising the capability. The current signed helper supports only same-chat Retry; existing selection/model mapping and receipt code are useful starting points, not proof that live cross-provider recovery works.

For each eligible blocked source turn:

1. Under the global lock, revalidate source workspace/chat/turn, quota failure, pause state, destination identity/capacity and the host transition. Keep foreground/unlock requirements for Conductor UI actions.
2. Persist a unique recovery intent keyed by host instance, workspace, source session and source turn before any UI action that might create a destination. Store the selected account/model and correlation evidence durably in the engine and helper intent ledgers.
3. Invoke an allowlisted helper action such as `conductor.continue_new_chat`. The helper validates the source itself, opens the native retry dialog, verifies the transcript attachment and destination provider/model/effort, and retains the current workspace/files. Do not emulate continuation by copying credentials or creating a new worktree.
4. Revalidate source and pause state immediately before submission. If the user has resumed/edited the source or interacted with the dialog, cancel safely; do not submit a different turn or overwrite their choices. Preserve any created draft in the intent for reconciliation.
5. Submit once. A receipt must identify the destination chat in the same workspace, the source transcript and blocked turn, intended provider/model, and a recorded sent continuation. Merely opening a dialog, finding a similarly named chat, or seeing a transcript filename is insufficient. Validate credential binding separately; never put secrets in a receipt.
6. Record the source-to-destination link and mark the intent verified. Preserve the original chat. On restart, reconcile the intent before doing anything else. Unknown submission outcome requires attention and must never produce another chat automatically.

The feasibility gate must establish durable correlation across a crash between host creation/submission and local acknowledgment. A marker may be used only if the native flow supports it without breaking the source prompt. If host evidence cannot prove whether the action occurred, retain uncertainty and stop; never claim exactly-once delivery based on a timeout. Verified means the continuation was recorded, not that the replacement agent completed the task.

Proposed v1 recovery-chain policy: at most three submitted recovery attempts per originating turn in five minutes, carried across destination chats; never loop back through already exhausted targets without fresh recovery evidence. If the Codex destination blocks, report it for manual action in v1 rather than promising unimplemented Codex-origin detection.

## Configuration, migration and module boundaries

Move `recovery.Conductor` into `adapters/conductor`, and introduce provider modules behind the generic contract. Move `Config.conductor_db` into per-adapter configuration. Namespace helper recovery actions as `conductor.*`; retain only narrowly specified actions, never arbitrary selectors, coordinates, scripts or text injection.

Replace Claude-specific coordinator branching with iteration over enabled host integrations and capability-aware selection. Persist provider/account identity separately from host binding. Queue keys and account observation baselines become host-instance/credential-scope aware; preserve source attribution even when another queued recovery changes a shared login.

Version config, queue and helper protocol changes. Back up before transactional migration; map legacy rows to the existing Conductor instance, preserve their states and retry intents, and reject ambiguous mappings. Migrate config with its order/model mappings intact. Older builds must refuse unknown schemas. Never clear uncertain attempts to complete migration. Source-mode CLI remains supported for contributors.

## Future-host compatibility appendix

| Integration | Observation path to investigate | Recovery contract to prove | Credential concern |
| --- | --- | --- | --- |
| VS Code / Cursor / CLI | Claude Code hooks or another documented harness signal | Busy tracking, same-chat retry or transcript continuation only where the actual harness exposes it | Identify the active profile and shared-login consumers |
| Hermes | Its plugin event/hook mechanism described in the planning transcript | In-process retry/rotation and any separate continuation mechanism | Its own credential pool must not be assumed to equal the shared Claude login |

These are contract checks, not verified promises of current external APIs. A future push contract should carry a version, host instance, event ID, source turn, binding and timestamp, with authentication, validation, deduplication and receipt correlation specified before implementation. v1 needs only polling through Conductor.

## Current constraints

- `cli.service_manager()` launches `sys.executable -m ai_sub_switch.cli`; a frozen executable cannot use that interpreter contract.
- `providers.resolve_cswap()` and `Cswap.active()` identify the bundled backend using a sibling `cswap` file. Frozen mode must use an explicit backend contract instead.
- `Cswap.enroll()` runs an interactive command. A GUI must not silently feed confirmations into that command.
- `native_helper.py` assumes a separately installed app in `~/Applications`, plus a mutable designated-requirement manifest. Bundled mode must resolve and verify the nested helper and its actual peer process.
- Existing Python and helper LaunchAgents must not coexist with a new app-owned monitor. Existing config, queue, pause preference, observation baseline and helper intent ledger must survive migration.
- CLI enrollment may use shell profile variables that Finder/login launches do not inherit. The app must not silently select a different Claude profile.

## Bundle and runtime

Build a native SwiftUI/AppKit app, identifier `com.ai-sub-switch.app`. Embed a separately signed helper app with the existing `com.ai-sub-switch.helper` identifier and `RecoveryHelper` executable. Embed the engine as a non-extracting PyInstaller bundle, using its supported macOS layout for native libraries and resources. Use `Contents/Helpers` for nested engine/helper bundles; the build feasibility task validates the exact layout and records it in the build configuration before UI implementation.

Freeze Python 3.12, the locked application dependencies (including `claude-swap==1.2.0`), package resources, TLS certificates and required metadata. Do not copy a virtual environment with absolute shebangs. One engine executable dispatches CLI, structured app commands, and bundled `cswap` commands. No system Python or PATH lookup is permitted for the bundled backend. Source-mode CLI remains available for contributors.

Derive paths from the installed bundle, never the checkout or current working directory. Launch subprocesses with argument arrays and a controlled environment; remove Python and dynamic-loader overrides and shell profile overrides. Store all mutable files in the existing per-user locations, never inside the signed app. First launch from a disk image, translocated location, Downloads, or another temporary location presents installation guidance before enabling recovery. Support `/Applications` and `~/Applications`; installation must not require administrator access.

## Native interface and engine boundary

The app has a setup/settings window and menu bar controls: status/waiting reason, pause/resume, accounts, launch at login, diagnostics, and Quit. Closing the window leaves recovery running; Quit stops recovery and the helper. Explain this distinction in the UI. Use Sparkle rather than a custom updater. No analytics, general-purpose terminal, or broad settings dashboard in v1. Include host enablement, fallback order/model mappings, cross-provider consent and Check for Updates in the native interface. Accessibility is required only for enabled UI integrations, not standalone account viewing.

Swift calls an allowlisted JSON command interface in the frozen engine through stdin/stdout, not a localhost HTTP server. Requests contain a protocol version, request ID, command and arguments. Replies contain matching IDs, success or stable error codes, and sanitized data. Credentials never cross into Swift or appear in logs. Operations cover diagnostics, account listing/import, enrollment preview/confirmation, manual activation, quota reads, host enablement/capabilities, fallback policy and consent, pause/resume, config validation, status and update maintenance gating. Mutations are performed by the owning engine under the shared lock; short-lived app commands must not become independent competing coordinators. The live monitor remains a separate long-running engine process.

Enrollment displays the identity to be saved, then captures the current login through a pinned backend adapter using `ClaudeAccountSwitcher.add_account(slot=None, assume_yes=False, alias=...)`. Revalidate the displayed identity before saving. Abort on any overwrite ambiguity, missing login, alias collision or unsupported backend behavior. Use a noninteractive capture path and bounded execution; do not automate stdin prompts. Serialize enrollment with recovery/account switching and retain the user's existing pause preference. The user signs in through Claude's normal flow; the app does not collect passwords or implement login itself.

For v1, support only the default Claude profile. Reject known nondefault settings/import provenance and explain the limitation. Since Finder cannot infer a shell's environment or prove Conductor's profile, require an explicit acknowledgment when enabling the Conductor integration that it uses the default profile; stop its recovery when the active identity cannot be reconciled. Standalone setup does not require Conductor or this acknowledgment. Do not claim automatic profile verification. Existing ambiguous setups remain paused for inspection.

Explain Keychain storage and the backend's base64-only `.enc` fallback under `~/.claude-swap-backup/credentials` before enrollment. Do not describe it as encryption. Credential deletion is outside normal app uninstall; provide documented, identity-scoped backend cleanup and provider revocation instructions. Preserve unrelated claude-swap accounts. A Keychain-only storage redesign is a separate change, not silently included in packaging.

## Process ownership and login startup

Use `SMAppService.mainApp` for optional login startup. The menu bar app owns the monitor and helper processes. It starts the helper only when an enabled UI integration needs it, verifies readiness, then starts that integration’s recovery after setup consent. Standalone account features remain usable when the helper is absent or Accessibility is denied. There are no new standalone LaunchAgents in app mode. Distinguish login-item approval, Accessibility permission, and the app's recovery preference in status.

Retain the existing monitor and helper singleton locks. A second app instance focuses the first; it cannot start another worker. On child failure, show a degraded state and retry with a bounded policy (three restarts in five minutes, then require user retry). On quit, stop the monitor before the helper, with bounded waits; never clear uncertain queue rows or intent records. Add parent-liveness handling so an app crash cannot leave an orphan monitor/helper running. A subsequent app launch can recover safely; automatic relaunch after an app crash is not promised in v1.

Migrate the two known legacy labels (`com.ai-sub-switch.agent`, `com.ai-sub-switch.helper`) only through an explicit in-app migration action. Inspect their command paths before stopping/removing owned jobs, preserve all data, record rollback metadata and never touch unrelated jobs or apps. Verify they are stopped before starting the bundled engine. Do not automatically delete the old helper app or reset Accessibility permissions. Show cleanup guidance after migration succeeds.

## Signing and permission boundaries

Sign native code inside out, including Python extensions and runtime libraries, using the maintainer's Developer ID Application identity, hardened runtime and timestamp. Then sign nested bundles and the outer app. Validate signatures; do not use recursive signing as a substitute for enumerating nested code. Default to no exception entitlements; any runtime requirement that weakens library validation needs evidence and an explicit design revision.

Production verification pins publisher Team ID and bundle identifiers in addition to Apple trust. Same-publisher signature and protocol/build compatibility checks precede launching embedded components. The Python helper client continues checking the socket peer's executable path and code signature. Same-user IPC remains a convenience boundary, not protection against every malicious program under the user's account.

Keep Accessibility operations in the helper. A signed-bundle experiment must establish actual TCC attribution for the chosen launch mechanism. Do not promise that only the nested helper will appear in Settings until tested. If direct child launch attributes permission to the outer app, investigate an independently launched embedded helper before proceeding; record the actual permission identity and preserve the narrow helper API. Python must not become a general Accessibility automation entry point.

Notarize and staple the signed app, build the per-architecture DMG, then notarize, staple and validate the final DMG. Sign the final update artifact with the Sparkle release key and generate its architecture-specific appcast after final bytes are fixed. The release implementation must validate this pipeline against the selected tooling. Preserve quarantine and Gatekeeper; never recommend `xattr` removal as normal installation. Private signing keys and notarization credentials are release-only secrets, never available to untrusted pull requests.

## Updates and uninstall

Integrate Sparkle 2 with one EdDSA-signed appcast per architecture and an architecture-specific baked-in feed URL at a stable HTTPS location. Proposed hosting is GitHub Pages. System profiling is disabled; ask before automatic checks and provide Check for Updates. Sign Sparkle nested code inside out with the app; validate the exact framework/service layout for the selected non-sandboxed integration during packaging feasibility.

Acquire an engine maintenance gate before installation/relaunch: stop new observations from starting recovery, wait for active switches/enrollment/retry/handoff operations to finish, and run the existing ordered Quit path. Durable uncertain intents block installation pending reconciliation; updates must not clear them. Release the gate if the update is cancelled. Idle checking must not race a new recovery action.

Keep the EdDSA private key release-only with an offline backup and documented key rotation. Exercise an actual Sparkle update between two signed builds on macOS 15 and 26. Permission loss after update must remain visible and handled. Manual rollback uses an older DMG, subject to schema compatibility; do not rely on Sparkle to downgrade. Version components together, keep IPC/schema versions explicit, and reject mixed or unsupported versions. Preserve data through updates and use reversible migration/backup handling; older builds must refuse unknown schemas.

Settings includes a remove-background-integration action: unregister login startup and stop workers. Then the user may delete the app. State and credentials are retained by default, with their paths and explicit cleanup instructions shown. Deleting an app without running cleanup must not leave active orphan recovery processes; relaunch/login should not recreate a missing app.

## Release evidence and acceptance

CI tests source behavior and builds an unsigned/ad-hoc development bundle without publishing. The protected release workflow produces a Developer ID signed, notarized and stapled DMG per architecture, architecture-specific appcasts, checksums, source archive, dependency/license inventory, and commit/toolchain manifest. Signing is not bit-for-bit reproducible because of timestamps and notarization; record inputs rather than claiming reproducible signatures. PyPI publishing is optional and not part of the user installation path.

Release gates: no Python/uv/Xcode installed on a clean test Mac; downloaded/quarantined artifact opens normally; install and onboarding work without Terminal for this product; external Claude login remains allowed; actual permission holder is identified; login startup, denial/revocation, pause/resume and quit work; live native Retry succeeds on a disposable eligible chat; restart/update preserves duplicate protection; a failed migration/update leaves recoverable data. Test macOS 15 and 26 for arm64 live recovery and signed update acceptance. x86_64 requires Intel-runner freeze, launch, engine API and signature smoke checks. Label the Intel DMG, README and release notes “beta, live recovery not verified on Intel”; do not imply live acceptance parity. VM tests do not replace a real interactive desktop recovery check.

Additional release gates: standalone startup and account management with Conductor absent; host capability filtering before selection; verified destination credential binding; live Claude-to-Codex new-chat continuation on arm64 with the transcript and chosen model; unsupported host/version refusal; pause/source edits during preparation; crash injection before/after destination creation and submission; no duplicate continuation after restart; chain-wide attempt limiting; independent-host queue identity; and update refusal while a submission remains uncertain. If the native handoff cannot be correlated safely, cross-provider release scope must be revisited rather than silently shipping only same-chat retry.

## References

- [Apple SMAppService](https://developer.apple.com/documentation/servicemanagement/smappservice): macOS 13+ login and helper registration.
- [Apple notarization workflow](https://developer.apple.com/documentation/security/customizing-the-notarization-workflow): submission and ticket stapling.
- [PyInstaller macOS support](https://www.pyinstaller.org/en/stable/feature-notes.html): frozen bundle architecture and signing constraints. Freeze feasibility remains to be demonstrated for this dependency tree.
