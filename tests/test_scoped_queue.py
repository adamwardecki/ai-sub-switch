import sqlite3
from contextlib import closing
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


def test_new_state_is_schema_version_one_with_a_recovery_table(tmp_path):
    from ai_sub_switch.queue import Queue

    Queue(tmp_path / "state").db.close()
    with closing(sqlite3.connect(tmp_path / "state")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        tables = {
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert tables == {"recovery", "settings"}


def test_unknown_state_version_is_refused(tmp_path):
    from ai_sub_switch.queue import Queue

    with closing(sqlite3.connect(tmp_path / "state")) as db:
        db.execute("PRAGMA user_version = 7")
    with pytest.raises(ValueError, match="Unsupported"):
        Queue(tmp_path / "state")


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


def test_rows_lists_every_recovery_row_with_state(tmp_path):
    from ai_sub_switch.queue import Queue

    with Queue(tmp_path / "state") as queue:
        assert queue.rows() == []
        queue.add(TURN)
        (row,) = queue.rows()
        assert row == {
            "host": TURN.host_instance,
            "workspace": TURN.workspace_id,
            "session": TURN.session_id,
            "turn": TURN.turn_id,
            "state": "pending",
            "detail": "",
        }


def test_recheck_returns_only_held_rows_of_one_session_to_pending(tmp_path):
    from ai_sub_switch.queue import Queue

    other = replace(TURN, session_id="other-session", turn_id="other-turn")
    with Queue(tmp_path / "state") as queue:
        for turn in (TURN, other):
            queue.add(turn)
            queue.hold_prepared_retry(queue.create_intent(turn, TARGET), "held")
        assert queue.recheck(TURN.session_id) == 1
        by_session = {row["session"]: row for row in queue.rows()}
        assert by_session[TURN.session_id]["state"] == "pending"
        assert by_session[TURN.session_id]["detail"] == "Recheck requested"
        assert by_session["other-session"]["state"] == "attention"
        assert queue.recheck(TURN.session_id) == 0


def test_recheck_never_moves_a_recorded_submission(tmp_path):
    from ai_sub_switch.queue import Queue

    with Queue(tmp_path / "state") as queue:
        queue.add(TURN)
        intent = queue.create_intent(TURN, TARGET)
        assert queue.record_submission(intent, NOW)
        assert queue.recheck(TURN.session_id) == 0
        assert queue.rows()[0]["state"] == "submitting"


def test_a_handoff_receipt_links_the_new_chat_to_the_chain(tmp_path):
    from ai_sub_switch.domain import Account, ModelChoice
    from ai_sub_switch.queue import Queue, recovery_key

    codex = Account("codex", "Codex", "codex", "fixture@example.invalid", True)
    model = ModelChoice("codex", "gpt-6.2-sol", "high")
    candidate = Candidate(
        codex,
        model,
        Binding("codex", "codex", "scope", Path("/codex"), "/profile", NOW),
        "continue_new_chat",
    )
    with Queue(tmp_path / "q.db") as queue:
        queue.add(TURN)
        intent = queue.create_intent(TURN, candidate)
        assert queue.record_submission(intent, TURN.observed_at, "dest-session")
        receipt = Receipt(
            intent.id,
            "dest-session",
            TURN.workspace_id,
            TURN.turn_id,
            "t.md",
            model,
            "ev",
            destination_turn="dest-turn",
        )
        assert queue.reconcile_receipt(
            replace(intent, destination_session="dest-session"), receipt
        )
        follow = replace(
            TURN, session_id="dest-session", turn_id="dest-turn", source=model
        )
        queue.add(follow)
        (stored,) = [t for t in queue.pending() if t.session_id == "dest-session"]
        assert stored.origin_key == recovery_key(TURN)
