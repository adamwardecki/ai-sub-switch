from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from conductor_db import add_agent_event, add_chat, add_user_turn, make_db

from ai_sub_switch.adapters.conductor import Conductor, codex_limit, codex_reset

SINCE = datetime(2026, 1, 1, tzinfo=UTC)
MESSAGE = (
    "You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), "
    "visit https://chatgpt.com/settings/usage to purchase more credits or try again "
    "at Dec 5th, 2026 3:03 AM."
)
LIMIT = {
    "event": {
        "type": "turn.failed",
        "error": {"message": MESSAGE, "codexErrorInfo": "usageLimitExceeded"},
        "conductor_sdk_metadata": {"usageLimitStop": "usageLimit"},
    }
}


def test_reset_time_is_parsed_in_local_time():
    zone = ZoneInfo("Europe/Warsaw")
    assert codex_reset(MESSAGE, zone) == datetime(2026, 12, 5, 3, 3, tzinfo=zone)
    assert codex_reset("You’ve hit your usage limit.", zone) is None


def test_only_a_top_level_usage_limit_failure_counts():
    assert codex_limit([LIMIT]) is True
    other = {"event": {"type": "turn.failed", "error": {"codexErrorInfo": "other"}}}
    assert codex_limit([other]) is False
    assert codex_limit([{"event": {"type": "item.completed"}}]) is False


def blocked_codex(tmp_path):
    path = make_db(tmp_path / "c.db")
    add_chat(
        path,
        "cx",
        agent="codex",
        model="gpt-astra",
        claude_effort="low",
        codex_effort="high",
    )
    add_user_turn(path, "cx", "t1")
    add_agent_event(
        path, "cx", "t1", LIMIT, event_id="fail", received_at="2026-12-04T21:08:30.542Z"
    )
    return path


def test_blocked_codex_turn_uses_the_codex_account_and_effort(tmp_path):
    now = datetime(2026, 12, 1, tzinfo=UTC)  # before the reset in any zone
    turn = Conductor(blocked_codex(tmp_path)).blocked(
        "cx", SINCE, {"claude": "c1", "codex": "codex"}, now=now
    )
    assert turn.account_id == "codex"
    assert (turn.source.provider, turn.source.model, turn.source.effort) == (
        "codex",
        "gpt-astra",
        "high",
    )
    assert turn.event_id == "fail"


def test_a_codex_block_past_its_reset_is_left_alone(tmp_path):
    later = datetime(2026, 12, 15, tzinfo=UTC)
    observer = Conductor(blocked_codex(tmp_path))
    assert observer.blocked("cx", SINCE, {"codex": "codex"}, now=later) is None


def test_sessions_lists_claude_and_codex_chats(tmp_path):
    path = blocked_codex(tmp_path)
    add_chat(path, "cl")
    assert sorted(Conductor(path).sessions()) == ["cl", "cx"]


def test_local_reset_uses_the_real_zone_across_dst(monkeypatch):
    import time

    monkeypatch.setenv("TZ", "Europe/Warsaw")
    time.tzset()
    try:
        winter = codex_reset(MESSAGE)
        summer = codex_reset(MESSAGE.replace("Dec 5th, 2026", "Jul 5th, 2026"))
    finally:
        monkeypatch.undo()
        time.tzset()
    assert winter.utcoffset().total_seconds() == 3600
    assert summer.utcoffset().total_seconds() == 7200
