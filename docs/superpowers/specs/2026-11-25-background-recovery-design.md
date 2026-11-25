# Background Conductor recovery design

Status: implementation planning requested on November 25, 2026 after the user selected a background service with programmatic Conductor recovery. Implementation and live experiments have not been started or authorized by this document.

## Intent and scope

Install once, connect existing subscription accounts, enable automation, and use Conductor normally. The service discovers eligible local chats, detects subscription exhaustion, selects an account with capacity, and recovers the unfinished turn without session IDs, Terminal supervision, foreground navigation, or clicks.

This design replaces the foreground accessibility recovery path in the November 18 design for the new service. Existing diagnostic commands can remain available. Python, SQLite, the provider abstraction, and the current quota classifier remain the implementation foundation. No runtime LLM is needed to supervise recovery.

User-selected direction: programmatic recovery. Proposed defaults: reactive Claude-to-Claude recovery first, same chat/model/effort, ordered account preferences, one shared Claude login, all local non-hidden chats observed, cross-provider fallback disabled unless explicitly configured. Codex quota-triggered recovery and multiple Codex logins are deferred until their detection and activation are verified.

## Approaches

1. Background discovery with existing UI recovery: small incremental change but still requires foreground Conductor and an unlocked desktop. Does not satisfy the selected experience.
2. Background discovery with programmatic Conductor recovery: selected by the user. Keeps Conductor responsible for executing chats while ai-sub-switch manages capacity and recovery. Depends on proving a supported standalone local control path.
3. Own agent launch and isolated credentials per chat: greater concurrency control, but changes how Conductor starts agents. Deferred; not an implicit fallback if approach 2 is unavailable.

## Feasibility gate

Installed Conductor is 0.100.0. The exposed local MCP tools include ListSessions, CreateSession and SendSessionMessage. Their current schemas expose neither native Retry nor per-account process selection. SendSessionMessage adds a message; it is not evidence of exact replay semantics. Tools usable inside an agent do not establish access from an independent login service.

The public API documentation describes cloud workspaces, not local desktop recovery: https://www.conductor.build/docs/api. The general MCP configuration documentation does not establish a standalone local recovery API: https://www.conductor.build/docs/reference/mcp.

Before production implementation, establish all of the following through documented capabilities and a separately authorized disposable experiment:

- A supported local transport that an independent service can authenticate to without borrowing an agent session identity or retaining that session's temporary credentials.
- Read operations for current session/turn state and recovery receipts. A version-checked read-only SQLite observer may supplement these if structured quota data is unavailable through the API.
- A native retry/resume operation, or a demonstrably equivalent operation that preserves the blocked turn's input, attachments, context, model and effort. A generic "continue" message is not accepted as equivalent without evidence.
- A way to ensure the resumed Claude process picks up the chosen shared account, including when an idle process remains alive. Verifying the shared login alone is insufficient.
- Recovery with Conductor open but unfocused, without Accessibility, clipboard access, simulated input or focus changes.
- Reliable request identity and receipt reconciliation across timeouts and service restarts. If the API lacks idempotent replay, an uncertain request must remain unresolved instead of being resent.

If any requirement fails, record the exact missing capability and stop dependent production work. The resolution is a Conductor integration/API change or a user-selected change of scope. Do not substitute private IPC, database writes, UI clicks, or an independently launched CLI chat.

## Setup and account management

Proposed commands are new interfaces, not currently available features:

```text
aisub setup
aisub accounts add
aisub accounts list
aisub accounts remove ACCOUNT
aisub service start|stop|restart|uninstall
aisub status
aisub pause
aisub resume
aisub doctor
```

Setup discovers Conductor, imports existing enrolled account references, guides normal provider login for additional accounts, verifies identity and capacity, writes configuration, and installs/starts a per-user LaunchAgent after the user enables automation. It must be restartable without duplicating accounts or replacing custom settings. Do not generate fictitious claude-a/claude-b accounts as a working configuration.

Keep claude-swap behind the existing JSON adapter initially. Package a compatible version as a managed dependency and resolve it from the installed environment, independent of interactive shell PATH. Only ai-sub-switch controls automatic switching; do not start cswap's autonomous rotation loop. Preserve Keychain-backed credential handling and report interactive authentication requirements.

Expose one package and one setup flow. For the initial Python release, one tool install should include macOS and account-backend dependencies. A self-contained signed macOS distribution that removes the external Python/tool-installer prerequisite is a subsequent packaging milestone; setup alone must not be advertised as solving that prerequisite. Removing an account from rotation must not revoke or delete credentials shared with other tools.

## Discovery and observation

One service observes all eligible local workspaces and discovers new chats automatically. Running chats are tracked; idle/error chats remain eligible when their latest turn is confirmed quota-blocked. Exclude archived/hidden chats and workspaces that are not ready. Allow persistent per-repository/session exclusions and per-session recovery pause.

First enable establishes a global durable observation boundary. Old errors are not replayed automatically. A newly discovered session is checked against that boundary, not a fresh per-session timestamp that could skip failures occurring between discovery scans. Explicit recovery of existing blocked work is a separate command or setup choice. Service restarts retain cursors and reconcile outstanding work before observing new events.

Use structured root-agent quota rejection correlated to the latest unsuperseded user turn. Warnings, generic 429s, child-agent failures, cancellation, completed work, and historical/reverted events must not trigger recovery. Incremental reads plus periodic reconciliation avoid full transcript scans every poll. Database reads remain read-only and schema-checked.

## Scheduler and account coordination

One per-user service owns a machine-wide account-switch lock. Persist recoveries independently of Conductor. Separate detection, account selection, account activation, submission, and receipt reconciliation so that one waiting chat does not stop discovery or other eligible work.

Track source session/turn, observed source account where established, current shared account, and selected account for each attempt separately. Do not relabel an old failure with whichever login happens to be active when it is read. Unknown historical attribution blocks that attempt until reconciled.

Coalesce failures from the same exhausted account. Refresh capacity, choose the first enabled compatible account with fresh capacity, activate it once, then recover eligible chats under that account. A service-owned switch must not send other queued chats to attention merely because their original account differs. External/manual account changes trigger reconciliation.

Do not switch while unrelated work may use the shared credentials. Existing Conductor busy checks are only a partial view: the feasibility experiment must establish credential behavior for long-lived processes and how non-Conductor Claude activity is detected or otherwise safely handled. If account activation cannot be made safe while work runs, wait and report why; never terminate unrelated work. A race between checking activity and activation requires a supported coordination mechanism or verified harmless credential semantics, not merely a second status poll.

Refresh quota with bounded backoff; unknown capacity is not available capacity. When all eligible accounts are exhausted, wait until the earliest useful reset and recheck. Avoid rapid account oscillation and do not switch back merely because a preferred account recovers. Preserve configured ordering and same-provider model/effort. Cross-provider recovery requires a separately verified transcript/context transfer capability and explicit configuration.

## Durable recovery and repeat attempts

Use a recovery record per original session/turn plus separate attempt records. Each attempt records the target account, request ID, trigger/replay identity, submission intent, receipt and outcome. Persist intent before sending. Correlate native replay turns to the original recovery so a new turn ID cannot create an unbounded fresh recovery loop.

Conceptual states: detected, waiting for capacity, waiting for account access, ready, submitting, submitted, running, completed, cancelled, and needs attention. Receipt verification proves acceptance, not task completion. A new confirmed exhaustion on account B may create an attempt on account C; do not retry the same exhausted account until fresh evidence supports it. Bound attempts and back off on repeated immediate failures.

Recheck cancellation, supersession, model/effort, source identity, capacity, and pause immediately before submission. Native idempotency or an equivalent server-side conditional operation is needed to close the race with simultaneous user action. Otherwise record the remaining limitation and fail the unattended acceptance gate for that operation.

On restart, reconcile in-flight intents before doing more work. Reuse an idempotency key only where the transport guarantees it. An ambiguous send is never automatically submitted again. The status view should explain the affected chat and known evidence so manual resolution is possible.

## Lifecycle and visibility

LaunchAgent starts at login and restarts after failure, using stable absolute executable/configuration paths and rotated local logs. It owns a singleton lease and does not depend on a chat or open Terminal. Pause stops new mutations while observation and receipt reconciliation continue. Resume revalidates pending work. Stop/uninstall leaves credentials and durable state intact unless separately requested.

Conductor must be running for local recovery; when unavailable, wait and reconnect without opening it unexpectedly. System sleep/logout suspend work; reconcile after wake/login. Locked-screen recovery is an acceptance target only when the supported transport and Keychain access work without user interaction. Otherwise report waiting for unlock and resume automatically; never restore a foreground requirement or bypass OS security.

Human-readable status reports service health, monitoring scope, observed-chat count, active account, capacity freshness, pending recoveries and concrete waiting reasons. Offer JSON for diagnostics. Notify on expired authentication, incompatible integration, or unresolved submission, with rate limiting. Normal recovery should be quiet. A menu-bar UI is deferred.

## Acceptance

- One setup flow starts persistent monitoring with no session UUID or separate cswap commands.
- Newly created chats are discovered without enrollment, including failures between scans.
- Two quota-blocked chats cause one safe account switch and one recovery attempt each.
- Account B exhaustion progresses to C without duplicate attempts or replay loops.
- Recovery runs while another application has focus; no Accessibility permission is needed.
- Disposable account-switch recovery proves the agent used the selected account.
- Restart before submission, after send, and before receipt does not duplicate work.
- Cancellation, manual retry, superseding turns, pause, archive and completion suppress stale recovery.
- Unknown quota/account identity and incompatible schemas produce explicit waiting/attention states.
- No-capacity, Conductor restart, sleep/wake and locked Keychain conditions recover predictably.
- Existing unit tests remain, with focused tests for discovery boundaries, account-switch batches, attempt correlation and crash reconciliation. Live tests use disposable work and explicit authorization for shared login changes.

## Delivery and decisions left to the builder

First prove the supported transport and recovery semantics. Then implement the programmatic adapter, multi-chat observer/scheduler, persistent attempts and reconciliation, service management, and unified onboarding in that order. Do not ship the service as unattended recovery until the feasibility and live acceptance gates pass.

The builder may choose module boundaries, polling/backoff intervals, migration details, logging format and packaging tooling. Keep adapters isolated and capability/version checked. Transport choice, retry semantics, credential pickup and idempotency are evidence requirements, not discretionary assumptions.
