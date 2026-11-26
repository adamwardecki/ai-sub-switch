# Signed Conductor recovery helper

The user requested a signed helper after identifying the excessive scope of granting Accessibility to a shared Python interpreter. This implements the previously proposed dedicated native helper; native inline execution remains selected.

## Boundary

A signed Swift app, `AI Subscription Switcher Helper.app` (`com.ai-sub-switch.helper`), runs as its own per-user LaunchAgent. Only this app requests Accessibility. Python retains observation, account selection and the existing durable recovery queue. The normal runner has no Python UI-control fallback.

The helper accepts four fixed commands over a private Unix socket: `status`, `request-access`, `prepare-retry`, `retry`. Retry requests contain UUID workspace/session/turn identifiers and expected model/effort, never text to type, URLs, coordinates, selectors, executable paths or scripts. Requests have an exact key allowlist and bounded length. Only same-user clients may connect. This is deliberately not a claim that other code running as that user cannot request the allowed operation.

For retry operations the helper independently reads the fixed local Conductor database, verifies the latest uncancelled Claude user turn, quota rejection, model/effort, workspace and visibility, then verifies the actual Conductor application's signature, foreground state and visible workspace/chat route. All UI targets are derived inside the helper. Before the click it repeats source and UI checks and records durable intent. Repeated or uncertain intents never click again. Python reconciles the existing Conductor retry receipt.

The helper performs only same-chat Retry. Cross-provider/model-change handoffs fail explicitly before credential activation, until their UI workflow is ported. Existing low-level Python UI code is removed from the installed runtime path rather than offered as a fallback.

## Approaches

- Shared Python permission: rejected because the grant covers a general interpreter.
- One-shot signed command launched by Python: attribution to the responsible launcher is insufficiently predictable for this purpose.
- Dedicated signed app with its own launchd process: selected; adds a separately installable artifact and a small constrained IPC interface.

## Signing and installation

Build locally with the available personal Apple Development identity, hardened runtime and no exception entitlements. This is a real certificate signature, not an ad-hoc signature. It is not a notarized public release. Corporate Developer ID signing, notarization and publishing are outside this local task.

`aisub helper install APP_PATH` verifies the signed app identity, installs into `~/Applications`, and starts its LaunchAgent. `helper authorize` requests the OS prompt from the helper itself. `helper status` reports the actual helper's permission. `helper uninstall` stops only the helper and preserves its durable intent ledger. Service setup/start verifies helper availability; ordinary monitoring continues to wait safely if the helper is missing or stopped.

A private socket and same-user checks exclude other users, not local code already running as this user. The principal reduction is that callers cannot turn the authorized process into a general UI scripting engine. No claim of complete protection against compromise of the user account or Conductor is made. Existing foreground/unlock and shared-login race limitations remain.

## Validation

Swift tests cover strict requests, source validation against fixture SQLite databases, quota-button matching and persistent duplicate protection. Python tests cover IPC, no fallback, handoff refusal before account switching, installation/signature checks and helper permission reporting. Build/sign/verify the actual app; install and exercise non-mutating status through launchd. Actual live retry requires helper permission and a still-eligible blocked chat. Permission grants remain a user action, never scripted.
