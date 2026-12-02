# macOS app acceptance

Local verification on arm64, macOS 26.3, Conductor 0.100.0.

| Check | Evidence |
| --- | --- |
| Apple Development build | The app launched from an arm64 bundle and returned the running monitor status and two recognized legacy LaunchAgents through its private engine API. |
| Copied bundle | A read-only copied app passed signature, Mach-O, TLS, bundled backend and native engine client checks. |
| Sparkle bundle | The development build with Sparkle 2.10.1 and a test feed passed the same audit across 16 Mach-O files. A signed local update passed on arm64. Production-feed installation remains open. |
| State and recovery | Fixtures cover uncertain submissions, shared-lock contention, schema migration, quota filtering, standalone rotation, same-chat retry receipts and preservation of pending turns. |
| Enrollment and lifecycle | Fixtures verify changed-login rejection, durable failed-capture handling, exact LaunchAgent backup inspection and monitor-before-helper shutdown. Live enrollment and LaunchAgent migration were not exercised. |
| Test suites | 138 Python tests passed, with the two pre-existing restart-before-retry assertions failing. Five Swift helper tests passed. |

The existing legacy monitor is the one observed on this machine. Live
acceptance still requires an app-owned monitor on the signed build with
clean Accessibility permissions. No eligible quota-blocked disposable chat
was available. The native cross-provider action requires proof of the
destination profile and durable receipt through Conductor's current UI.
See [handoff feasibility](../feasibility/conductor-cross-provider.md).

Production release inputs are unset on this runner. Remaining acceptance
requires Developer ID and notarization configuration, production EdDSA
feeds, native Intel CI, clean-machine permission tests on macOS 15 and 26,
and an update rehearsal using production-signed artifacts on the supported
macOS versions.

## Signed local update rehearsal

On November 29, 2026, Sparkle 2.10.1 installed Apple Development-signed arm64
build 12002 over build 12001 on macOS 26.3. Both used the same signing
identity, a dedicated rehearsal bundle identifier and an isolated home
directory. The loopback feed and update archive carried signatures from a
disposable EdDSA key. The rehearsal used a local transport exception in the
test bundles. The production builder retained its HTTPS requirement.

- A held recovery lock, an unconfirmed fixture submission, and a running
  app-owned standalone monitor each caused the update check to refuse.
- The update prompt held the maintenance lease. Closing the prompt allowed
  a separate process to acquire the recovery lock again.
- **Install and Relaunch** replaced the app in place. The previous app and
  engine processes exited. Strict signature verification passed on the
  installed 12002 bundle, and the relaunched app reported version 0.1.1
  current.
- The configuration and SQLite database were byte-for-byte identical across
  installation. The fixture account, pause flag, observation baseline and
  pending recovery entry survived. SQLite integrity checks passed.
- The updated app started the paused fixture monitor. Stopping it in
  Settings allowed another update check.

Eight targeted maintenance, locking and supervisor tests passed. The
installed everyday app and its recovery state were outside the rehearsal.
