from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_background import Environment

from ai_sub_switch import cli
from ai_sub_switch.recovery import Queue


@pytest.mark.parametrize("state", ["retrying", "submitting", "preparing"])
def test_cli_recheck_refuses_unfinished_attempt(tmp_path, monkeypatch, state):
    env = Environment()
    turn = replace(env.turns["one"], session_id="11111111-1111-4111-8111-111111111111")
    path = tmp_path / "state"
    with Queue(path) as queue:
        queue.add(turn)
        queue.transition(turn, "pending", state, "20")
    monkeypatch.setattr(cli, "load_config", lambda _: env.config)
    assert (
        cli.main(["--state", str(path), "recheck", "--session", turn.session_id]) == 3
    )
    with Queue(path) as queue:
        assert queue.status()[0]["state"] == state
        assert queue.get("recheck:" + turn.session_id) is None


def test_cli_recheck_queues_exact_turn_without_relabeling(tmp_path, monkeypatch):
    env = Environment()
    turn = replace(env.turns["one"], session_id="11111111-1111-4111-8111-111111111111")
    path = tmp_path / "state"
    with Queue(path) as queue:
        queue.add(turn)
        queue.transition(
            turn, "pending", "attention", "Claude login changed outside recovery"
        )
    monkeypatch.setattr(cli, "load_config", lambda _: env.config)
    monkeypatch.setattr(
        cli, "Conductor", lambda _: SimpleNamespace(blocked=lambda *_: turn)
    )
    assert (
        cli.main(["--state", str(path), "recheck", "--session", turn.session_id]) == 0
    )
    with Queue(path) as queue:
        assert queue.get("recheck:" + turn.session_id) == turn.turn_id
        assert queue.status()[0]["state"] == "attention"
