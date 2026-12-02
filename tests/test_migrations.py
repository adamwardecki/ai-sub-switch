import sqlite3
from dataclasses import replace

import pytest
from test_capability_selection import TURN

from ai_sub_switch.recovery import Queue as LegacyQueue


def test_migration_preserves_pending_pause_and_uncertainty(tmp_path):
    from ai_sub_switch.config import init_config, load_config
    from ai_sub_switch.migrations import migrate_state
    from ai_sub_switch.queue import Queue

    config = tmp_path / "config.toml"
    state = tmp_path / "state.sqlite3"
    init_config(config)
    existing = load_config(config)
    uncertain = replace(TURN, turn_id="uncertain")
    with LegacyQueue(state) as queue:
        queue.set("paused", "1")
        queue.set("baseline:all", "kept")
        queue.add(TURN)
        queue.add(uncertain)
        queue.transition(uncertain, "pending", "submitting", "old-intent")
    migrate_state(config, state, "local-conductor")
    migrate_state(config, state, "local-conductor")
    assert load_config(config).accounts == existing.accounts
    assert load_config(config).order == existing.order
    with Queue(state) as queue:
        assert queue.pending() == [replace(TURN, host_instance="local-conductor")]
        assert queue.get("paused") == "1"
        assert queue.get("baseline:all") == "kept"
        assert queue.has_uncertain()
    assert config.with_suffix(".toml.v1.bak").exists()
    assert state.with_suffix(".sqlite3.v1.bak").exists()


def test_migration_rejects_future_version_without_editing_config(tmp_path):
    from ai_sub_switch.config import init_config
    from ai_sub_switch.migrations import migrate_state

    config = tmp_path / "config.toml"
    state = tmp_path / "state.sqlite3"
    init_config(config)
    original = config.read_bytes()
    with sqlite3.connect(state) as database:
        database.execute("PRAGMA user_version = 3")
    with pytest.raises(ValueError, match="version"):
        migrate_state(config, state, "local-conductor")
    assert config.read_bytes() == original


def test_migration_restarts_after_configuration_replace_failure(tmp_path, monkeypatch):
    from ai_sub_switch import migrations
    from ai_sub_switch.config import init_config
    from ai_sub_switch.queue import Queue

    config = tmp_path / "config.toml"
    state = tmp_path / "state.sqlite3"
    init_config(config)
    original = config.read_bytes()
    with LegacyQueue(state) as queue:
        queue.add(TURN)
    atomic_write = migrations._write

    def fail_config(path, content):
        if path == config:
            raise OSError("simulated interruption")
        atomic_write(path, content)

    with monkeypatch.context() as patch:
        patch.setattr(migrations, "_write", fail_config)
        with pytest.raises(OSError, match="interruption"):
            migrations.migrate_state(config, state, "local")
    assert config.read_bytes() == original
    migrations.migrate_state(config, state, "local")
    with Queue(state) as queue:
        assert queue.pending() == [replace(TURN, host_instance="local")]
