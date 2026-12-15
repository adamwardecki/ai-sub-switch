import json

import pytest

from ai_sub_switch.backends.claude import Cswap
from ai_sub_switch.config import ConfigError, load_config
from ai_sub_switch.domain import Account


def test_import_accounts_creates_private_real_configuration(tmp_path):
    from ai_sub_switch.setup import import_accounts

    accounts = (Account("a", "Work", "claude", "work@example.test", True),)
    path = tmp_path / "config.toml"
    config = import_accounts(path, accounts)
    assert config.accounts == accounts
    assert config.order == ("a",)
    assert config.mappings == ()
    assert path.stat().st_mode & 0o777 == 0o600
    path.write_text(path.read_text() + "\n# my preferences\n")
    import_accounts(path, accounts)
    assert "# my preferences" in path.read_text()
    assert len(load_config(path).accounts) == 1


def test_import_preserves_existing_order_disabled_account_and_alias(tmp_path):
    from ai_sub_switch.setup import import_accounts

    path = tmp_path / "config.toml"
    path.write_text("""schema_version = 1
order = ["old"]
# custom account
[[accounts]]
id = "old"
provider = "claude"
backend_ref = "Work"
enabled = false
""")
    import_accounts(
        path, (Account("stable-id", "Work", "claude", "work@example.test", True),)
    )
    config = load_config(path)
    assert len(config.accounts) == 1
    assert config.accounts[0].id == "old"
    assert config.accounts[0].enabled is False
    assert config.accounts[0].backend_ref == "work@example.test"
    assert "# custom account" in path.read_text()


def test_invalid_config_is_never_overwritten(tmp_path):
    from ai_sub_switch.setup import import_accounts

    path = tmp_path / "config.toml"
    path.write_text("schema_version = 999")
    with pytest.raises(ValueError):
        import_accounts(path, (Account("a", "A", "claude", "a@example.test", True),))
    assert path.read_text() == "schema_version = 999"


def test_enrolled_accounts_exclude_api_keys_and_use_stable_identity(monkeypatch):
    from types import SimpleNamespace

    rows = [
        {
            "email": "work@example.test",
            "alias": "Work",
            "number": 1,
            "usageStatus": "ok",
        },
        {"email": "api@example.test", "number": 2, "usageStatus": "api_key"},
    ]
    monkeypatch.setattr(
        "ai_sub_switch.backends.claude.subprocess.run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0, stdout=json.dumps({"schemaVersion": 1, "accounts": rows})
        ),
    )
    first = Cswap("/bundled/cswap").enrolled()
    rows[0]["alias"] = "Renamed"
    second = Cswap("/bundled/cswap").enrolled()
    assert len(first) == len(second) == 1
    assert first[0].id == second[0].id
    assert second[0].backend_ref == "work@example.test"


def test_backend_resolves_beside_python_without_path(monkeypatch, tmp_path):
    from ai_sub_switch.backends.claude import resolve_cswap

    executable = tmp_path / "bin" / "python"
    executable.parent.mkdir()
    backend = executable.with_name("cswap")
    backend.write_text("#!/bin/sh\n")
    backend.chmod(0o700)
    monkeypatch.setattr("sys.executable", str(executable))
    monkeypatch.setenv("PATH", "")
    assert resolve_cswap() == str(backend)


def test_same_email_organizations_remain_distinct(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from ai_sub_switch.setup import import_accounts

    rows = [
        {
            "email": "same@test",
            "organizationUuid": org,
            "number": i,
            "usageStatus": "ok",
        }
        for i, org in enumerate(("org-a", "org-b"), 1)
    ]
    monkeypatch.setattr(
        "ai_sub_switch.backends.claude.subprocess.run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0, stdout=json.dumps({"schemaVersion": 1, "accounts": rows})
        ),
    )
    accounts = Cswap("/bundled/cswap").enrolled()
    assert len(accounts) == 2
    assert accounts[0].id != accounts[1].id
    config = import_accounts(tmp_path / "c.toml", accounts)
    assert len(config.accounts) == 2
    assert Cswap.matches(rows[0], config.accounts[0])
    assert not Cswap.matches(rows[1], config.accounts[0])


def test_unmanaged_current_login_is_not_an_enrolled_identity(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "ai_sub_switch.backends.claude.subprocess.run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {"schemaVersion": 1, "active": {"email": "same@test", "managed": False}}
            ),
        ),
    )
    assert (
        Cswap("/bundled/cswap").active(
            (Account("a", "A", "claude", "same@test", True),)
        )
        is None
    )


def test_activation_resolves_the_exact_organization(monkeypatch):
    from types import SimpleNamespace

    commands = []
    row = {"email": "same@test", "organizationUuid": "org-b", "number": 2}
    account = Account("b", "Work", "claude", "same@test", True, "org-b")

    def run(command, **kwargs):
        commands.append(command)
        payload = {"schemaVersion": 1}
        if command[1] == "list":
            payload["accounts"] = [dict(row, organizationUuid="org-a", number=1), row]
        elif command[1] == "status":
            payload["active"] = dict(row, managed=True)
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload))

    monkeypatch.setattr("ai_sub_switch.backends.claude.subprocess.run", run)
    Cswap("/bundled/cswap").activate(account, (account,))
    assert commands[1] == ["/bundled/cswap", "switch", "2", "--json"]


def test_ambiguous_organization_import_preserves_config(tmp_path):
    from ai_sub_switch.config import ConfigError
    from ai_sub_switch.setup import import_accounts

    path = tmp_path / "config.toml"
    import_accounts(path, (Account("a", "Work", "claude", "same@test", True),))
    original = path.read_bytes()
    accounts = tuple(
        Account(org, org, "claude", "same@test", True, org)
        for org in ("org-a", "org-b")
    )
    with pytest.raises(ConfigError, match="Ambiguous organization"):
        import_accounts(path, accounts)
    assert path.read_bytes() == original


def test_codex_setup_creates_the_default_conductor_adapter(tmp_path, monkeypatch):
    from ai_sub_switch import setup
    from ai_sub_switch.config import load_config

    monkeypatch.setattr(setup, "managed_version", lambda name: "2.1.332")
    path = tmp_path / "config.toml"
    path.write_text(
        'schema_version = 1\norder = ["a"]\n'
        '[[accounts]]\nid = "a"\nprovider = "claude"\nbackend_ref = "a@x"\n'
    )
    status = setup.set_handoff(
        path,
        True,
        email="codex@example.com",
        profile=str(tmp_path),
        models="opus",
    )
    assert (status["enabled"], status["configured"], status["model"]) == (
        True,
        True,
        "gpt-6.2-sol",
    )
    config = load_config(path)
    (adapter,) = config.adapters
    assert adapter.codex_profile == tmp_path
    assert config.mappings[0].target.effort == "high"

    status = setup.set_handoff(path, True, model="gpt-5.5")
    assert status["model"] == "gpt-5.5"
    assert load_config(path).mappings[0].target.effort == "medium"
    with pytest.raises(ConfigError, match="Choose a Codex model"):
        setup.set_handoff(path, True, model="gpt-6-astra")


@pytest.fixture
def configured(tmp_path):
    """Codex set up for Claude chats; handoff off, no Codex to Claude rows yet."""
    path = tmp_path / "config.toml"
    path.write_text(
        'schema_version = 1\norder = ["a", "codex"]\nhandoff = false\n'
        '[[accounts]]\nid = "a"\nprovider = "claude"\nbackend_ref = "a@x"\n'
        '[[accounts]]\nid = "codex"\nprovider = "codex"\n'
        'backend_ref = "codex@example.com"\n'
        '[[adapters]]\nid = "conductor"\nkind = "conductor"\n'
        f'codex_profile = "{tmp_path}"\n'
        '[[mappings]]\nsource_provider = "claude"\nsource_model = "opus"\n'
        'destination_provider = "codex"\ndestination_account = "codex"\n'
        'target_model = "gpt-6.2-sol"\neffort = "high"\n'
    )
    return path


def test_enabling_handoff_maps_every_codex_model_to_the_default_claude(
    configured, monkeypatch
):
    from ai_sub_switch import setup

    monkeypatch.setattr(setup, "managed_version", lambda name: "2.1.332")
    status = setup.set_handoff(configured, True)
    assert status["enabled"] is True
    to_claude = {row["source"]: row["target"] for row in status["to_claude"]}
    assert to_claude == {
        "gpt-6.2-sol": "opus-5-5-1m",
        "gpt-5.5": "opus-5-5-1m",
        "*": "opus-5-5-1m",
    }
    assert all(
        rule.target.effort == "high"
        for rule in load_config(configured).mappings
        if rule.source_provider == "codex"
    )


def test_one_codex_model_can_point_at_another_claude_model(configured, monkeypatch):
    from ai_sub_switch import setup

    monkeypatch.setattr(setup, "managed_version", lambda name: "2.1.332")
    setup.set_handoff(configured, True)
    status = setup.set_handoff(
        configured, True, source="gpt-5.5", target="sonnet-5-5-1m"
    )
    to_claude = {row["source"]: row["target"] for row in status["to_claude"]}
    assert to_claude["gpt-5.5"] == "sonnet-5-5-1m"
    assert to_claude["gpt-6.2-sol"] == "opus-5-5-1m"
    with pytest.raises(ConfigError):
        setup.set_handoff(configured, True, source="gpt-5.5", target="opus-4-8")
    with pytest.raises(ConfigError, match="Choose a Codex model"):
        setup.set_handoff(configured, True, source="gpt-6-astra", target="")


def test_reenabling_handoff_keeps_chosen_claude_models(configured, monkeypatch):
    from ai_sub_switch import setup

    monkeypatch.setattr(setup, "managed_version", lambda name: "2.1.332")
    setup.set_handoff(configured, True)
    setup.set_handoff(configured, True, source="*", target="sonnet-5-5-1m")
    setup.set_handoff(configured, False)
    assert setup.set_handoff(configured, False)["enabled"] is False
    status = setup.set_handoff(configured, True)
    to_claude = {row["source"]: row["target"] for row in status["to_claude"]}
    assert to_claude["*"] == "sonnet-5-5-1m"
    assert len(status["to_claude"]) == 3


def test_handoff_needs_the_installed_claude_version(configured, monkeypatch):
    from ai_sub_switch import setup

    def missing(name):
        raise OSError("no managed claude")

    monkeypatch.setattr(setup, "managed_version", missing)
    original = configured.read_bytes()
    with pytest.raises(ConfigError, match="Choose a Claude model"):
        setup.set_handoff(configured, True)
    assert configured.read_bytes() == original


def test_codex_model_change_needs_no_claude_catalog_once_routed(
    configured, monkeypatch
):
    from ai_sub_switch import setup

    monkeypatch.setattr(setup, "managed_version", lambda name: "2.1.332")
    setup.set_handoff(configured, True)

    def missing(name):
        raise OSError("no managed claude")

    monkeypatch.setattr(setup, "managed_version", missing)
    status = setup.set_handoff(configured, True, model="gpt-5.5")
    assert status["model"] == "gpt-5.5"
    assert setup.set_handoff(configured, True)["enabled"] is True
    with pytest.raises(ConfigError, match="Choose a Claude model"):
        setup.set_handoff(configured, True, source="gpt-5.5", target="sonnet-5-5-1m")


def _catalog_with_codex_model(tmp_path, model_id):
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures/model-catalog-cache.json"

    def decode(value):
        while isinstance(value, str):
            value = json.loads(value)
        return value

    inner = decode(decode(json.loads(fixture.read_text())["catalog"])["catalog"])
    models = inner["harnesses"]["codex"]["configs"][0]["models"]
    models.append(dict(models[0], id=model_id, label="GPT-7"))
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"catalog": {"catalog": inner}}))
    return path


def test_new_codex_models_follow_the_other_codex_models_route(
    configured, monkeypatch, tmp_path
):
    from ai_sub_switch import catalog, setup

    monkeypatch.setattr(setup, "managed_version", lambda name: "2.1.332")
    setup.set_handoff(configured, True)
    setup.set_handoff(configured, True, source="*", target="sonnet-5-5-1m")
    monkeypatch.setattr(
        catalog, "CATALOG", _catalog_with_codex_model(tmp_path, "gpt-7")
    )
    status = setup.set_handoff(configured, True)
    to_claude = {row["source"]: row["target"] for row in status["to_claude"]}
    assert to_claude["gpt-7"] == "sonnet-5-5-1m"
    assert to_claude["gpt-5.5"] == "opus-5-5-1m"


def test_unreadable_codex_catalog_asks_for_a_codex_model(
    configured, monkeypatch, tmp_path
):
    from ai_sub_switch import catalog, setup

    monkeypatch.setattr(setup, "managed_version", lambda name: "2.1.332")
    monkeypatch.setattr(catalog, "CATALOG", tmp_path / "missing.json")
    with pytest.raises(ConfigError, match="Choose a Codex model"):
        setup.set_handoff(configured, True)
