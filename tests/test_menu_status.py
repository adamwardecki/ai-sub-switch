import json
from datetime import UTC, datetime

from ai_sub_switch.recovery import Queue


def test_menu_status_does_not_create_state(tmp_path):
    from ai_sub_switch.menu_status import menu_status

    config = tmp_path / "config.toml"
    state = tmp_path / "state.sqlite3"
    assert menu_status(config, state) == {
        "version": 1,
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
        "accounts": [
            {"label": "Work", "provider": "claude", "active": False, "enabled": True}
        ],
        "recovery": "running",
        "pending": 0,
        "attention": 1,
        "accessibility": False,
    }
    assert state.read_bytes() == before
