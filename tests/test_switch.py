import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest

from ai_sub_switch import app_api, cli
from ai_sub_switch.contracts import Binding
from ai_sub_switch.operations import OperationGate
from ai_sub_switch.queue import Queue

CONFIG = """
schema_version = 1
order = ["work", "home", "gpt", "off"]
[[accounts]]
id = "work"
label = "Home"
provider = "claude"
backend_ref = "work@example.test"
[[accounts]]
id = "home"
label = "Personal"
provider = "claude"
backend_ref = "home@example.test"
[[accounts]]
id = "gpt"
label = "Codex"
provider = "codex"
backend_ref = "codex@example.test"
[[accounts]]
id = "off"
label = "Dormant"
provider = "claude"
backend_ref = "off@example.test"
enabled = false
"""


class FakeBackend:
    def __init__(self, active="work", fail=False):
        self.current = active
        self.fail = fail
        self.activated = []

    def binding(self, account):
        return Binding(
            "claude", account.id, "scope", Path("/unused"), "default", datetime.now(UTC)
        )

    def active(self, scope_id):
        return self.current

    def can_activate(self, account):
        return not self.fail

    def activate(self, account, binding):
        self.activated.append(account.id)
        self.current = account.id


@pytest.fixture
def env(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text(CONFIG)
    state = tmp_path / "state" / "recovery.db"
    backend = FakeBackend()
    monkeypatch.setattr(cli, "claude_backend", lambda: backend)
    monkeypatch.setattr(app_api, "_claude_backend", lambda: backend)
    return config, state, backend


def run(env, *argv):
    config, state, _ = env
    return cli.main(["--config", str(config), "--state", str(state), *argv])


def recorded(state):
    with Queue(state) as queue:
        return queue.get("active"), queue.get("account_since")


def test_switch_by_id_records_active(env, capsys):
    with Queue(env[1]) as queue:
        queue.record_active_login("work", datetime(2020, 1, 1, tzinfo=UTC))
    old_since = recorded(env[1])[1]
    assert run(env, "switch", "home") == 0
    assert capsys.readouterr().out.strip() == "Claude login switched to Personal."
    assert env[2].activated == ["home"]
    active, since = recorded(env[1])
    assert active == "home"
    assert since != old_since


def test_switch_by_alias_ignores_case(env, capsys):
    assert run(env, "switch", "PERSONAL") == 0
    assert env[2].activated == ["home"]


def test_id_match_beats_alias(env):
    # "work" is an id; account "work" has alias "Home", so "home" is both an id
    # and the alias of "work". The id wins.
    assert run(env, "switch", "home") == 0
    assert env[2].activated == ["home"]


def test_ambiguous_alias_switches_nothing(env, capsys, tmp_path):
    env[0].write_text(CONFIG.replace('label = "Personal"', 'label = "Home"'))
    assert run(env, "switch", "HOME") == 2
    err = capsys.readouterr().err
    assert "work" in err and "home" in err
    assert env[2].activated == []


def test_unknown_name(env, capsys):
    assert run(env, "switch", "nope") == 2
    assert (
        capsys.readouterr().err.strip()
        == 'No subscription named "nope". Run aisub accounts list.'
    )


@pytest.mark.parametrize("name", ["gpt", "off"])
def test_codex_and_disabled_are_refused(env, capsys, name):
    assert run(env, "switch", name) == 2
    assert capsys.readouterr().err
    assert env[2].activated == []
    assert not env[0].parent.joinpath("state", "live.lock").exists()


def test_already_active_does_not_swap(env, capsys):
    assert run(env, "switch", "work") == 0
    assert capsys.readouterr().out.strip() == "Home is already active."
    assert env[2].activated == []
    assert recorded(env[1])[0] == "work"


def test_held_lock_is_busy(env, capsys):
    gate = OperationGate(env[1].parent / "live.lock")
    with gate.acquire("monitor"):
        assert run(env, "switch", "home") == 3
    assert "holds the login" in capsys.readouterr().err
    assert env[2].activated == []


def test_uncertain_submission_is_busy(env, capsys):
    env[1].parent.mkdir(parents=True)
    (env[1].parent / "enrollment.pending").write_text("x")
    assert run(env, "switch", "home") == 3
    assert env[2].activated == []


def test_failed_switch_leaves_active_alone(env, capsys):
    with Queue(env[1]) as queue:
        queue.record_active_login("work", datetime(2020, 1, 1, tzinfo=UTC))
    before = recorded(env[1])
    env[2].fail = True
    assert run(env, "switch", "home") == 3
    assert recorded(env[1]) == before


def test_unverifiable_login_says_sign_in(env, capsys):
    env[2].fail = True
    assert run(env, "switch", "home") == 3
    err = capsys.readouterr().err
    assert "sign in to Claude Code" in err
    assert "cannot be verified" not in err


def test_accounts_list_marks_active(env, capsys):
    with Queue(env[1]) as queue:
        queue.record_active_login("home", datetime.now(UTC))
    assert run(env, "accounts", "list") == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 4
    assert lines[0].startswith("  work")
    assert lines[1].startswith("* home") and "(active)" in lines[1]
    assert "codex" in lines[2] and "disabled" in lines[3]


def test_switch_help_mentions_id_or_alias(capsys):
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["switch", "--help"])
    assert "id or alias" in capsys.readouterr().out


def _activate(env, account):
    frame = {
        "id": "1",
        "version": 1,
        "command": "accounts.activate",
        "args": {"account_id": account, "acknowledged": True},
    }
    output = BytesIO()
    app_api.serve(BytesIO((json.dumps(frame) + "\n").encode()), output, env[0], env[1])
    return json.loads(output.getvalue())


def test_app_activate_records_active_on_success(env):
    with Queue(env[1]) as queue:
        queue.record_active_login("work", datetime(2020, 1, 1, tzinfo=UTC))
    old_since = recorded(env[1])[1]
    reply = _activate(env, "home")
    assert reply["data"] == {"activated": "home"}
    active, since = recorded(env[1])
    assert active == "home"
    assert since != old_since


def test_switch_backend_unavailable_says_so(env, capsys, monkeypatch):
    def unavailable():
        raise RuntimeError("Account backend is unavailable")

    monkeypatch.setattr(cli, "claude_backend", unavailable)
    assert run(env, "switch", "home") == 3
    err = capsys.readouterr().err
    assert "backend isn't available" in err
    assert "sign in" not in err


def test_app_activate_failure_leaves_active_alone(env):
    with Queue(env[1]) as queue:
        queue.record_active_login("work", datetime(2020, 1, 1, tzinfo=UTC))
    before = recorded(env[1])
    env[2].fail = True
    reply = _activate(env, "home")
    assert reply["ok"] is False
    assert recorded(env[1]) == before
