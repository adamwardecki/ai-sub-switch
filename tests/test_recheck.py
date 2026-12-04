from test_capability_selection import NOW, TURN
from test_scoped_queue import TARGET

from ai_sub_switch import cli
from ai_sub_switch.queue import Queue

SESSION = "11111111-1111-4111-8111-111111111111"


def test_recheck_returns_a_held_chat_to_pending(tmp_path):
    from dataclasses import replace

    turn = replace(TURN, session_id=SESSION)
    path = tmp_path / "state"
    with Queue(path) as queue:
        queue.add(turn)
        queue.hold_prepared_retry(queue.create_intent(turn, TARGET), "held")
    assert cli.main(["--state", str(path), "recheck", "--session", SESSION]) == 0
    with Queue(path) as queue:
        assert queue.rows()[0]["state"] == "pending"


def test_recheck_refuses_a_recorded_submission(tmp_path):
    from dataclasses import replace

    turn = replace(TURN, session_id=SESSION)
    path = tmp_path / "state"
    with Queue(path) as queue:
        queue.add(turn)
        assert queue.record_submission(queue.create_intent(turn, TARGET), NOW)
    assert cli.main(["--state", str(path), "recheck", "--session", SESSION]) == 3
    with Queue(path) as queue:
        assert queue.rows()[0]["state"] == "submitting"
