from datetime import UTC, datetime, timedelta
from pathlib import Path

from ai_sub_switch.contracts import Binding
from ai_sub_switch.domain import Account, Availability
from ai_sub_switch.operations import OperationGate

NOW = datetime(2026, 11, 27, tzinfo=UTC)


class Claude:
    def __init__(self, active_state="exhausted", age=0):
        self.active_state = active_state
        self.age = age
        self.current = "first"
        self.switches = []

    def active(self, scope):
        return self.current

    def binding(self, account):
        return Binding(
            "claude", account.id, "default", Path("/runtime"), "default", NOW
        )

    def usage_many(self, accounts):
        return {
            account.id: Availability(
                account.id,
                self.active_state if account.id == self.current else "ready",
                None,
                NOW - timedelta(seconds=self.age),
                "",
            )
            for account in accounts
        }

    def fresh_for(self, account):
        return timedelta(minutes=5)

    def activate(self, account, binding):
        self.switches.append(account.id)
        self.current = account.id


ACCOUNTS = (
    Account("first", "First", "claude", "first", True),
    Account("second", "Second", "claude", "second", True),
)


def run(tmp_path, backend, **kwargs):
    from ai_sub_switch.standalone import tick_standalone

    return tick_standalone(
        ACCOUNTS,
        backend,
        OperationGate(tmp_path / "gate"),
        NOW,
        paused=lambda: False,
        busy=kwargs.pop("busy", lambda: False),
        **kwargs,
    )


def test_standalone_switches_only_after_confirmed_exhaustion(tmp_path):
    ready = Claude("ready")
    run(tmp_path, ready)
    assert ready.switches == []
    exhausted = Claude()
    run(tmp_path, exhausted)
    assert exhausted.switches == ["second"]


def test_standalone_does_not_switch_with_stale_usage_or_unknown_busy_state(tmp_path):
    stale = Claude(age=301)
    run(tmp_path, stale)
    assert stale.switches == []
    exhausted = Claude()
    run(tmp_path, exhausted, busy=lambda: None)
    assert exhausted.switches == []


def test_standalone_accepts_quota_probed_after_tick_started(tmp_path):
    current = NOW

    class LiveClaude(Claude):
        def usage_many(self, accounts):
            nonlocal current
            current += timedelta(seconds=2)
            return {
                key: Availability(value.account_id, value.state, None, current, "")
                for key, value in super().usage_many(accounts).items()
            }

    backend = LiveClaude()
    result = run(tmp_path, backend, clock=lambda: current)
    assert result == "Claude account switched"
    assert backend.switches == ["second"]
