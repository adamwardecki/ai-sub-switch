from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from test_capability_selection import ALTERNATE, CLAUDE, NOW, TURN

from ai_sub_switch.contracts import Binding, Candidate, Receipt

TARGET = Candidate(
    ALTERNATE,
    CLAUDE,
    Binding("claude", ALTERNATE.id, "scope", Path("/claude"), "default", NOW),
    "retry",
)


def test_scoped_keys_allow_same_turn_on_two_hosts(tmp_path):
    from ai_sub_switch.queue import Queue

    with Queue(tmp_path / "state") as queue:
        assert queue.add(TURN)
        assert queue.add(replace(TURN, host_instance="other-instance"))
        assert not queue.add(TURN)
        assert len(queue.pending()) == 2


def test_submission_is_durable_and_only_verified_by_matching_receipt(tmp_path):
    from ai_sub_switch.queue import Queue

    path = tmp_path / "state"
    with Queue(path) as queue:
        queue.add(TURN)
        intent = queue.create_intent(TURN, TARGET)
        assert queue.has_uncertain()
        assert queue.record_submission(intent, NOW)
        assert not queue.record_submission(intent, NOW)
    wrong = Receipt(
        intent.id,
        TURN.session_id,
        "other-workspace",
        TURN.turn_id,
        None,
        CLAUDE,
        "sent",
    )
    with Queue(path) as queue:
        assert queue.unresolved() == [intent]
        assert queue.has_uncertain()
        assert not queue.reconcile_receipt(intent, wrong)
        assert queue.reconcile_receipt(
            intent, replace(wrong, workspace_id=TURN.workspace_id)
        )
        assert not queue.has_uncertain()


def test_attempt_limit_follows_chain_and_ignores_unsubmitted_preparations(tmp_path):
    from ai_sub_switch.queue import Queue, recovery_key

    with Queue(tmp_path / "state") as queue:
        original = recovery_key(TURN)
        for i in range(4):
            turn = replace(TURN, turn_id=f"turn-{i}", origin_key=original)
            queue.add(turn)
            intent = queue.create_intent(turn, TARGET)
            assert queue.record_submission(intent, NOW) is (i < 3)
        assert not queue.can_submit(original, NOW + timedelta(minutes=4))
        assert queue.can_submit(original, NOW + timedelta(minutes=5))
        with pytest.raises(ValueError, match="pending"):
            queue.create_intent(turn, TARGET)
