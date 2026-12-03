import json
from datetime import UTC, datetime

from ai_sub_switch.recovery import Queue


def test_menu_status_does_not_create_state(tmp_path):
    from ai_sub_switch.menu_status import menu_status

    config = tmp_path / "config.toml"
    state = tmp_path / "state.sqlite3"
    assert menu_status(config, state) == {
        "version": 1,
        "can_control": False,
        "accounts": [],
        "recovery": "unconfigured",
        "pending": 0,
        "attention": 0,
        "accessibility": None,
    }
    assert list(tmp_path.iterdir()) == []


def test_menu_status_reads_config_and_sanitized_recovery(tmp_path):
    from ai_sub_switch.menu_status import menu_status

    config = tmp_path / "config.toml"
    config.write_text("""
schema_version = 1
order = ["a"]
[[accounts]]
id = "a"
label = "Work"
provider = "claude"
backend_ref = "private-backend-reference"
""")
    state = tmp_path / "state.sqlite3"
    with Queue(state) as queue:
        queue.set(
            "monitor",
            json.dumps(
                {
                    "heartbeat": datetime.now(UTC).isoformat(),
                    "live": True,
                    "accessibility_trusted": False,
                    "error": "private-error",
                }
            ),
        )
        queue.db.execute(
            "INSERT INTO recovery VALUES (?, ?, ?, ?, ?)",
            ("private-session", "private-turn", "{}", "submitting", "private-detail"),
        )
        queue.db.commit()
    before = state.read_bytes()
    assert menu_status(config, state) == {
        "version": 1,
        "can_control": True,
        "accounts": [
            {
                "id": "a",
                "label": "Work",
                "provider": "claude",
                "active": False,
                "enabled": True,
            }
        ],
        "recovery": "running",
        "pending": 0,
        "attention": 1,
        "accessibility": False,
    }
    assert state.read_bytes() == before


def test_menu_pause_and_resume_preserve_recovery_state(tmp_path):
    from ai_sub_switch.menu_status import set_menu_pause

    state = tmp_path / "state.sqlite3"
    with Queue(state) as queue:
        queue.set("active", "existing-account")
    set_menu_pause(state, True)
    with Queue(state) as queue:
        assert queue.get("paused") == "1"
    set_menu_pause(state, False)
    with Queue(state) as queue:
        assert queue.get("paused") == "0"
        assert queue.get("active") == "existing-account"


def test_menu_control_never_creates_a_new_state_database(tmp_path):
    import sqlite3

    import pytest

    from ai_sub_switch.menu_status import set_menu_pause

    path = tmp_path / "missing.sqlite3"
    with pytest.raises(sqlite3.OperationalError):
        set_menu_pause(path, True)
    assert not path.exists()


def test_menu_status_reports_a_stopped_helper_instead_of_missing_permission(tmp_path):
    from ai_sub_switch.menu_status import menu_status

    config = tmp_path / "config.toml"
    config.write_text("""
schema_version = 1
order = ["a"]
[[accounts]]
id = "a"
label = "Work"
provider = "claude"
backend_ref = "ref"
""")
    state = tmp_path / "state.sqlite3"
    with Queue(state) as queue:
        queue.set(
            "monitor",
            json.dumps(
                {
                    "heartbeat": datetime.now(UTC).isoformat(),
                    "live": True,
                    "accessibility_trusted": None,
                    "helper_available": False,
                }
            ),
        )
    status = menu_status(config, state)
    assert status["recovery"] == "helper_stopped"
    assert status["accessibility"] is None
