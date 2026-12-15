import sqlite3
from datetime import UTC, datetime

from conductor_db import CLAUDE_LIMIT, add_agent_event, add_chat, add_user_turn, make_db

from ai_sub_switch.adapters.conductor import Conductor

SINCE = datetime(2026, 1, 1, tzinfo=UTC)


def blocked_claude(tmp_path):
    path = make_db(tmp_path / "c.db")
    add_chat(path, "s1")
    add_user_turn(path, "s1", "t1")
    for index, payload in enumerate(CLAUDE_LIMIT):
        add_agent_event(path, "s1", "t1", payload, event_id=f"e{index}")
    return path


def test_blocked_claude_turn_comes_from_user_message_events(tmp_path):
    turn = Conductor(blocked_claude(tmp_path)).blocked("s1", SINCE, {"claude": "acct"})
    assert (turn.turn_id, turn.event_id, turn.account_id) == ("t1", "e1", "acct")


def test_a_newer_unsent_or_other_turn_hides_the_block(tmp_path):
    path = blocked_claude(tmp_path)
    add_user_turn(path, "s1", "t2", state="queued")
    assert Conductor(path).blocked("s1", SINCE, {"claude": "acct"}) is None


def test_latest_turn_is_the_latest_sent_user_message(tmp_path):
    path = blocked_claude(tmp_path)
    observer = Conductor(path)
    assert observer.latest_turn("s1") == ("ws", "t1")
    add_user_turn(path, "s1", "draft", state="queued")
    assert observer.latest_turn("s1") == ("ws", "t1")
    add_user_turn(path, "s1", "t2")
    assert observer.latest_turn("s1") == ("ws", "t2")


def test_a_newer_sent_turn_hides_the_block(tmp_path):
    path = blocked_claude(tmp_path)
    add_user_turn(path, "s1", "t2")
    assert Conductor(path).blocked("s1", SINCE, {"claude": "acct"}) is None


def test_an_unreadable_newest_user_message_hides_the_block(tmp_path):
    path = blocked_claude(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO session_events VALUES('bad','s1',99,'userMessage',"
            "'not json','2026-12-15T10:01:00Z',NULL)"
        )
    observer = Conductor(path)
    assert observer.blocked("s1", SINCE, {"claude": "acct"}) is None
    assert observer.latest_turn("s1") == ("ws", "t1")


def test_a_chat_of_another_agent_type_is_not_blocked(tmp_path):
    assert (
        Conductor(blocked_claude(tmp_path)).blocked("s1", SINCE, {"codex": "x"}) is None
    )
