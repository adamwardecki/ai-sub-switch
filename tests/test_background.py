from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_sub_switch import coordinator
from ai_sub_switch.desktop import DesktopUnavailable
from ai_sub_switch.domain import Account, Availability, BlockedTurn, Config, ModelChoice
from ai_sub_switch.recovery import Queue


class Environment:
    def __init__(self):
        self.now = datetime.now(UTC)
        self.active_account = "a"
        self.unlocked = True
        self.foreground = True
        self.busy_work = False
        self.sent = []
        self.switches = []
        self.turns = {
            s: BlockedTurn(
                "w",
                s,
                "t-" + s,
                "e-" + s,
                "a",
                ModelChoice("claude", "sonnet-5-5-1m", "high"),
                self.now,
                None,
            )
            for s in ("one", "two")
        }
        accounts = tuple(Account(a, a, "claude", a, True) for a in ("a", "b"))
        self.config = Config(accounts, ("a", "b"), (), Path("unused"))
        self.desktop = SimpleNamespace(
            unlocked=lambda: self.unlocked, front=self.front, require=self.front
        )
        self.observer = SimpleNamespace(
            sessions=lambda: list(self.turns),
            blocked=self.blocked,
            busy=lambda: self.busy_work,
            retry_cursor=lambda _: 20,
            retry_receipt=lambda s, *_: s in self.sent,
        )
        self.provider = SimpleNamespace(
            active=lambda _: self.active_account,
            usage=lambda _: {
                a: Availability(a, state, None, datetime.now(UTC), "")
                for a, state in [("a", "exhausted"), ("b", "ready")]
            },
            activate=self.activate,
        )
        self.handoff = SimpleNamespace(
            prepare_retry=lambda _: None,
            restart_retry=lambda _: None,
            submit_retry=lambda t: self.sent.append(t.session_id),
        )

    def front(self):
        if not self.foreground or not self.unlocked:
            raise DesktopUnavailable("Waiting for foreground/unlock")
        return 1

    def blocked(self, session, since, account):
        turn = self.turns.get(session)
        return (
            replace(turn, account_id=account)
            if turn and turn.observed_at >= since
            else None
        )

    def activate(self, target, _):
        self.active_account = target.id
        self.switches.append(target.id)

    def cycle(self, queue, live=True):
        return coordinator.tick_all(
            queue,
            self.config,
            self.now - timedelta(seconds=1),
            self.observer,
            self.provider,
            self.desktop,
            self.handoff,
            live=live,
        )


def test_discovers_two_chats_and_switches_once(tmp_path):
    env = Environment()
    with Queue(tmp_path / "state") as queue:
        env.cycle(queue)
        env.cycle(queue)
        assert env.switches == ["b"]
        assert env.sent == ["one", "two"]
        assert [r["state"] for r in queue.status()] == ["verified", "verified"]


@pytest.mark.parametrize("condition", ["locked", "background", "paused", "busy"])
def test_observation_continues_while_recovery_waits(tmp_path, condition):
    env = Environment()
    env.unlocked = condition != "locked"
    env.foreground = condition != "background"
    env.busy_work = condition == "busy"
    with Queue(tmp_path / "state") as queue:
        queue.set("active", "a")
        if condition == "paused":
            queue.set("paused", "1")
        env.cycle(queue)
        assert len(queue.pending()) == 2
        assert env.sent == env.switches == []
        env.unlocked = env.foreground = True
        env.busy_work = False
        queue.set("paused", "0")
        env.cycle(queue)
        assert env.sent == ["one", "two"]


def test_restart_reconciles_uncertain_send_without_replaying(tmp_path):
    env = Environment()
    path = tmp_path / "state"
    with Queue(path) as queue:
        queue.add(env.turns["one"])
        queue.transition(env.turns["one"], "pending", "retrying", "20")
    with Queue(path) as queue:
        env.cycle(queue)
        assert env.sent == ["two"]
        assert (
            next(r for r in queue.status() if r["session"] == "one")["state"]
            == "retrying"
        )


def test_external_login_change_does_not_relabel_queued_failures(tmp_path):
    env = Environment()
    with Queue(tmp_path / "state") as queue:
        env.cycle(queue, live=False)
        env.active_account = "b"
        env.cycle(queue)
        assert env.sent == []
        assert all(r["state"] == "attention" for r in queue.status())


def test_cancelled_chat_is_removed_while_other_chat_recovers(tmp_path):
    env = Environment()
    with Queue(tmp_path / "state") as queue:
        env.cycle(queue, live=False)
        del env.turns["one"]
        env.cycle(queue)
        assert env.sent == ["two"]
        assert queue.status()[0]["state"] == "cancelled"


def test_pause_during_preparation_prevents_switch_and_submit(tmp_path):
    env = Environment()
    with Queue(tmp_path / "state") as queue:
        env.handoff.prepare_retry = lambda _: queue.set("paused", "1")
        env.cycle(queue)
        assert env.sent == env.switches == []


def test_old_failures_are_ignored_but_new_chat_is_discovered(tmp_path):
    env = Environment()
    env.turns["one"] = replace(
        env.turns["one"], observed_at=env.now - timedelta(hours=1)
    )
    with Queue(tmp_path / "state") as queue:
        env.cycle(queue)
        env.turns["three"] = replace(
            env.turns["two"],
            session_id="three",
            turn_id="new",
            observed_at=datetime.now(UTC),
        )
        env.cycle(queue)
        assert env.sent == ["two", "three"]


def test_run_without_session_uses_durable_global_baseline(tmp_path):
    from ai_sub_switch.cli import observation_baseline, parser

    args = parser().parse_args(["run", "--once"])
    assert args.session is None
    path = tmp_path / "state"
    with Queue(path) as queue:
        baseline = observation_baseline(queue, None, False)
    with Queue(path) as queue:
        assert observation_baseline(queue, None, True) == baseline


def test_repeated_failures_have_a_persisted_budget(tmp_path):
    env = Environment()
    env.turns.pop("two")
    path = tmp_path / "state"
    for index in range(4):
        env.turns["one"] = replace(
            env.turns["one"], turn_id=f"replay-{index}", observed_at=datetime.now(UTC)
        )
        with Queue(path) as queue:
            env.cycle(queue)
    assert env.sent == ["one", "one", "one"]
    with Queue(path) as queue:
        assert len(queue.pending()) == 1


def test_source_model_change_during_preparation_cancels_recovery(tmp_path):
    env = Environment()
    env.turns.pop("two")

    def change_model(_):
        env.turns["one"] = replace(
            env.turns["one"], source=ModelChoice("claude", "opus-5-5-1m", "high")
        )

    env.handoff.prepare_retry = change_model
    with Queue(tmp_path / "state") as queue:
        env.cycle(queue)
        assert env.sent == env.switches == []
        assert queue.status()[0]["state"] == "cancelled"


def test_superseded_attention_does_not_block_a_new_turn(tmp_path):
    env = Environment()
    env.turns.pop("two")
    with Queue(tmp_path / "state") as queue:
        queue.add(env.turns["one"])
        queue.transition(env.turns["one"], "pending", "attention", "Old login change")
        env.turns["one"] = replace(env.turns["one"], turn_id="new-user-turn")
        env.cycle(queue)
        assert env.sent == ["one"]
        assert [r["state"] for r in queue.status()] == ["cancelled", "verified"]


def test_first_start_locked_defers_identity_until_unlock(tmp_path):
    env = Environment()
    env.unlocked = False
    with Queue(tmp_path / "state") as queue:
        env.cycle(queue)
        assert len(queue.pending()) == 2
        env.unlocked = True
        env.cycle(queue)
        assert env.sent == ["one", "two"]


def test_batch_reuses_ready_account_whose_reading_predates_source_failure(tmp_path):
    env = Environment()
    env.provider.usage = lambda _: {
        a: Availability(a, state, None, env.now - timedelta(seconds=30), "")
        for a, state in [("a", "exhausted"), ("b", "ready")]
    }
    with Queue(tmp_path / "state") as queue:
        env.cycle(queue)
        assert env.switches == ["b"]
        assert env.sent == ["one", "two"]


@pytest.mark.parametrize("state", ["attention", "preparing"])
def test_old_unsent_recovery_clears_when_chat_is_no_longer_blocked(tmp_path, state):
    env = Environment()
    with Queue(tmp_path / "state") as queue:
        queue.add(env.turns["one"])
        queue.transition(env.turns["one"], "pending", state, "old")
        del env.turns["one"]
        env.cycle(queue, live=False)
        assert queue.status()[0]["state"] == "cancelled"


def test_recheck_releases_current_attention_but_preserves_source(tmp_path):
    env = Environment()
    env.turns.pop("two")
    with Queue(tmp_path / "state") as queue:
        queue.add(env.turns["one"])
        queue.transition(
            env.turns["one"],
            "pending",
            "attention",
            "Claude login changed outside recovery",
        )
        queue.set("recheck:one", "t-one")
        env.active_account = "b"
        env.cycle(queue)
        assert env.sent == ["one"]
        assert queue.get("recheck:one") is None
        assert queue.status()[0]["state"] == "verified"


@pytest.mark.parametrize("state", ["retrying", "submitting"])
def test_recheck_cannot_rearm_uncertain_submission(tmp_path, state):
    env = Environment()
    env.turns.pop("two")
    env.observer.receipt = lambda *_: False
    with Queue(tmp_path / "state") as queue:
        queue.add(env.turns["one"])
        queue.transition(
            env.turns["one"],
            "pending",
            state,
            "20" if state == "retrying" else "destination:marker",
        )
        queue.set("recheck:one", "t-one")
        env.cycle(queue)
        assert not env.sent
        assert queue.status()[0]["state"] == state


def test_old_recheck_does_not_authorize_different_turn(tmp_path):
    env = Environment()
    env.turns.pop("two")
    with Queue(tmp_path / "state") as queue:
        queue.add(env.turns["one"])
        queue.transition(
            env.turns["one"],
            "pending",
            "attention",
            "Claude login changed outside recovery",
        )
        queue.set("recheck:one", "different-turn")
        env.cycle(queue)
        assert not env.sent
        assert queue.status()[0]["state"] == "attention"


@pytest.mark.parametrize("state", ["retrying", "submitting"])
def test_cleanup_preserves_uncertain_send_when_chat_moves_on(tmp_path, state):
    env = Environment()
    env.observer.receipt = lambda *_: False
    with Queue(tmp_path / "state") as queue:
        queue.add(env.turns["one"])
        queue.transition(
            env.turns["one"],
            "pending",
            state,
            "20" if state == "retrying" else "destination:marker",
        )
        env.turns.clear()
        env.cycle(queue)
        assert queue.status()[0]["state"] == state
        assert env.sent == []


def test_finished_history_does_not_wait_for_unlock(tmp_path):
    env = Environment()
    with Queue(tmp_path / "state") as queue:
        queue.add(env.turns["one"])
        queue.transition(env.turns["one"], "pending", "cancelled")
        env.turns.clear()
        env.unlocked = False
        result = env.cycle(queue)
        assert result["reports"]["one"] == "No eligible blocked turn"


def test_helper_failure_is_not_reported_as_locked_desktop(tmp_path):
    env = Environment()
    env.unlocked = False
    env.desktop.error = "Helper response timed out"
    with Queue(tmp_path / "state") as queue:
        result = env.cycle(queue)
        assert result["reports"]["one"] == "Helper response timed out"


def test_restart_after_switch_before_retry(tmp_path):
    env = Environment()
    env.turns.pop("two")
    steps = []
    original = env.activate

    def activate(target, accounts):
        original(target, accounts)
        steps.append("switch")

    env.provider.activate = activate
    env.handoff.restart_retry = lambda turn: steps.append("restart")
    env.handoff.submit_retry = lambda turn: steps.append("retry")
    with Queue(tmp_path / "state") as queue:
        env.cycle(queue)
    assert steps == ["switch", "restart", "retry"]


def test_failed_restart_prevents_retry(tmp_path):
    env = Environment()
    env.turns.pop("two")

    def restart(turn):
        raise RuntimeError("Restart not confirmed")

    env.handoff.restart_retry = restart
    with Queue(tmp_path / "state") as queue:
        env.cycle(queue)
        assert queue.status()[0]["state"] == "attention"
    assert env.sent == []
