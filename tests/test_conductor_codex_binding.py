import sqlite3
import sys
import time
from dataclasses import replace

import pytest

from ai_sub_switch.adapters.conductor import Conductor
from ai_sub_switch.domain import Account


@pytest.fixture
def destination(tmp_path):
    path = tmp_path / "conductor.sqlite"
    workspace = tmp_path / "checkout"
    workspace.mkdir()
    profile = tmp_path / "profile"
    profile.mkdir()
    auth = profile / "auth.json"
    auth.touch(mode=0o600)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE workspaces(local_id TEXT,state TEXT,hosting_server_url TEXT,workspace_path TEXT);
            CREATE TABLE sessions(id TEXT,workspace_id TEXT,agent_type TEXT,status TEXT,is_hidden INTEGER,closed_at TEXT);
            CREATE TABLE session_messages(session_id TEXT);
            INSERT INTO sessions VALUES('destination','workspace','codex','idle',0,NULL);
        """)
        db.execute(
            "INSERT INTO workspaces VALUES('workspace','ready',NULL,?)",
            (str(workspace),),
        )
    executable = tmp_path / "codex"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import sys, json, os\n"
        "assert os.getcwd() == '/'\n"
        f"assert os.environ['CODEX_WORKING_DIR'] == {str(workspace.resolve())!r}\n"
        "for line in sys.stdin:\n"
        "  msg = json.loads(line)\n"
        "  if 'id' not in msg: continue\n"
        "  result = {'server':'fixture'}\n"
        "  if msg['method'] == 'account/read':\n"
        "    assert msg['params'] == {'refreshToken': False}\n"
        "    result = {'account': {'type': 'chatgpt', 'email': 'fixture@example.invalid'}}\n"
        "  print(json.dumps({'id': msg['id'], 'result': result}), flush=True)\n"
    )
    executable.chmod(0o700)
    return path, workspace.resolve(), profile.resolve(), executable.resolve()


def test_exact_draft_certifies_configured_subscription(destination, monkeypatch):
    from ai_sub_switch.adapters import conductor_codex

    path, workspace, profile, executable = destination
    launch = conductor_codex.DraftLaunch(
        12, time.time_ns(), executable, profile, workspace
    )
    monkeypatch.setattr(conductor_codex, "locate_draft", lambda *_: launch)
    account = Account("target", "Target", "codex", "fixture@example.invalid", True)

    def verify():
        return conductor_codex.verify_draft_binding(
            Conductor(path), "workspace", "destination", account, executable, profile
        )

    binding = verify()
    assert binding is not None
    assert (binding.account_id, binding.executable, binding.profile) == (
        "target",
        executable,
        str(profile),
    )
    launch = replace(launch, profile=profile.parent)
    assert verify() is None


@pytest.mark.parametrize(
    "change",
    [
        "wrong-account",
        "rotated-login",
        "different-draft",
        "remote",
        "custom-provider",
        "unverified-organization",
    ],
)
def test_refuses_unverified_destination_binding(destination, monkeypatch, change):
    from ai_sub_switch.adapters import conductor_codex

    path, workspace, profile, executable = destination
    launch = conductor_codex.DraftLaunch(
        12, time.time_ns(), executable, profile, workspace
    )
    monkeypatch.setattr(conductor_codex, "locate_draft", lambda *_: launch)
    account = Account("target", "Target", "codex", "fixture@example.invalid", True)
    if change == "wrong-account":
        account = replace(account, backend_ref="another@example.invalid")
    elif change == "unverified-organization":
        account = replace(account, organization_id="specific-organization")
    elif change == "rotated-login":
        launch = replace(launch, started_ns=0)
    elif change == "custom-provider":
        (profile / "config.toml").write_text('model_provider = "custom"\n')
        launch = replace(launch, started_ns=time.time_ns())
    else:
        with sqlite3.connect(path) as db:
            if change == "different-draft":
                db.execute("INSERT INTO session_messages VALUES('destination')")
            else:
                db.execute(
                    "UPDATE workspaces SET hosting_server_url='https://example.invalid'"
                )
    assert (
        conductor_codex.verify_draft_binding(
            Conductor(path), "workspace", "destination", account, executable, profile
        )
        is None
    )


def test_cli_verifies_draft_without_disclosing_account(
    destination, monkeypatch, capsys
):
    from ai_sub_switch.adapters import conductor_codex
    from ai_sub_switch.cli import main

    path, workspace, profile, executable = destination
    workspace_id = "11111111-1111-4111-8111-111111111111"
    session_id = "22222222-2222-4222-8222-222222222222"
    launch = conductor_codex.DraftLaunch(
        12, time.time_ns(), executable, profile, workspace
    )
    monkeypatch.setattr(conductor_codex, "locate_draft", lambda *_: launch)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE workspaces SET local_id=?", (workspace_id,))
        db.execute(
            "UPDATE sessions SET workspace_id=?,id=?", (workspace_id, session_id)
        )
    config = path.with_suffix(".toml")
    config.write_text(f"""
schema_version = 1
conductor_db = "{path}"
order = ["target"]
[[accounts]]
id = "target"
provider = "codex"
backend_ref = "fixture@example.invalid"
""")
    args = [
        "--config",
        str(config),
        "--codex",
        str(executable),
        "verify-codex-draft",
        "--workspace",
        workspace_id,
        "--session",
        session_id,
        "--account",
        "target",
        "--profile",
        str(profile),
    ]
    assert main(args) == 0
    assert (
        capsys.readouterr().out
        == "Codex subscription verified for this Conductor draft.\n"
    )


def test_conductor_launch_rejects_an_inherited_token():
    from ai_sub_switch.adapters.conductor_codex import _matches_supported_launch

    args = ["codex", "app-server", "--listen", "stdio://"]
    assert _matches_supported_launch(args, {"CODEX_WORKING_DIR": "/workspace"})
    assert not _matches_supported_launch(
        args, {"CODEX_ACCESS_TOKEN": "opaque-override"}
    )
