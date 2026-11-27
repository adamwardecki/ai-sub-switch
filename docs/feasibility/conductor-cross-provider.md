# Conductor cross-provider handoff feasibility

Status as of November 27, 2026: **live handoff and destination identity remain open**.

The installed Conductor is 0.100.0. Read-only inspection found two ordinary
Claude chats with a current subscription rejection and no disposable chat with
an eligible blocked turn. No ordinary chat was used as a test source.

Read-only inspection of the installed 0.100.0 app bundle shows that the error
banner's **Retry in new chat** action exports the source, creates a draft in
the same workspace using the source model and thinking level, and attaches
a Markdown export titled after the source. The action goes straight to the
draft. It does not present a provider picker or send a continuation. Its
create-chat call does not pass the source turn or message ID. Treat selecting
a different model after that action as unverified until a test shows whether
Conductor keeps the draft attachment. Test **Change agent → Add chat
transcripts** too because these controls previously worked together.

Previous testing on 0.96.0 demonstrated a Claude-to-Codex continuation in the
same workspace using Conductor's new tab and transcript picker. The receiving
agent read the attached Markdown and returned the synthetic marker from the
source. That test used a different path from **Retry in new chat**. See the
[earlier feasibility evidence](conductor-0.96.0.md).

On 0.100.0, process metadata showed a running Codex child of Conductor's
runtime using the managed binary. Conductor supports both managed and custom
executables, plus subscription and API-key auth. The executable path alone
does not establish the account or profile that a newly created chat will
use. The installed app also has a login-shell environment import path that
includes `CODEX_HOME`, making a default-home assumption insufficient. A
separate App Server `account/read` response with the same binary can
support the check once the host's actual launch profile is known.
[Conductor Codex documentation](https://www.conductor.build/docs/reference/harnesses/codex)

The local SQLite schema has source linkage columns on sessions
(`created_by_session_id`, `created_by_turn_id`, `created_by_message_id`).
It also has model, turn, sent and cancelled fields on messages. A read-only
join found no existing Claude-to-Codex sessions linked through
`created_by_session_id`. These columns are candidate evidence. Check what the retry
dialog records before using them to correlate a draft or sent turn. The existing draft/receipt
checker uses a marker plus transcript filename. That does not prove either
the exact source turn or the actual destination identity. Conductor documents
a cloud API with attachments, but the local chat tools available here do
not expose the native retry operation.
[Conductor API documentation](https://www.conductor.build/docs/api)

To complete the gate on a disposable chat:

1. Confirm the latest blocked Claude turn is eligible. Check whether the
   native retry draft keeps its attachment when changing provider. If it
   does not, test the native **Change agent → Add chat transcripts** path.
   Record the attachment and draft linkage before Send.
2. Determine the launch profile used by that destination. Verify the
   subscription identity via the corresponding runtime without logging
   account identifiers or credential data.
3. Submit once. Confirm a durable sent turn with the right workspace, source
   turn, attachment and destination model. Capture a sanitized fixture with
   that linkage and test the variants where it is absent or wrong.
4. Check reconciliation with no local acknowledgment after creation and
   after Send. If there is no proof either way, preserve the intent and
   require attention without replay.
