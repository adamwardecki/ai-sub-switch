import json

import pytest

from ai_sub_switch.config import load_config
from ai_sub_switch.domain import Account
from ai_sub_switch.providers import Cswap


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
    from ai_sub_switch.providers import resolve_cswap

    executable = tmp_path / "bin" / "python"
    executable.parent.mkdir()
    backend = executable.with_name("cswap")
    backend.write_text("#!/bin/sh\n")
    backend.chmod(0o700)
    monkeypatch.setattr("sys.executable", str(executable))
    monkeypatch.setenv("PATH", "")
    assert resolve_cswap() == str(backend)


def test_setup_without_start_imports_accounts_without_launchctl(
    monkeypatch, tmp_path, capsys
):
    from ai_sub_switch.cli import main

    monkeypatch.setattr(
        Cswap, "enrolled", lambda _: (Account("a", "Work", "claude", "a@test", True),)
    )
    monkeypatch.setattr(
        "ai_sub_switch.cli.service_manager",
        lambda _: pytest.fail("unexpected service change"),
    )
    path = tmp_path / "config.toml"
    assert (
        main(
            ["--config", str(path), "--cswap", "/bundled/cswap", "setup", "--no-start"]
        )
        == 0
    )
    assert load_config(path).order == ("a",)


def test_setup_noninteractive_requires_explicit_service_enable(monkeypatch, tmp_path):
    from ai_sub_switch.cli import main

    monkeypatch.setattr(
        Cswap, "enrolled", lambda _: (Account("a", "Work", "claude", "a@test", True),)
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr(
        "ai_sub_switch.cli.service_manager",
        lambda _: pytest.fail("unexpected service change"),
    )
    assert (
        main(
            ["--config", str(tmp_path / "c.toml"), "--cswap", "/bundled/cswap", "setup"]
        )
        == 0
    )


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


def test_ambiguous_legacy_organization_import_preserves_config(tmp_path):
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
