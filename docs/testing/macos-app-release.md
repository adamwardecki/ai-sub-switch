# macOS app acceptance

Local verification on arm64, macOS 26.3, Conductor 0.100.0.

| Check | Evidence |
| --- | --- |
| Apple Development build | The app launched from an arm64 bundle and returned the running monitor status and two recognized legacy LaunchAgents through its private engine API. |
| Copied bundle | A read-only copied app passed signature, Mach-O, TLS, bundled backend and native engine client checks. |
| Sparkle bundle | The development build with Sparkle 2.10.1 and a test feed passed the same audit across 16 Mach-O files. Signed production-feed installation remains open. |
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
and an actual signed update between two app versions. The local development
build and test feed are not release artifacts.
