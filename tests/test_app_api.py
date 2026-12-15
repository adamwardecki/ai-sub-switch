import json
import re
from io import BytesIO
from pathlib import Path


def test_app_api_replies_to_multiple_frames_and_sanitizes_errors(tmp_path):
    from ai_sub_switch.app_api import serve

    def frame(id, command, version=1):
        return (
            json.dumps(
                {"id": id, "version": version, "command": command, "args": {}}
            ).encode()
            + b"\n"
        )

    data = (
        frame("ok-1", "status")
        + frame("future", "status", 2)
        + frame("unknown", "run-shell")
        + frame("ok-2", "accounts.list")
        + frame("quota", "quota.read")
    )
    output = BytesIO()
    serve(BytesIO(data), output, tmp_path / "config", tmp_path / "state")
    status, future, unknown, accounts, quota = [
        json.loads(line) for line in output.getvalue().splitlines()
    ]
    assert status["id"] == "ok-1"
    assert status["data"]["recovery"] == "unconfigured"
    assert future["error"]["code"] == "invalid_request"
    assert unknown["error"]["code"] == "invalid_request"
    assert accounts["data"] == {"accounts": []}
    assert quota["data"] == {"accounts": []}
    assert list(tmp_path.iterdir()) == []


def test_app_api_no_longer_offers_migration_or_bulk_import_commands():
    from ai_sub_switch.app_api import COMMANDS

    removed = {"legacy.inspect", "legacy.migrate", "accounts.import"}
    assert removed.isdisjoint(COMMANDS)


def test_app_only_sends_commands_the_engine_offers():
    from ai_sub_switch.app_api import COMMANDS

    source = (
        Path(__file__).parents[1] / "native/app/Sources/SwitcherApp.swift"
    ).read_text()
    body = re.search(
        r"enum Command: String, Sendable \{(.*?)\n    \}", source, re.DOTALL
    )
    assert body
    names = [
        explicit or name
        for name, explicit in re.findall(
            r'^\s*case (\w+)(?: = "([^"]+)")?\s*$', body.group(1), re.MULTILINE
        )
    ]
    assert names
    cases = re.findall(r"^\s*case\b", body.group(1), re.MULTILINE)
    assert len(cases) == len(names)
    assert set(names) <= set(COMMANDS)


def test_oversize_frame_does_not_run_later_commands(tmp_path):
    from ai_sub_switch.app_api import serve

    output = BytesIO()
    serve(
        BytesIO(b"x" * (64 * 1024 + 1) + b"\n"),
        output,
        tmp_path / "config",
        tmp_path / "state",
    )
    assert json.loads(output.getvalue())["error"]["code"] == "invalid_request"


def test_rename_alias_preserves_identity_and_usage_uses_account_id(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from ai_sub_switch import app_api
    from ai_sub_switch.backends.claude import Cswap
    from ai_sub_switch.config import load_config

    config = tmp_path / "config"
    config.write_text("""
schema_version = 1
order = ["work"]
[[accounts]]
id = "work"
label = "Original"
provider = "claude"
backend_ref = "private@example.test"
""")
    backend = Cswap("/unused")
    monkeypatch.setattr(
        backend,
        "_command",
        lambda *_: {
            "accounts": [
                {
                    "email": "private@example.test",
                    "usageStatus": "ok",
                    "usageAgeSeconds": 1,
                    "usage": {"fiveHour": {"pct": 100}, "sevenDay": {"pct": 76}},
                }
            ]
        },
    )
    monkeypatch.setattr(
        app_api, "_claude_backend", lambda: SimpleNamespace(usage_many=backend.usage)
    )
    source = BytesIO(
        b"".join(
            json.dumps(
                {"id": str(i), "version": 1, "command": command, "args": args}
            ).encode()
            + b"\n"
            for i, (command, args) in enumerate(
                (
                    (
                        "accounts.rename",
                        {"account_id": "work", "label": "  Work alias  "},
                    ),
                    ("quota.read", {}),
                )
            )
        )
    )
    output = BytesIO()
    app_api.serve(source, output, config, tmp_path / "state")
    renamed, quota = (json.loads(line) for line in output.getvalue().splitlines())
    assert renamed["data"]["accounts"][0]["label"] == "Work alias"
    assert load_config(config).accounts[0].backend_ref == "private@example.test"
    assert quota["data"]["accounts"] == [
        {
            "id": "work",
            "label": "Work alias",
            "state": "exhausted",
            "five_hour_pct": 100,
            "seven_day_pct": 76,
            "resets_at": None,
        }
    ]


def test_codex_fallback_settings_save_consent_and_preserve_order(tmp_path, monkeypatch):
    from ai_sub_switch import app_api, setup
    from ai_sub_switch.app_api import serve
    from ai_sub_switch.catalog import load_catalog
    from ai_sub_switch.config import load_config

    fixture = Path(__file__).parent / "fixtures/model-catalog-cache.json"
    for module in (app_api, setup):
        monkeypatch.setattr(
            module,
            "load_catalog",
            lambda harness, version=None: load_catalog(
                harness, version, catalog=fixture
            ),
        )

    config = tmp_path / "config.toml"
    config.write_text(
        'schema_version = 1\norder = ["claude-a", "claude-b"]\n'
        '[[accounts]]\nid = "claude-a"\nprovider = "claude"\n'
        'label = "A"\nbackend_ref = "a"\n'
        '[[accounts]]\nid = "claude-b"\nprovider = "claude"\n'
        'label = "B"\nbackend_ref = "b"\n'
        '[[adapters]]\nid = "conductor"\nkind = "conductor"\ndatabase = "host.db"\n'
    )
    profile = tmp_path / "profile"
    profile.mkdir()

    def request(command, **args):
        frame = {"id": "fallback", "version": 1, "command": command, "args": args}
        output = BytesIO()
        serve(
            BytesIO((json.dumps(frame) + "\n").encode()),
            output,
            config,
            tmp_path / "state",
        )
        return json.loads(output.getvalue())

    initial = request("codex-fallback.get")["data"]
    assert (initial["enabled"], initial["configured"], initial["model"]) == (
        False,
        False,
        None,
    )
    assert initial["default_model"] == "gpt-6.2-sol"
    assert initial["models"] == [
        {"id": "gpt-6.2-sol", "label": "GPT-6.2 Sol", "effort": "High"},
        {"id": "gpt-5.5", "label": "GPT-5.5", "effort": "Medium"},
    ]
    assert request("codex-fallback.set", enabled=True)["ok"] is False
    assert request(
        "codex-fallback.set",
        enabled=True,
        email="user@example.com",
        profile=str(profile),
        models="opus-5-1m, sonnet-5-1m",
        model="gpt-5.5",
    )["data"] == {"enabled": True, "configured": True, "model": "gpt-5.5"}
    saved = load_config(config)
    assert saved.order == ("claude-a", "claude-b", "codex")
    assert saved.accounts[-1].backend_ref == "user@example.com"
    assert saved.adapters[0].codex_profile == profile
    assert {rule.source_model for rule in saved.mappings} == {
        "opus-5-1m",
        "sonnet-5-1m",
    }
    assert request("codex-fallback.set", enabled=False)["data"] == {
        "enabled": False,
        "configured": True,
        "model": "gpt-5.5",
    }
    disabled = load_config(config)
    assert disabled.order == saved.order and disabled.mappings == saved.mappings
    assert request("codex-fallback.set", enabled=True)["data"]["enabled"] is True
    changed = request("codex-fallback.set", enabled=True, model="gpt-6.2-sol")
    assert changed["data"]["model"] == "gpt-6.2-sol"
    assert request("codex-fallback.set", enabled=False, model="gpt-5.5")["ok"] is False
