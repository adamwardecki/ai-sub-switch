from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from conductor_db import add_agent_event, add_chat, add_user_turn, make_db

from ai_sub_switch.adapters.conductor import Conductor, _codex_failure, codex_reset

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
    assert _codex_failure(LIMIT) == LIMIT["event"]["error"]
    other = {"event": {"type": "turn.failed", "error": {"codexErrorInfo": "other"}}}
    assert _codex_failure(other) is None
    assert _codex_failure({"event": {"type": "item.completed"}}) is None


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


def test_reset_accepts_capital_try_and_a_time_only_same_day():
    zone = ZoneInfo("Europe/Warsaw")
    failed = datetime(2026, 12, 4, 21, 8, tzinfo=UTC)  # 22:08 in Warsaw
    capital = "Usage limit. Try again at Dec 5th, 2026 3:03 AM."
    assert codex_reset(capital, zone) == datetime(2026, 12, 5, 3, 3, tzinfo=zone)
    assert codex_reset("or try again at 11:30 PM.", zone, failed) == datetime(
        2026, 12, 4, 23, 30, tzinfo=zone
    )
    assert (
        codex_reset("try again at 11:30 PM.", zone) is None
    )  # no date, no failure time


def test_a_time_only_reset_before_the_failure_is_the_next_day():
    zone = ZoneInfo("Europe/Warsaw")
    failed = datetime(2026, 12, 4, 21, 8, tzinfo=UTC)  # 22:08 in Warsaw
    assert codex_reset("try again at 3:03 AM.", zone, failed) == datetime(
        2026, 12, 5, 3, 3, tzinfo=zone
    )


def test_a_non_string_message_has_no_reset():
    assert codex_reset(None) is None
    assert codex_reset({"x": 1}) is None


def _chat(tmp_path, event, *, status="idle"):
    path = make_db(tmp_path / "c.db")
    add_chat(path, "cx", agent="codex", model="gpt-astra", status=status)
    add_user_turn(path, "cx", "t1")
    add_agent_event(
        path, "cx", "t1", event, event_id="fail", received_at="2026-12-04T21:08:30.542Z"
    )
    return path


def test_blocked_codex_turn_carries_its_reset_time(tmp_path):
    now = datetime(2026, 12, 1, tzinfo=UTC)
    turn = Conductor(blocked_codex(tmp_path)).blocked(
        "cx", SINCE, {"codex": "codex"}, now=now
    )
    assert turn.resets_at.replace(tzinfo=None) == datetime(2026, 12, 5, 3, 3)


def test_an_unparseable_reset_keeps_the_block(tmp_path):
    event = {
        "event": {
            "type": "turn.failed",
            "error": {
                "message": "You’ve hit your usage limit.",
                "codexErrorInfo": "usageLimitExceeded",
            },
        }
    }
    turn = Conductor(_chat(tmp_path, event)).blocked("cx", SINCE, {"codex": "codex"})
    assert turn is not None and turn.resets_at is None


def test_a_working_codex_chat_is_not_blocked_and_does_not_make_the_login_busy(tmp_path):
    path = _chat(tmp_path, LIMIT, status="working")
    observer = Conductor(path)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert observer.blocked("cx", SINCE, {"codex": "codex"}, now=now) is None
    assert observer.busy() is False


def test_a_newer_user_turn_after_the_failure_is_not_blocked(tmp_path):
    path = blocked_codex(tmp_path)
    add_user_turn(path, "cx", "t2")
    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert Conductor(path).blocked("cx", SINCE, {"codex": "codex"}, now=now) is None


def test_a_codex_turn_that_resumed_after_the_failure_is_not_blocked(tmp_path):
    # Conductor can reuse the failed turnId when the user resumes.
    path = blocked_codex(tmp_path)
    add_agent_event(path, "cx", "t1", {"event": {"type": "turn.started"}}, event_id="s")
    add_agent_event(
        path, "cx", "t1", {"event": {"type": "turn.completed"}}, event_id="d"
    )
    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert Conductor(path).blocked("cx", SINCE, {"codex": "codex"}, now=now) is None


def test_a_codex_block_survives_events_that_are_not_a_turn_boundary(tmp_path):
    path = blocked_codex(tmp_path)
    add_agent_event(
        path, "cx", "t1", {"event": {"type": "codex.subAgentStatus"}}, event_id="sub"
    )
    now = datetime(2026, 12, 1, tzinfo=UTC)
    turn = Conductor(path).blocked("cx", SINCE, {"codex": "codex"}, now=now)
    assert turn is not None and turn.event_id == "fail"


def test_a_later_usage_limit_failure_blocks_again(tmp_path):
    path = blocked_codex(tmp_path)
    add_agent_event(path, "cx", "t1", {"event": {"type": "turn.started"}}, event_id="s")
    add_agent_event(path, "cx", "t1", LIMIT, event_id="again")
    now = datetime(2026, 12, 1, tzinfo=UTC)
    turn = Conductor(path).blocked("cx", SINCE, {"codex": "codex"}, now=now)
    assert turn is not None and turn.event_id == "again"


class _Backend:
    scope = "scope"

    def __init__(self, active):
        self._active = active

    def active(self, scope):
        return self._active


class _Queue:
    def __init__(self, **values):
        self.values = values

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value


def _adapter(path, *, active, codex=True, account_since=None):
    from types import SimpleNamespace

    from ai_sub_switch.adapters.conductor_retry import ConductorRetryAdapter

    queue = _Queue(active=active or "", account_since=account_since)
    bound = SimpleNamespace(account=SimpleNamespace(id="codex")) if codex else None
    return ConductorRetryAdapter(
        "host", path, None, _Backend(active), queue, {}, codex=bound
    )


def _mixed(tmp_path, name="m.db"):
    from conductor_db import CLAUDE_LIMIT

    path = make_db(tmp_path / name)
    add_chat(path, "cl")
    add_user_turn(path, "cl", "c1")
    for number, event in enumerate(CLAUDE_LIMIT):
        add_agent_event(
            path,
            "cl",
            "c1",
            event,
            event_id=f"cl{number}",
            received_at="2026-12-15T10:00:05Z",
        )
    event = {
        "event": {
            "type": "turn.failed",
            "error": {
                "message": "You’ve hit your usage limit.",
                "codexErrorInfo": "usageLimitExceeded",
            },
        }
    }
    add_chat(path, "cx", agent="codex")
    add_user_turn(path, "cx", "x1")
    add_agent_event(
        path, "cx", "x1", event, event_id="cxfail", received_at="2026-12-15T10:00:05Z"
    )
    return path


def test_observe_without_a_claude_login_returns_only_the_codex_turn(tmp_path):
    turns = _adapter(_mixed(tmp_path), active=None).observe(SINCE)
    assert [turn.session_id for turn in turns] == ["cx"]
    assert turns[0].host_instance == "host"


def test_observe_drops_a_claude_turn_older_than_the_account_switch(tmp_path):
    adapter = _adapter(
        _mixed(tmp_path), active="c1", account_since="2026-12-15T11:00:00+00:00"
    )
    assert [turn.session_id for turn in adapter.observe(SINCE)] == ["cx"]
    fresh = _adapter(
        _mixed(tmp_path, "f.db"), active="c1", account_since="2026-12-15T09:00:00+00:00"
    )
    assert sorted(turn.session_id for turn in fresh.observe(SINCE)) == ["cl", "cx"]


def test_observe_excludes_codex_chats_without_a_codex_backend(tmp_path):
    adapter = _adapter(_mixed(tmp_path), active="c1", codex=False)
    assert [turn.session_id for turn in adapter.observe(SINCE)] == ["cl"]


def _unreadable_rows(path, session):
    import sqlite3

    with sqlite3.connect(path) as db:
        for number, content in enumerate(("{not json", "[1]", None)):
            db.execute(
                "INSERT INTO session_events VALUES(?,?,"
                "(SELECT MAX(session_index)+1 FROM session_events WHERE session_id=?),"
                "'agent',?,'2026-12-15T10:00:06Z',NULL)",
                (f"bad{number}", session, session, content),
            )


def test_unreadable_agent_rows_are_skipped(tmp_path):
    path = blocked_codex(tmp_path)
    _unreadable_rows(path, "cx")
    now = datetime(2026, 12, 1, tzinfo=UTC)
    turn = Conductor(path).blocked("cx", SINCE, {"codex": "codex"}, now=now)
    assert turn is not None and turn.event_id == "fail"


def test_an_unreadable_row_in_one_chat_does_not_stop_detection(tmp_path):
    path = _mixed(tmp_path)
    _unreadable_rows(path, "cl")
    turns = _adapter(path, active="c1").observe(SINCE)
    assert sorted(turn.session_id for turn in turns) == ["cl", "cx"]


def test_a_time_only_reset_in_the_failure_minute_is_not_tomorrow():
    zone = ZoneInfo("Europe/Warsaw")
    failed = datetime(2026, 12, 4, 14, 3, 20, tzinfo=UTC)  # 15:03:20 in Warsaw
    assert codex_reset("try again at 3:03 PM.", zone, failed) == datetime(
        2026, 12, 4, 15, 3, tzinfo=zone
    )
