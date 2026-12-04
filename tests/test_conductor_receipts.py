import json
import sqlite3
from datetime import UTC, datetime

from ai_sub_switch.adapters.conductor import Conductor, quota_failure


def test_quota_requires_rejection_and_root_failure():
    quota = {
        "type": "rate_limit_event",
        "rate_limit_info": {
            "status": "rejected",
            "rateLimitType": "five_hour",
            "resetsAt": 1795616400,
        },
    }
    error = {"type": "assistant", "error": "rate_limit", "api_error_status": 429}
    assert quota_failure([quota]) is None
    assert quota_failure([quota, {**error, "parent_tool_use_id": "child"}]) is None
    assert quota_failure([quota, error]) == datetime.fromtimestamp(1795616400, UTC)


def test_retry_submission_requires_new_sent_replay_in_same_thread(tmp_path):
    path = tmp_path / "conductor.sqlite"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE session_events (session_id, session_index, event_type, content, reverted_at, event_id)"
        )

        def add(index, turn, text="original", state="sent", resume="s"):
            db.execute(
                "INSERT INTO session_events VALUES ('s', ?, 'userMessage', ?, NULL, ?)",
                (
                    index,
                    json.dumps(
                        {
                            "turnId": turn,
                            "message": text,
                            "state": state,
                            "resume": resume,
                        }
                    ),
                    f"event-{index}",
                ),
            )

        add(10, "old")
        add(11, "historic")
        add(13, "different", text="something else")
        add(14, "queued", state="queued")
    conductor = Conductor(path)
    assert conductor.retry_cursor("s") == 14
    assert conductor.retry_submission("s", "old", 12) is None
    with sqlite3.connect(path) as db:
        add(15, "retry")
    assert conductor.retry_submission("s", "old", 12) is not None
