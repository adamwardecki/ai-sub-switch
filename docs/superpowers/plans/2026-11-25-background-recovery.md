# Background Conductor Recovery Implementation Plan

## Accepted continuation on November 26

The user requested continuing with the existing limitations. This supersedes the official-API gate for this implementation. Reuse the tested Accessibility retry/handoff adapter, retaining foreground Conductor and an unlocked desktop as prerequisites for mutations.

Implement directly in the existing worktree in four reviewable increments.

1. Add automatic discovery to `run` when no session is supplied. Establish one durable observation baseline, collect all blocked turns before switching the shared login, reconcile every queued session after restart, isolate session failures, recheck pause before mutation, and bound repeated retries. Preserve the existing queue and scoped diagnostic commands. Verify with multi-chat, cancellation, lock/focus, external-login-change and uncertain-submission tests.
2. Add `service start/stop/restart/status/uninstall` around a per-user LaunchAgent, using absolute installed paths and the existing global live lock. Record heartbeat and actionable waiting reasons. Verify plist generation, launchctl errors and retained state with an injected process boundary.
3. Package claude-swap with ai-sub-switch and provide `setup` and `accounts add/list` to import real enrolled identities. Setup preserves existing configuration, explains login/Accessibility requirements, and can install/start the service. Verify private config creation, reruns, backend discovery and wheel installation.
4. Update the README to describe the actual automatic workflow and foreground/unlock limitations. Run tests, lint, format, build and isolated-wheel checks, followed by independent review. Live shared-login changes and service activation on this machine remain explicit user operations.

The original API-based design below is retained as a future direction. Its requirement to stop Tasks 2–9 no longer blocks these four increments.

**Continuation result (November 26):** All four increments are implemented. The
suite has 54 passing tests, including restart/uncertain-send protection, shared-login
batching, locked startup, stale attention cleanup, account organization identity,
and conflicting-runner exclusion. Ruff, source/wheel builds and distribution
metadata checks pass. A clean wheel installation imports two enrolled accounts
and discovers 63 eligible chats in a read-only scan. No LaunchAgent was installed
or enabled, and no live account switch or chat submission was performed for this
continuation. Live recovery from launchd remains unverified; the earlier Terminal
runner verification is retained in the README. A fresh-context review supplied
three important findings, all reproduced and fixed, before its session ended at
the usage limit; a complete independent review remains outstanding.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Install and enable one local service that discovers Conductor chats and recovers confirmed Claude subscription failures on available accounts without manual enrollment or foreground interaction.

**Architecture:** A single Python service combines a read-only observer, durable SQLite recovery/attempt store, serialized account coordinator, and supported programmatic Conductor control adapter. Establish the standalone transport and faithful recovery semantics before implementing that adapter or the dependent service. Keep claude-swap behind the existing provider boundary and preserve existing diagnostic UI commands separately.

**Tech Stack:** Python 3.12+, SQLite, pytest, Ruff, uv/Hatch packaging, macOS launchd, managed claude-swap dependency; Conductor transport/library selected only from evidence in Task 1.

**Spec:** [Background recovery design](../specs/2026-11-25-background-recovery-design.md). The user requested this implementation plan on November 25, 2026. This request does not start implementation or authorize live changes to accounts/chats.

## Global Constraints

- “No runtime LLM is needed to supervise recovery.”
- “Do not substitute private IPC, database writes, UI clicks, or an independently launched CLI chat.”
- “An ambiguous send is never automatically submitted again.”
- “Unknown capacity is not available capacity.”
- “Do not switch while unrelated work may use the shared credentials.”
- “Removing an account from rotation must not revoke or delete credentials shared with other tools.”
- “Cross-provider recovery requires a separately verified transcript/context transfer capability and explicit configuration.”
- “Conductor must be running for local recovery; when unavailable, wait and reconnect without opening it unexpectedly.”
- “Stop/uninstall leaves credentials and durable state intact unless separately requested.”
- “Do not ship the service as unattended recovery until the feasibility and live acceptance gates pass.”
- Keep current Python >=3.12 support. Default to same Claude provider/model/effort, configured account ordering, one shared login, and automatic discovery across eligible local workspaces.
- No implementation task may assume that the cloud API or an agent's temporary MCP identity is a standalone desktop service interface.

## Review Focus

- Existing alpha queue contains uncertain UI sends: migration must preserve them as unresolved, never resubmit them (Task 3).
- A newly discovered chat fails between scans, or records share a timestamp: discovery must neither skip nor duplicate its failure (Task 4).
- Account aliases change and login switches outside the service: reconcile identity rather than attributing old failures to the current login (Tasks 5 and 7).
- User cancels/retries while recovery is being submitted: enforce the proven server-side precondition and suppress stale recovery (Tasks 1, 2 and 5).
- Login service has an empty PATH, is stopped during a send, or wakes after prolonged sleep: resolve installed binaries explicitly and reconcile persisted intent before new mutations (Tasks 6 and 9).

## Execution boundaries and dependencies

Tasks 1–2 establish the critical integration boundary. If Task 1 cannot identify a supported interface, finish its capability report and stop; do not build a simulated production backend and call it recovery. A missing interface is an external dependency, not an invitation to reverse-engineer a write path.

Task 1 includes a separately authorized disposable experiment. Prepare the exact procedure and scope before requesting that authorization, unless it has already been supplied. Permission to execute the plan does not by itself cover unrelated chats or arbitrary shared-login changes.

After Task 1 passes: Task 2 → Task 3 → Task 4 → Task 5 → Task 6 → Task 7 → Task 8 → Task 9. Use one existing worktree; do not rename its branch. Commit each passing task. Only the transport-specific contract appendix is filled from Task 1 evidence; internal interfaces below are design decisions, not claims about Conductor API names.

## File map

| File | Responsibility |
| --- | --- |
| `docs/feasibility/conductor-background-recovery.md` | Capability evidence, exact transport contract, disposable procedure and results |
| `src/ai_sub_switch/control.py` | Programmatic Conductor protocol, transport implementation and capability checks |
| `src/ai_sub_switch/state.py` | Versioned recovery/attempt tables, migration and durable observation state |
| `src/ai_sub_switch/observer.py` | All-chat discovery, incremental observations and historical baseline |
| `src/ai_sub_switch/scheduler.py` | Account batching, guarded submission and reconciliation |
| `src/ai_sub_switch/service.py` | launchd installation/lifecycle, singleton runner and scheduling loop |
| `src/ai_sub_switch/setup.py` | Restartable account/configuration onboarding |
| `src/ai_sub_switch/status.py` | Human/JSON health views and notification deduplication |
| Existing `domain.py`, `config.py`, `providers.py`, `rules.py`, `cli.py` | Extend shared types, configuration, provider operations, selection and command routing |
| Existing `recovery.py`, `coordinator.py`, `desktop.py` | Retain scoped diagnostics; reuse proven quota classifier; no desktop import in the service path |
| `tests/test_control.py`, `test_state.py`, `test_observer.py`, `test_scheduler.py`, `test_service.py`, `test_setup.py`, `test_status.py`, `test_background_recovery.py` | Tests owned by matching tasks |
| `tests/helpers.py` | Deterministic fake clock/control/provider used by integration tests; no real account calls |

## Task 1: Establish the standalone recovery contract

**Execution result (2026-11-26):** The supported standalone retry interface could not be established. See the [capability report](../../feasibility/conductor-background-recovery.md). Execution stopped under this plan's architecture gate. The existing Accessibility-based account switch and retry path remains implemented and has recorded live verification. Automatic discovery, service management and onboarding are feasible extensions of that path. The official-API and server-side concurrency requirements were design choices introduced in this plan, and their absence does not demonstrate that the original usability goal is impossible. Proceeding with the existing UI backend would retain its foreground/unlock limitation and change this plan's selected recovery architecture.

**Files:** Create `docs/feasibility/conductor-background-recovery.md`; disposable artifacts only under `.context/background-feasibility/`.

**Interfaces:** Produces a documented pass/fail matrix and exact external contract for Task 2: transport/startup/authentication lifecycle, supported versions, session/turn revision, retry inputs, request identity, receipt lookup, replay lineage, completion/quota outcomes, account pickup evidence, and concurrent user-action behavior.

- [x] **Step 1: Review supported local capabilities.** Read current bundled Conductor instructions and official API documentation; inspect tool schemas without invoking mutations. Record sources and versions. Distinguish supported standalone access from tools only exposed to a running agent. Do not copy tokens into evidence.
- [x] **Step 2: Record the control contract or stop.** Identify exact supported read and retry operations, preservation of original input/attachments/model/effort, precondition/cancellation semantics and retry idempotency. Identify how independent-service authentication survives restart. If unsupported, record the missing API requirements and stop Tasks 2–9.
- [ ] **Step 3: Prepare a bounded disposable experiment.** Specify workspace/session IDs, enrolled source/target accounts, affected shared-login scope, original account restoration, expected receipts and failure cleanup. Use an existing confirmed limit or a supported test facility; do not intentionally burn a subscription to manufacture exhaustion. Request live authorization only for this concrete procedure if not already granted.
- [ ] **Step 4: Execute the authorized experiment.** Recover with Conductor unfocused and Accessibility unused. Preserve an attachment and original turn context; prove selected-account pickup by the resumed process, including idle-process reuse. Verify shared-login safety with unrelated Conductor and non-Conductor activity, and the activation race. A second status poll alone is not proof of safe coordination.
- [ ] **Step 5: Exercise submission uncertainty and concurrent actions.** Confirm native deduplication or receipt-based non-replay after a lost response. Race recovery against cancellation/manual retry/new input using disposable work; require server-side preconditions that reject stale submissions. Test app restart and locked Keychain behavior. If an essential semantic cannot be demonstrated, mark the gate failed.
- [x] **Step 6: Publish evidence and commit.** Each gate must have a dated observation, sanitized evidence and pass/fail result. Unavailable evidence is a failure to pass, not a presumed pass. Commit message: `docs: establish background recovery capability gate`. A failed gate is a valid outcome of this task, but is not a completed product.

## Task 2: Implement the supported Conductor control adapter

**Files:** Create `src/ai_sub_switch/control.py`, `tests/test_control.py`, `tests/helpers.py`; modify `src/ai_sub_switch/domain.py`; add transport dependency to `pyproject.toml`/`uv.lock` only if Task 1 establishes one is needed.

**Interfaces:** Define frozen records in `control.py`:

- `Capabilities(version: str, conditional_retry: bool, idempotent_retry: bool, receipt_lookup: bool, verified_account_pickup: bool, transcript_handoff: bool)`.
- `SessionSnapshot(session_id: str, workspace_id: str, repository_id: str, turn_id: str | None, revision: str, model: ModelChoice, state: str, account_id: str | None, eligible: bool)`; normalize state to `running`, `blocked`, `completed`, `cancelled`, `waiting_for_user`, or `unknown`.
- `RetryRequest(request_id: str, session_id: str, source_turn_id: str, expected_revision: str, account_id: str, model: ModelChoice)`.
- `RetryReceipt(request_id: str, session_id: str, replay_turn_id: str, account_id: str | None)`.
- `Control.capabilities() -> Capabilities`, `snapshot(session_id: str) -> SessionSnapshot`, `retry(request: RetryRequest) -> RetryReceipt`, `receipt(request_id: str) -> RetryReceipt | None`, `close() -> None`.
- Typed exceptions `ControlUnavailable`, `UnsupportedControl`, `StaleTurn`, `SubmissionUnknown`. A timeout after dispatch is `SubmissionUnknown`, never an ordinary retryable connection error. `None` from receipt lookup means not yet observed, not proof that nothing was submitted.

- [ ] **Step 1: Write failing contract tests.** `test_retry_preserves_original_turn` asserts transport inputs include the source turn, revision, unchanged model/effort and stable request ID. `test_stale_turn_is_not_retried` asserts `StaleTurn` and exactly one request. `test_timeout_is_unknown_not_resent` asserts `SubmissionUnknown` and one request. `test_missing_capability_disables_recovery` asserts `UnsupportedControl`. `test_receipt_is_not_completion` asserts a receipt alone does not return a completed snapshot.

  Core assertions for the timeout test (the fake transport raises after recording dispatch):
  ```python
  with pytest.raises(SubmissionUnknown):
      control.retry(request)
  assert transport.requests == [request]
  ```
- [ ] **Step 2: Run `uv run --locked pytest tests/test_control.py -q`.** Expect failures for missing adapter behavior, without contacting Conductor.
- [ ] **Step 3: Implement the interfaces against Task 1's exact contract.** Map external values to the records; never emulate native Retry with a guessed prompt. Validate returned session/request/account identities. Put all transport-version knowledge here. Fake transport in `tests/helpers.py` records requests, returns scripted responses and simulates response loss; it must not import desktop automation.
- [ ] **Step 4: Run `uv run --locked pytest tests/test_control.py -q`.** Expect all contract tests passing. Confirm imports work without PyObjC and no test opens a real transport.
- [ ] **Step 5: Commit** adapter, dependency changes if any, and tests with `feat: add supported Conductor recovery control`.

## Task 3: Introduce durable recovery attempts and migrate alpha state

**Files:** Create `src/ai_sub_switch/state.py`, `tests/test_state.py`; modify `src/ai_sub_switch/domain.py`.

**Interfaces:** Keep existing `BlockedTurn` and `ModelChoice`. Add records `Recovery(id: str, source: BlockedTurn, state: str, next_check_at: datetime | None, detail: str)` and `Attempt(id: str, recovery_id: str, ordinal: int, request: RetryRequest, state: str, receipt: RetryReceipt | None)`. `State(path: Path)` is a context manager with:

- `initialize(enabled_at: datetime) -> None`, `enabled_at() -> datetime`.
- `record_observation(session_id: str, cursor: str, blocked: BlockedTurn | None) -> None` atomically persists the cursor and deduplicated failure.
- `cursor(session_id: str) -> str | None`, `pending(now: datetime) -> list[Recovery]`, `inflight() -> list[Attempt]`.
- `begin_attempt(recovery_id: str, request: RetryRequest) -> Attempt` persists submitting intent; unique request ID and at most one in-flight attempt per recovery.
- `record_receipt(attempt_id: str, receipt: RetryReceipt) -> None`, `set_outcome(attempt_id: str, state: str, detail: str) -> None`.
- `defer(recovery_id: str, state: str, next_check_at: datetime | None, detail: str) -> None`, `attempts(recovery_id: str) -> list[Attempt]`.
- `set_paused(paused: bool, session_id: str | None = None) -> None`, `paused(session_id: str | None = None) -> bool`.

- [ ] **Step 1: Write failing persistence tests.** `test_intent_survives_restart` reopens the database and asserts the same request ID remains in `inflight()`. `test_cursor_and_event_commit_together` injects a transaction failure and asserts neither cursor nor recovery advanced. `test_legacy_uncertain_send_is_not_pending` migrates `preparing/submitting/retrying/attention` rows and asserts zero executable attempts. `test_migration_is_repeatable` asserts identical record counts after two opens. `test_replay_lineage_deduplicates` asserts a replay failure maps to its original recovery via receipt lineage.

  Core restart assertions after closing the State that recorded `request`:
  ```python
  with State(path) as reopened:
      assert [a.request.request_id for a in reopened.inflight()] == [request.request_id]
      assert reopened.attempts(recovery.id)[0].state == "submitting"
  ```
- [ ] **Step 2: Run `uv run --locked pytest tests/test_state.py -q`.** Expect missing State implementation failures.
- [ ] **Step 3: Implement versioned tables and transactional migration.** Use schema metadata separate from Conductor's database; retain original alpha rows and create a pre-migration backup. Import terminal rows as historical, uncertain rows as needs-attention, and pending rows requiring fresh validation. Preserve global pause and create the new all-chat enable boundary only on explicit enable. Store replay lineage and event IDs uniquely. Reject newer unknown schemas without mutation. Keep private file permissions and prohibit concurrent legacy runner/service ownership of the existing `live.lock`.
- [ ] **Step 4: Run `uv run --locked pytest tests/test_state.py -q`.** Expect all tests passing, including interrupted migration rollback and reopening preserved alpha state.
- [ ] **Step 5: Commit** with `feat: persist recovery attempts and migrate alpha state`.

## Task 4: Discover all eligible chats and observe incrementally

**Files:** Create `src/ai_sub_switch/observer.py`, `tests/test_observer.py`; modify `recovery.py` only to share the existing quota classifier without changing its existing callers.

**Interfaces:** `Observer(database: Path, control: Control, state: State)` exposes `scan(now: datetime, excluded_repositories: frozenset[str], excluded_sessions: frozenset[str]) -> int` returning eligible observed-chat count, and `reconcile(session_id: str) -> SessionSnapshot`. Use Task 2 snapshots for current eligibility/revision and Task 3 atomic observation persistence. Database access remains read-only; exact query/cursor fields come from Task 1's schema evidence.

- [ ] **Step 1: Write failing observation tests.** `test_failure_between_discovery_scans_is_observed` creates a chat after enable, emits quota before its first scan, and asserts one pending recovery. `test_same_timestamp_events_are_not_skipped` asserts two distinct failures persist. `test_restart_does_not_rebaseline` asserts `enabled_at()` and the durable cursor are unchanged. `test_excluded_or_cancelled_chat_is_not_enqueued` parametrizes hidden/archive/not-ready/excluded/cancelled/completed/superseded states. `test_unknown_account_is_not_current_login` asserts a historical failure retains `account_id is None`.

  For one eligible chat with a failure after enable and before its first scan:
  ```python
  assert observer.scan(now, frozenset(), frozenset()) == 1
  assert len(state.pending(now)) == 1
  observer.scan(now, frozenset(), frozenset())
  assert len(state.pending(now)) == 1
  ```
- [ ] **Step 2: Run `uv run --locked pytest tests/test_observer.py tests/test_recovery.py -q`.** Expect new observation tests to fail; retain existing classifier tests.
- [ ] **Step 3: Implement bounded incremental scans.** Enumerate running and blocked candidates, follow pagination if applicable, and use a stable sequence plus event identity rather than timestamps alone. The first-enable boundary excludes old failures; restarts retain it. Validate all evidence for the current turn, including quota rejection and root terminal failure. Do not impose the old last-500-events limit on correctness. On database replacement/truncation, reconcile identities before rebuilding cursors. Unknown schema stops observation with a clear diagnostic.
- [ ] **Step 4: Run the same tests.** Expect passing tests; include a long turn whose quota rejection lies more than 500 events before its terminal failure and a database replacement case that creates no historical replay.
- [ ] **Step 5: Commit** with `feat: discover and observe Conductor chats automatically`.

## Task 5: Coordinate shared accounts and guarded recovery batches

**Files:** Create `src/ai_sub_switch/scheduler.py`, `tests/test_scheduler.py`; modify `providers.py`, `rules.py`, `domain.py`.

**Interfaces:** Add `ActivationLease` context manager protocol with `activate(account: Account) -> None`; `Cswap.activation_lease(control: Control) -> ActivationLease` uses the proven coordination mechanism from Task 1 and refuses activation when safety is unknown. Keep existing explicit `Cswap.active/usage/activate` for diagnostics. Add `CycleResult(observed: int, submitted: int, waiting: int, attention: int, next_check_at: datetime | None)`; `Scheduler(state: State, observer: Observer, control: Control, provider: Cswap, config: Config).cycle(now: datetime) -> CycleResult`. The service holds the singleton lease; the activation lease protects the external credential race, not merely other copies of aisub.

- [ ] **Step 1: Write failing behavioral tests with fake control/provider and clock.** `test_two_failures_switch_once` asserts activation calls equal `["claude-b"]` and two distinct retry request IDs. `test_second_account_exhaustion_tries_third` asserts account sequence B,C and one original recovery despite replay turn IDs. `test_external_switch_reconciles` asserts no old failure is relabeled. `test_pause_before_submit_sends_nothing` and `test_cancel_race_rejected` assert no accepted retries. `test_unrelated_activity_defers_activation` asserts zero switches. `test_one_waiting_chat_does_not_starve_another` asserts the eligible chat submits. `test_unknown_capacity_never_selected` asserts no retry.

  Fakes expose `activations: list[str]` and `requests: list[RetryRequest]`. For two blocked chats, exhausted A and ready B:
  ```python
  scheduler.cycle(now)
  assert provider.activations == ["claude-b"]
  assert len(control.requests) == 2
  assert len({r.request_id for r in control.requests}) == 2
  assert {r.account_id for r in control.requests} == {"claude-b"}
  ```
- [ ] **Step 2: Run `uv run --locked pytest tests/test_scheduler.py tests/test_rules.py -q`.** Expect new scheduler tests to fail.
- [ ] **Step 3: Implement reconciliation before selection.** Reconcile all submitting/submitted attempts, preserve ambiguous requests, and distinguish accepted/running/completed states. Remove stale recoveries after cancellation, manual retry, archive or supersession. Observe even while paused. Check global and per-session pause immediately before guarded submission.
- [ ] **Step 4: Implement account batching and bounded attempts.** Preserve the existing 60-second capacity freshness rule. Reuse a ready current target before initiating another switch; preserve original-source attribution. After a proven activation, persist the target and use Task 2's precondition for each chat. Revalidate remaining batch members after every submission. Default to at most one attempt per account per capacity epoch, a 30-second minimum between immediate quota-failure attempts, and at most three attempts per recovery in a rolling five-minute interval; then wait and recheck. These intervals are builder choices, adjustable through validated configuration. Reset evidence permits another account epoch; a new replay turn ID does not reset the budget. Wait on earliest quota reset, with bounded exponential backoff for unknown state.
- [ ] **Step 5: Run scheduler/rules tests.** Add assertions for attempt-budget exhaustion, fresh capacity after reset, uncertain send after switch, unknown source account, unchanged model/effort, and stale account data. Expect all passing. Cross-provider requests remain disabled unless configuration and adapter capability both support them; no new handoff implementation is part of this first release.
- [ ] **Step 6: Commit** with `feat: coordinate automatic multi-chat account recovery`.

## Task 6: Install and run one persistent per-user service

**Files:** Create `src/ai_sub_switch/service.py`, `tests/test_service.py`; modify `cli.py`.

**Interfaces:** `ServiceManager(root: Path, executable: Path, config: Path, state: Path)` exposes `install() -> None`, `start() -> None`, `stop() -> None`, `restart() -> None`, `uninstall() -> None`, `health() -> dict`. `run_service(config: Config, state_path: Path, stop_requested: Callable[[], bool]) -> int` constructs observer/control/scheduler, owns `live.lock` and writes heartbeat metadata. Add `aisub daemon` for the LaunchAgent and `aisub service start|stop|restart|uninstall`. `start` installs the plist idempotently if needed.

- [ ] **Step 1: Write failing service tests using injected launchctl execution.** `test_launch_agent_needs_no_session_or_path` asserts an absolute daemon executable, no `--session`, and no dependency on shell PATH. `test_second_runner_cannot_acquire_lease` includes a legacy live runner. `test_stop_preserves_uncertain_attempt` asserts pending intent survives shutdown. `test_app_absent_waits_without_open` asserts no app launch. `test_uninstall_keeps_state_and_credentials` asserts both remain. `test_restart_reconciles_before_send` asserts receipt lookup precedes any retry.

  Inspect the generated plist with `plistlib.load`:
  ```python
  assert Path(plist["ProgramArguments"][0]).is_absolute()
  assert "daemon" in plist["ProgramArguments"]
  assert "--session" not in plist["ProgramArguments"]
  assert plist["RunAtLoad"] is True
  assert plist["KeepAlive"] is True
  ```
- [ ] **Step 2: Run `uv run --locked pytest tests/test_service.py -q`.** Expect failures for missing service functions.
- [ ] **Step 3: Implement lifecycle and daemon.** Use `~/Library/LaunchAgents/com.ai-sub-switch.agent.plist`, the existing application-support state root, a per-user GUI launchd domain, stable absolute paths, and RunAtLoad/KeepAlive. Use a logging handler with 1 MiB rotation and three backups. Wake on bounded loop intervals; use monotonic time for delays and UTC for persisted deadlines. SIGTERM stops starting mutations and leaves submitted intent for reconciliation. No desktop or Accessibility construction on this path. Reconnection/locked Keychain states wait with backoff; wake reconciles before selection. Do not automatically launch Conductor.
- [ ] **Step 4: Run service tests.** Include stale heartbeat reporting, launchctl failure, reboot-style restart, wall-clock change and wake after a missed quota reset. Expect passing tests without installing a real LaunchAgent in CI.
- [ ] **Step 5: Commit** with `feat: manage persistent background recovery service`.

## Task 7: Unify package installation, account commands and setup

**Files:** Create `src/ai_sub_switch/setup.py`, `tests/test_setup.py`; modify `config.py`, `domain.py`, `providers.py`, `cli.py`, `pyproject.toml`, `uv.lock`, `examples/config.toml`, `tests/test_config.py`.

**Interfaces:** Extend Config with defaults preserving existing constructors: `excluded_repositories: frozenset[str] = frozenset()`, `excluded_sessions: frozenset[str] = frozenset()`, `cross_provider: bool = False`, `attempt_min_interval_seconds: int = 30`, `attempt_budget_count: int = 3`, `attempt_budget_window_seconds: int = 300`. Reject nonpositive interval/budget values and booleans masquerading as integers. Add `Cswap.enrolled() -> tuple[Account, ...]`, `Cswap.enroll(label: str) -> Account`, `resolve_cswap() -> Path`. `setup(config_path: Path, service: ServiceManager, interactive: bool) -> int` owns restartable onboarding; normal provider authentication remains interactive and is never scripted with passwords. Account removal edits rotation membership only.

- [ ] **Step 1: Write failing setup tests.** `test_setup_imports_real_accounts_only` asserts no placeholder aliases. `test_setup_rerun_preserves_custom_config` asserts existing order/mappings/exclusions survive unchanged. `test_interrupted_login_does_not_enable_service` asserts service start count zero. `test_remove_account_does_not_delete_credentials` asserts zero backend deletion calls. `test_alias_change_retains_verified_identity` asserts no duplicate account or guessed match. `test_empty_path_resolves_managed_backend` asserts executable belongs to the installation. `test_unsupported_control_prevents_enable` asserts no service start.

  Managed entry-point resolution in an installed environment:
  ```python
  monkeypatch.setenv("PATH", "")
  assert resolve_cswap().is_absolute()
  assert resolve_cswap().parent == Path(sys.executable).parent
  ```
- [ ] **Step 2: Run `uv run --locked pytest tests/test_setup.py tests/test_config.py -q`.** Expect new interface failures.
- [ ] **Step 3: Package and expose account management.** Start from the currently integrated claude-swap 1.2.0 contract and verify that its enrollment/JSON operations meet these interfaces; select and pin another version only with adapter contract tests. Resolve the installed entry point beside the current interpreter, with an explicit diagnostic override. Install runtime macOS/account dependencies through the primary package on Darwin; retain the macos extra as a compatibility alias if necessary. Do not require a separate global cswap install or run its autoswitch loop. Do not assume API-key accounts or file-backed credentials are valid subscription enrollment.
- [ ] **Step 4: Implement atomic config upgrades and setup.** Read schema 1; write schema 2 with a backup using a TOML-preserving writer if editing existing configuration. Preserve comments/custom values, permissions and unknown newer schema by refusing destructive rewrites. Pause/quiesce the service for configuration-changing account login and reconcile external identity changes afterwards. A cancelled setup does not change the existing service-enabled preference. Guide import/login, verify identities and storage, show scope/fallback choices, then enable/start only after the user's setup opt-in. Empty/noninteractive input must not silently enable automation.
- [ ] **Step 5: Add CLI routing.** Implement `setup`, `accounts add/list/remove`, `pause [--session ID]`, `resume [--session ID]`, and `recover --existing --session ID` for explicit existing-work enrollment. Existing recovery still requires supported control and source validation. Configuration exposes repository/session exclusions. Keep old scoped run/test commands clearly marked diagnostic.
- [ ] **Step 6: Run setup/config/provider tests and update lockfile.** Expect all passing, including malformed enrollment JSON, Keychain access denied, duplicate identities and configuration changed during setup. Verify adding a dependency did not remove Python 3.12 support.
- [ ] **Step 7: Commit** with `feat: unify account onboarding and service setup`.

## Task 8: Expose health, actionable status and quiet notifications

**Files:** Create `src/ai_sub_switch/status.py`, `tests/test_status.py`; modify `cli.py`, `service.py`, `state.py`, `README.md`.

**Interfaces:** `build_status(state: State, service_health: dict, now: datetime) -> dict`, `render_status(report: dict) -> str`, `notify_attention(key: str, message: str, now: datetime) -> bool`. Add `State.health() -> dict`/`set_health(values: dict) -> None` for persisted heartbeat/observed count/account freshness and notification deduplication metadata. `aisub status --json` emits the structured report; default is concise human text. `doctor` checks transport/schema/version/account storage/service paths without changing login or chats.

- [ ] **Step 1: Write failing status tests.** `test_stale_heartbeat_is_not_healthy` asserts a stopped process is not reported as monitoring. `test_receipt_is_not_task_complete` distinguishes submitted/running/completed. `test_waiting_reason_names_next_action` covers all-exhausted/reset time, unlock, sign-in, incompatible transport and ambiguous send. `test_notifications_are_deduplicated` asserts one notification per unchanged issue in fifteen minutes. `test_status_redacts_credentials` asserts token/credential fields and transcript content are absent.

  With a fake notification sink and fresh deduplication state:
  ```python
  assert notify_attention("reauth:claude-b", "Sign in to Claude B", now) is True
  assert notify_attention("reauth:claude-b", "Sign in to Claude B", now) is False
  ```
- [ ] **Step 2: Run `uv run --locked pytest tests/test_status.py -q`.** Expect new status tests to fail.
- [ ] **Step 3: Implement views and attention notifications.** Reuse a supported local notification mechanism; failure to notify must not affect recovery and must remain visible in status. Persist deduplication across restarts. Normal recoveries are quiet. Provide observed scope/count, current account, quota freshness, request/receipt state and reset times. Status remains usable when Conductor/backend is unavailable.
- [ ] **Step 4: Rewrite the README quick start.** Lead with one package install and `aisub setup`; explain automatic discovery, service controls and exceptional attention states. Move UUID-based commands to diagnostics. State the remaining Python/tool-installer prerequisite, supported Conductor versions and any locked-Keychain limitation accurately. Do not promise Codex-trigger recovery, self-contained installation or cross-provider recovery before they are verified.
- [ ] **Step 5: Run status tests and inspect example output.** Expect passing tests and readable empty, healthy, waiting and needs-attention states. Commit with `feat: report background recovery health and attention`.

## Task 9: Verify the integrated service and release path

**Files:** Create `tests/test_background_recovery.py`; modify `.github/workflows/ci.yml`, `docs/releasing.md`, `docs/feasibility/conductor-background-recovery.md`, `CHANGELOG.md`.

**Interfaces:** Compose real State/Observer/Scheduler with fake control/provider/clock from earlier tasks. CI never manipulates live credentials or installs a persistent user service. Live acceptance uses the approved disposable procedure from Task 1, with renewed authorization only if the scope changes.

- [ ] **Step 1: Add end-to-end failure-injection tests.** `test_two_chats_rotate_and_complete` asserts one switch, two accepted retries and eventual completion. `test_crash_matrix_never_duplicates` parametrizes before intent, after intent, after dispatch, before receipt persistence and after receipt. `test_sleep_wake_discovers_new_failure` asserts no failure missed while stopped. `test_manual_actions_win` covers cancellation, manual retry, new turn, archive and pause. `test_capacity_epochs_bound_rotation` exercises B exhaustion, C success, exhausted-all wait and reset recovery.
- [ ] **Step 2: Run `uv run --locked pytest tests/test_background_recovery.py -q`.** If failures expose defects, fix the owning component and add the corresponding focused regression before rerunning the integrated scenario.
- [ ] **Step 3: Run the full existing validation set.** `uv run --locked pytest -q`; `uv run --locked ruff check src tests`; `uv run --locked ruff format --check src tests`; `uv build --no-sources`; `uvx --from twine twine check --strict dist/*`. Expect zero test/lint/format failures and valid distribution metadata. Run from a clean dist directory so stale wheels do not mask packaging mistakes.
- [ ] **Step 4: Extend clean-wheel CI.** Install the wheel without a separate cswap installation. Check help, offline configuration validation, managed backend resolution under an empty PATH, status with no daemon, and missing-Conductor diagnostics. Preserve macOS/Python 3.12 CI; no real service start, account enrollment or live retry.
- [ ] **Step 5: Execute authorized live acceptance.** Install from the built wheel into a stable disposable environment, start the service, discover a new disposable chat automatically, switch/retry with another app foregrounded, verify account pickup and exact receipt, restart/reconcile, then test wake/lock behavior within approved scope. Stop/uninstall the test service, restore the recorded account if safe and authorized, and retain sanitized evidence. An unavailable live scenario remains unverified and blocks the associated product claim.
- [ ] **Step 6: Update release notes and commit** with `test: verify unattended recovery lifecycle`. Record the exact tested Conductor/backend versions, limitations and install commands. Publish/deploy only when separately requested; a self-contained signed macOS installer remains a subsequent packaging milestone.

## Plan self-review

- Spec coverage: feasibility and programmatic transport (1–2), durable attempts/migration (3), automatic discovery (4), safe account rotation/concurrency (5), lifecycle (6), install/setup/account UX (7), status/notifications (8), integrated/live acceptance (9).
- Existing UI recovery is retained only for diagnostics and never silently selected by the daemon.
- Unknown external transport details are a named stop gate with a defined evidence deliverable, not invented API calls.
- Cross-provider fallback, Codex-trigger recovery and a signed standalone installer are explicitly outside the initial service deliverable; no existing fallback is implicitly activated on upgrade.
- Internal interface names above are shared contracts. Task 1 may require revising the transport mapping, but changing these contracts requires updating dependent task interfaces/tests together.
- No implementation, dependency installation, live account change or chat mutation was performed while writing this plan.
