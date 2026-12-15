# Conductor cross-provider handoff feasibility

Status as of November 29, 2026: **live native handoff, destination-specific
subscription verification, and crash recovery verified on Conductor 0.100.0**
with a signed arm64 development build.

The installed Conductor is 0.100.0. Initial read-only inspection found two
ordinary Claude chats with a current subscription rejection and no disposable
chat with an eligible blocked turn. The user later authorized the manual
handoff recorded below.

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

## Receipt and account verification follow-up

The sent message and the non-reverted `userMessage` event had the same
body and destination turn ID. The event reported `state: sent`. The native
attachment was stored as an inline mention with the encoded path
`.context%2Fattachments%2F<folder>%2Fsession-transcript-<source>.md`.
The sent row had the chosen model and the session had the chosen effort.
There was no matching row in the attachments table for this continuation.

The adapter now reconciles against that shape and the destination ID
persisted by the coordinator before submission. It requires one matching
sent event with the exact continuation text and intent marker. A draft,
cancelled send, reverted event, wrong model or effort, mismatched source
turn or plain filename leaves the intent unresolved. SQLite fixtures cover
these cases and reopening the engine queue after submission. They do not
exercise a native Send.

The installed app's Codex authentication status check builds launch
options without a workspace ID. A regular workspace launch can resolve
different settings and environment variables. A process inspection also
confirmed that a managed Codex process can be correlated to a session and
workspace, but the observed process already had sent turns. It used
private stdio for its App Server. There were no idle empty Codex drafts
available for read-only inspection. We still needed to identify the exact
destination's effective executable, subscription profile and identity
before sending its transcript. The installed code
requests a warm launch when a session in a ready local workspace is
selected and Conductor has focus. That suggested testing the empty
destination's launch profile before Send.

## Verified destination subscription and synthetic continuation

On November 28, the native model picker opened an idle GPT-6.2 Sol draft at
High effort in the same local workspace. The draft had zero sent messages.
Conductor started a dedicated managed Codex 0.169.0 App Server before any
transcript was sent. Its process metadata matched the exact Conductor
session ID, workspace ID, and workspace directory. The app and executable
matched their pinned signing identities. The process used private stdio,
the expected file-backed CLI profile, and the default OpenAI provider.

The verifier checked the configured executable and profile against this
launch, ruled out authentication overrides, then performed Codex App
Server `account/read` with `refreshToken: false` against the same profile.
The ChatGPT subscription identity matched the intended local profile.
The verifier checked that the draft, process and account files stayed
stable across the probe. The actual draft refused a different account
and a different workspace. Account identifiers were compared in memory
and omitted from test output.

The test used a new Claude chat with a synthetic prompt and one `READY`
reply. Following **Change agent → Add chat transcripts** created a new
Codex destination in the same workspace and attached just this transcript.
The verifier passed for the exact draft before Send. The test recorded
the source turn, intent and destination in an isolated switcher queue,
sent the marked continuation once through Conductor, and reopened the
queue. The adapter confirmed one matching sent event. Codex opened the
attached transcript, and a subsequent queue reopen had no unresolved
intent to replay. The destination runtime was still present afterward
and had started before that send.

The CLI can repeat the preflight against an empty local draft and an
enabled Codex account already in the switcher's configuration:

```sh
aisub --config /path/to/config.toml --codex /path/to/managed/codex \
  verify-codex-draft --workspace WORKSPACE_ID --session DRAFT_ID \
  --account ACCOUNT_ID --profile /path/to/codex/profile
```

This verifies the specific installed Conductor and managed Codex versions
above.

## Native helper implementation

The bundled engine and helper now use protocol 2 for continuation. The
helper accepts these requests from the sibling engine with the same
signing team and build number. It records the intent before creating a
draft, and binds the exact destination and draft content to that intent.
The engine persists the destination, verifies its live Codex subscription,
and only then authorizes Send. The helper rechecks that launch and its
credential file metadata at Send, verifies the latest source quota event
and destination model, and compares the prepared draft and transcript
bytes. It invokes the verified Send control directly. The engine checks
Conductor's sent events and the helper's durable phase when recovering:
provably unsubmitted drafts stay on hold for review and an unconfirmed
Send remains unresolved.

This is opt-in for the app-owned monitor. A schema 2 config needs saved
`handoff = true`, one enabled Codex account with its expected
subscription email as `backend_ref`, an absolute `codex_profile` on the
Conductor adapter, and an explicit source-model mapping to
`gpt-6.2-sol` at `high` effort. Keep the account in the existing fallback
order. The current helper supports this model and effort on the
verified Conductor 0.100.0 and managed Codex 0.169.0 route.

*Historical:* the fixed `gpt-6.2-sol`/`high` target and the pinned Conductor
and Codex versions above describe the November 2026 feasibility build. Since
release 1.0 (Pieces 3 and 3b) target models and efforts come from Conductor's
model catalog and probes replace version allow-lists.

## Live signed helper acceptance

On November 29, the signed helper continued a disposable Claude chat after a
genuine quota rejection while both enrolled Claude accounts were exhausted.
It opened GPT-6.2 Sol at High effort in the same workspace, attached the
source transcript, verified the destination's Codex subscription, and sent
one continuation. Codex returned the synthetic marker from the transcript.

The live test exposed differences in Conductor's Accessibility tree. The
helper now opens the model picker through keyboard activation of the
verified pop-up, waits for composer focus, and checks the composer value
with its native attachment label. The helper still checks the saved
transcript path and bytes before Send.

Two separate crash runs used the signed development build. A crash after
draft preparation left the draft for review with zero sends. A crash after
Conductor recorded Send and before the monitor confirmed the receipt
reconciled to one verified send after restart. Neither run replayed Send.
The monitor also discovered a fresh disposable rejection in an isolated
queue. When a macOS app-data prompt took Conductor out of the foreground,
the helper left the prepared draft for review.

After Claude A reset, signed build 19 repeated the post-Send crash run
with an isolated Codex-first fallback order. Claude B was the active,
exhausted source and Claude A had capacity. The helper waited for actual
focus on the model-search field before typing. Conductor recorded one
Send before the crash, and restart verified that receipt without replay.
The shared Claude login and legacy workers were restored after the test.
