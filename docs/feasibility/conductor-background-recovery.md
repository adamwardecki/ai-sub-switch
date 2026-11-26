# Standalone Conductor recovery feasibility

**Result (2026-11-26): the proposed official-API recovery backend is unproven.** The installed Conductor 0.100.0 exposes local chat controls to agents, but the supported surfaces reviewed do not provide an independent service with a conditional retry of an existing local turn. This finding concerns the stricter integration requirements introduced in the [implementation plan](../superpowers/plans/2026-11-25-background-recovery.md).

## Scope correction

The existing subscription switcher already has a recorded successful Claude A → Claude B switch and same-chat retry through macOS Accessibility. That path requires an unlocked desktop and foreground Conductor. The code still implements that behavior. The investigation above established a gap in the proposed replacement interface, rather than a regression in account switching or recovery.

Automatic chat discovery, persistent service management and unified onboarding can be built around the existing recovery mechanism. Removing its foreground requirement requires further integration work. The plan introduced an official standalone API, server-side conditional retries and a prohibition on UI recovery as acceptance requirements. Those requirements exceed the original request to remove manual enrollment and run automatically. The user selected programmatic recovery, but the absence of an official API alone does not prove that all programmatic approaches are impossible.

The plan's decision to stop all dependent tasks should therefore be understood as a boundary of that proposed architecture. It does not establish that the broader usability improvements are technically blocked. A service using the existing UI path would still have the foreground/unlock limitation until that part is addressed.

## Evidence

| Surface checked on November 26 | Observation |
| --- | --- |
| Installed Conductor 0.100.0 | The app bundle version comes from `CFBundleShortVersionString`. The bundled Conductor skill places local chat tools in the agent workflow. It gives no standalone service authentication or registration procedure. |
| Bundled `conductor` CLI | `--help` describes cloud workspace management. `session --help` lists create, get, rename, archive, message, status and cancel. `message create --help` accepts text, attachments and an idempotent message ID for a new message. It has no source turn ID or expected revision. |
| Local Conductor MCP tool schemas in this session | `WhoAmI` identifies the calling agent session. `ListSessions`, `GetSessions` and `ListSessionMessages` expose session state and history. `SendSessionMessage` accepts `sessionId`, `messageId`, `message` and optional `mode` for steering or queuing a new message. The schema offers deduplication for that message ID but no original turn ID, attachment preservation, expected revision, retry receipt or account binding. `CancelSessions` is a separate operation, with no atomic relationship to a submission. No local retry operation was listed. |
| Local SQLite read-only probe | `mode=ro` and `PRAGMA query_only=ON` opened successfully. `PRAGMA table_info` confirmed session state, event sequence and identity, and message turn/cancellation columns. These support observation and the existing alpha's UI replay checks. They do not supply an authenticated retry interface or identify the account picked up by a resumed process. No chat contents or credentials were read by the probe. |
| Official API and MCP documentation | The [Conductor API](https://www.conductor.build/docs/api) and [hosted MCP server](https://www.conductor.build/docs/api/mcp) target cloud workspaces. The [desktop MCP reference](https://www.conductor.build/docs/reference/mcp) explains what agent hosts load inside sessions. The [environment variable reference](https://www.conductor.build/docs/reference/environment-variables) scopes the automatic Conductor API URL and token to cloud workspaces. None documents a standalone desktop service transport for retry. |
| Published releases | [Auto-resume](https://www.conductor.build/changelog/0.99.0-auto-resume-for-claude-code-and-codex) resumes Claude Code or Codex after the usage limit resets. It is enabled in the chat or Settings → General. The release note describes waiting for a reset and gives no account-switch or external retry interface. The [0.101 release notes](https://www.conductor.build/changelog/0.101.0-multi-repo-workspaces) also do not announce a standalone retry API. Those notes were reviewed without upgrading the installed app. |

## Gate results

| Requirement | Result on November 26 |
| --- | --- |
| Independent local transport with authentication across service restarts | **Failed.** No supported local connection and authentication contract was identified. |
| Local session state and quota observation | **Partial.** Agent tools expose state/history and read-only SQLite exposes observation data. An independent service's supported retry precondition and receipt remain unavailable. |
| Replay the original turn with its attachments, context, model and effort | **Failed.** The exposed local write operation adds a user message. Its contract does not offer native Retry or equivalent replay. |
| Reject recovery if the user cancels, retries or sends new input concurrently | **Failed.** The exposed submission does not accept an expected turn or revision. Queuing controls delivery timing and does not assert that the original failure is still current. |
| Reconcile a retry across timeouts and restarts | **Unverified.** The new-message deduplication contract does not establish request identity, replay lineage or receipt lookup for native Retry. |
| Verify selected Claude account and safe coordination with other local work | **Unverified.** [Earlier alpha testing](../../README.md#live-verification) established account pickup for a scoped UI retry. It did not establish account binding or safe activation with concurrent work for a programmatic retry. |
| Recover unfocused with no Accessibility, including reconnect and locked Keychain handling | **Unverified.** The standalone transport prerequisite failed, so the disposable experiment could not run. No chats, account credentials or macOS service settings were changed. |

## What would establish the proposed official API backend

Conductor needs to expose a documented local interface that a per-user service can authenticate to independently of a chat. The service needs to read the current turn and conditionally retry that turn while preserving its full input, attachments, session, model and effort. A stable request ID and a receipt linking the request to the replay turn would let the service reconcile a lost response. The interface also needs to establish which Claude account the replay uses, either by binding it directly or by supporting safe coordination of shared credential activation and process restart.

Once those capabilities are available, run the plan's disposable test with Conductor unfocused. Verify account pickup, attachment preservation, rejection after cancellation or supersession, and receipt lookup after an interrupted response. Tasks 2–9 remain pending on that result.
