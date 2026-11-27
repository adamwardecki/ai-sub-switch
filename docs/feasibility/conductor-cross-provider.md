# Conductor cross-provider handoff feasibility

Status as of November 27, 2026: **live manual handoff verified on Conductor 0.100.0**. Automatic submission, credential binding and crash recovery remain open.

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


## Verified manual handoff on 0.100.0

On November 27, the user authorized trying Codex on a blocked Claude chat.
The source was still quota-blocked immediately before submission. The
following native sequence worked:

1. Open **Change agent** in the blocked Claude chat. Search for **GPT-6.2
   Sol** and select the result labeled **Codex**.
2. Conductor opens a new chat in the same workspace. Verify the destination
   is GPT-6.2 Sol at the selected effort and that its composer is empty.
3. Under **Add chat transcripts**, choose the source chat. Verify that the
   composer shows its transcript attachment before adding the continuation.
4. Ask Codex to read the attached transcript and continue the unfinished
   request. Include a unique handoff marker, then submit exactly once.

The destination matched the source workspace and had agent type `codex`
and model `gpt-6.2-sol`. Conductor recorded one non-cancelled sent user
message containing the marker and the native
`session-transcript-<source-session-id>.md` reference. The destination
entered `working`. The `created_by_session_id` and `created_by_turn_id`
columns stayed null, even after submission. Persist the destination chat
ID, source turn and marker before Send, then reconcile against that exact
destination and receipt. Neither a draft nor a matching title establishes
submission.

This establishes the native UI route and the persisted shape of a successful
handoff. The intervention used the installed app directly. It did not
exercise the switcher's own submission, verify the credential profile
against an independently authenticated probe, or inject a crash.
