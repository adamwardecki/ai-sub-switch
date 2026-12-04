from dataclasses import replace

from test_capability_selection import (
    ALTERNATE,
    CLAUDE,
    CODEX,
    DESTINATION,
    NOW,
    SOURCE,
    TURN,
    Backend,
    Host,
    config,
)

from ai_sub_switch.contracts import Capabilities, PreparedAction, Receipt
from ai_sub_switch.probe import Probe

PROBES = {"detect": Probe(True), "retry": Probe(True), "codex": Probe(True)}


class ObservingHost(Host):
    instance_id = TURN.host_instance

    def __init__(self, caps):
        super().__init__(caps)
        self.submitted = []
        self.accept = True
        self.busy_state = False
        self.receipt = True
        self.moved_on = False

    def observe(self, since):
        return (TURN,)

    def settled(self, key):
        return self.moved_on

    def revalidate(self, turn):
        return self.accept

    def busy(self, scope_id):
        return self.busy_state

    def prepare(self, intent):
        session = (
            TURN.session_id if intent.candidate.action == "retry" else "destination"
        )
        return PreparedAction(intent.id, session)

    def refresh_retry(self, intent):
        return self.prepare(intent)

    def submit(self, intent, prepared):
        self.submitted.append(intent)

    def reconcile(self, intent):
        if not self.receipt or intent not in self.submitted:
            return None
        retry = intent.candidate.action == "retry"
        return Receipt(
            intent.id,
            TURN.session_id if retry else "destination",
            TURN.workspace_id,
            TURN.turn_id,
            None if retry else "attached",
            CLAUDE if retry else CODEX,
            "sent",
        )


class ActivatingBackend(Backend):
    def __init__(self):
        self.activated = []

    def active(self, scope_id):
        return self.activated[-1] if self.activated else SOURCE.id

    def activate(self, account, binding):
        self.activated.append(account.id)


def run_tick(path, host, cfg, claude, codex):
    from ai_sub_switch.coordinator import tick_hosts
    from ai_sub_switch.operations import OperationGate
    from ai_sub_switch.queue import Queue

    with Queue(path / "state") as queue:
        gate = OperationGate(path / "lock", queue.has_uncertain)
        return tick_hosts(
            [host], {"claude": claude, "codex": codex}, cfg, queue, gate, NOW
        )


def test_independent_provider_handoff_does_not_mutate_claude(tmp_path):
    host = ObservingHost(Capabilities(True, True))
    claude = ActivatingBackend()
    cfg = replace(config(), handoff_consent=frozenset({"codex"}))
    run_tick(tmp_path, host, cfg, claude, Backend())
    assert [i.candidate.account for i in host.submitted] == [DESTINATION]
    assert not claude.activated


def test_unknown_busy_state_blocks_shared_login_mutation(tmp_path):
    host = ObservingHost(Capabilities(same_chat_retry=True))
    host.busy_state = None
    claude = ActivatingBackend()
    run_tick(tmp_path, host, config(), claude, Backend())
    assert not claude.activated
    assert not host.submitted


def test_retry_activates_other_account_and_refuses_to_duplicate_uncertain_send(
    tmp_path,
):
    host = ObservingHost(Capabilities(same_chat_retry=True))
    host.receipt = False
    claude = ActivatingBackend()
    for _ in range(2):
        run_tick(tmp_path, host, config(), claude, Backend())
    assert claude.activated == [ALTERNATE.id]
    assert len(host.submitted) == 1


def test_same_chat_retry_waits_for_restart_after_recording_activation(tmp_path):
    from ai_sub_switch.coordinator import tick_hosts
    from ai_sub_switch.operations import OperationGate
    from ai_sub_switch.queue import Queue

    steps = []
    claude = ActivatingBackend()

    class RestartingHost(ObservingHost):
        def refresh_retry(self, intent):
            assert claude.active("profile") == ALTERNATE.id
            assert queue.get("active") == ALTERNATE.id
            assert queue.get("account_since") == NOW.isoformat()
            steps.append("restart")
            return super().refresh_retry(intent)

        def submit(self, intent, prepared):
            steps.append("retry")
            super().submit(intent, prepared)

    host = RestartingHost(Capabilities(same_chat_retry=True))
    with Queue(tmp_path / "state") as queue:
        tick_hosts(
            [host],
            {"claude": claude},
            config(),
            queue,
            OperationGate(tmp_path / "lock", queue.has_uncertain),
            NOW,
        )
    assert steps == ["restart", "retry"]


def test_failed_restart_holds_the_turn_without_recording_a_send(tmp_path):
    from ai_sub_switch.queue import Queue

    class UnconfirmedRestart(ObservingHost):
        def refresh_retry(self, intent):
            raise RuntimeError("Restart not confirmed")

    host = UnconfirmedRestart(Capabilities(same_chat_retry=True))
    claude = ActivatingBackend()
    result = run_tick(tmp_path, host, config(), claude, Backend())
    assert result[host.instance_id] == "Claude restart could not be confirmed"
    assert not host.submitted
    with Queue(tmp_path / "state") as queue:
        assert not queue.has_uncertain()
        assert queue.db.execute(
            "SELECT state, submitted_at FROM recovery"
        ).fetchone() == (
            "attention",
            None,
        )


def test_held_turn_is_released_once_the_chat_moves_on(tmp_path):
    from ai_sub_switch.queue import Queue

    class UnconfirmedRestart(ObservingHost):
        def refresh_retry(self, intent):
            raise RuntimeError("Restart not confirmed")

    host = UnconfirmedRestart(Capabilities(same_chat_retry=True))
    claude = ActivatingBackend()
    run_tick(tmp_path, host, config(), claude, Backend())
    run_tick(tmp_path, host, config(), claude, Backend())
    with Queue(tmp_path / "state") as queue:
        assert queue.db.execute("SELECT state FROM recovery").fetchone() == (
            "attention",
        )

    host.moved_on = True
    run_tick(tmp_path, host, config(), claude, Backend())
    with Queue(tmp_path / "state") as queue:
        assert queue.db.execute("SELECT state, detail FROM recovery").fetchone() == (
            "cancelled",
            "The chat moved on after recovery was held",
        )
        assert not queue.pending()
    assert not host.submitted


def test_settled_check_ignores_turns_that_are_not_held(tmp_path):
    host = ObservingHost(Capabilities(same_chat_retry=True))
    host.moved_on = True
    checked = []
    host.settled = lambda key: checked.append(key) or True
    run_tick(tmp_path, host, config(), ActivatingBackend(), Backend())
    assert not checked
    assert len(host.submitted) == 1


def test_retry_quota_failure_keeps_original_attempt_budget(tmp_path):
    from datetime import timedelta

    from ai_sub_switch.coordinator import tick_hosts
    from ai_sub_switch.operations import OperationGate
    from ai_sub_switch.queue import Queue, recovery_key

    replay = replace(
        TURN,
        turn_id="replayed-turn",
        event_id="next-limit",
        account_id=ALTERNATE.id,
        observed_at=NOW + timedelta(seconds=1),
    )

    class RateLimitedRetry(ObservingHost):
        def observe(self, since):
            return (replay,) if self.submitted else (TURN,)

        def reconcile(self, intent):
            receipt = super().reconcile(intent)
            if receipt and intent.key.turn_id == TURN.turn_id:
                return replace(receipt, destination_turn=replay.turn_id)
            return receipt

    host = RateLimitedRetry(Capabilities(same_chat_retry=True))
    claude = ActivatingBackend()
    with Queue(tmp_path / "state") as queue:
        gate = OperationGate(tmp_path / "lock", queue.has_uncertain)
        for now in (NOW, replay.observed_at):
            tick_hosts([host], {"claude": claude}, config(), queue, gate, now)
        assert [intent.origin_key for intent in host.submitted] == [
            recovery_key(TURN)
        ] * 2


def test_recovery_accepts_live_reads_completed_after_tick_started(tmp_path):
    from datetime import timedelta

    from ai_sub_switch.coordinator import tick_hosts
    from ai_sub_switch.operations import OperationGate
    from ai_sub_switch.queue import Queue

    current = NOW

    class LiveHost(ObservingHost):
        def binding(self, account):
            nonlocal current
            current += timedelta(milliseconds=20)
            return replace(super().binding(account), verified_at=current)

    class LiveClaude(ActivatingBackend):
        def usage(self, account, binding):
            nonlocal current
            current += timedelta(milliseconds=60)
            status = "exhausted" if account == SOURCE else "ready"
            return replace(
                super().usage(account, binding), state=status, observed_at=current
            )

    host = LiveHost(Capabilities(same_chat_retry=True))
    claude = LiveClaude()
    with Queue(tmp_path / "state") as queue:
        gate = OperationGate(tmp_path / "lock", queue.has_uncertain)
        result = tick_hosts(
            [host],
            {"claude": claude},
            config(),
            queue,
            gate,
            NOW,
            clock=lambda: current,
        )
        assert result == {host.instance_id: "Claude retry sent in Conductor"}
        assert claude.activated == [ALTERNATE.id]


def test_uncertain_cross_provider_send_is_not_replayed_after_restart(tmp_path):
    host = ObservingHost(Capabilities(True, True))
    host.receipt = False
    cfg = replace(config(), handoff_consent=frozenset({"codex"}))
    claude = ActivatingBackend()
    result = run_tick(tmp_path, host, cfg, claude, Backend())
    assert result[host.instance_id] == "Submission is unconfirmed"

    restarted = ObservingHost(Capabilities(True, True))
    result = run_tick(tmp_path, restarted, cfg, claude, Backend())
    assert result["recovery"] == "A previous recovery needs confirmation"
    assert not restarted.submitted
    assert not claude.activated


def test_conductor_chat_settles_only_on_a_newer_turn_or_when_it_goes_away(
    tmp_path,
):
    import sqlite3

    from ai_sub_switch.adapters.conductor_retry import ConductorRetryAdapter
    from ai_sub_switch.queue import recovery_key

    path = tmp_path / "conductor.db"
    with sqlite3.connect(path) as db:
        db.executescript(
            """
            CREATE TABLE workspaces (local_id, state);
            CREATE TABLE sessions (id, workspace_id, status, is_hidden);
            CREATE TABLE session_messages (
                session_id, role, turn_id, sent_at, created_at
            );
            """
        )
        db.execute("INSERT INTO workspaces VALUES (?, 'ready')", (TURN.workspace_id,))
        db.execute(
            "INSERT INTO sessions VALUES (?, ?, 'working', 0)",
            (TURN.session_id, TURN.workspace_id),
        )
        db.execute(
            "INSERT INTO session_messages VALUES (?, 'user', ?, '2026-01-01T00:00', '')",
            (TURN.session_id, TURN.turn_id),
        )
    adapter = ConductorRetryAdapter(TURN.host_instance, path, None, None, None, PROBES)
    key = recovery_key(TURN)

    def update(sql, *args):
        with sqlite3.connect(path) as db:
            db.execute(sql, args)

    # Still working on the held turn, or only an unsent draft: not settled.
    assert adapter.settled(key) is False
    update(
        "INSERT INTO session_messages VALUES (?, 'user', 'draft', NULL, '2026-01-02')",
        TURN.session_id,
    )
    assert adapter.settled(key) is False
    update(
        "INSERT INTO session_messages VALUES (?, 'user', 'newer', '2026-01-02T00:00', '')",
        TURN.session_id,
    )
    assert adapter.settled(key) is True
    update("DELETE FROM session_messages WHERE turn_id != ?", TURN.turn_id)
    update("UPDATE workspaces SET state='archived'")
    assert adapter.settled(key) is True
    update("UPDATE workspaces SET state='ready'")
    update("UPDATE sessions SET is_hidden=1")
    assert adapter.settled(key) is True
    update("DELETE FROM sessions")
    assert adapter.settled(key) is True
