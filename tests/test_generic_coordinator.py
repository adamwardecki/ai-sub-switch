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


class ObservingHost(Host):
    instance_id = TURN.host_instance

    def __init__(self, caps):
        super().__init__(caps)
        self.submitted = []
        self.accept = True
        self.busy_state = False
        self.receipt = True

    def observe(self, since):
        return (TURN,)

    def revalidate(self, turn):
        return self.accept

    def busy(self, scope_id):
        return self.busy_state

    def prepare(self, intent):
        session = (
            TURN.session_id if intent.candidate.action == "retry" else "destination"
        )
        return PreparedAction(intent.id, session)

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
        assert result == {host.instance_id: "Recovery recorded by host"}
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
