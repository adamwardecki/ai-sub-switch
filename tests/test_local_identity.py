import json
import subprocess
import sys
from pathlib import Path

import pytest

from ai_sub_switch.backends.claude import Cswap
from ai_sub_switch.domain import Account


@pytest.fixture
def local_login(tmp_path, monkeypatch):
    from claude_swap import paths

    config = tmp_path / ".claude.json"
    sequence = tmp_path / "sequence.json"
    monkeypatch.setattr(paths, "get_global_config_path", lambda: config)
    monkeypatch.setattr(paths, "get_backup_root", lambda: tmp_path)

    def no_command(*args, **kwargs):
        raise subprocess.TimeoutExpired("cswap status", 30)

    monkeypatch.setattr("ai_sub_switch.backends.claude.subprocess.run", no_command)
    config.write_text(
        json.dumps(
            {
                "oauthAccount": {
                    "emailAddress": "same@test",
                    "organizationUuid": "org-b",
                }
            }
        )
    )
    sequence.write_text(
        json.dumps(
            {
                "accounts": {
                    "1": {
                        "email": "same@test",
                        "organizationUuid": "org-a",
                        "alias": "A",
                    },
                    "2": {
                        "email": "same@test",
                        "organizationUuid": "org-b",
                        "alias": "B",
                    },
                }
            }
        )
    )
    provider = Cswap(str(Path(sys.executable).absolute().with_name("cswap")))
    accounts = tuple(
        Account(org, org, "claude", "same@test", True, org)
        for org in ("org-a", "org-b")
    )
    return provider, accounts, config, sequence


def test_bundled_identity_check_does_not_fetch_usage(local_login):
    provider, accounts, config, _ = local_login
    assert provider.active(accounts) == "org-b"
    config.write_text(
        json.dumps(
            {
                "oauthAccount": {
                    "emailAddress": "same@test",
                    "organizationUuid": "org-a",
                }
            }
        )
    )
    assert provider.active(accounts) == "org-a"


@pytest.mark.parametrize(
    "target,value",
    [
        ("config", "{}"),
        ("config", "{"),
        ("config", "[]"),
        ("config", '{"oauthAccount": null}'),
        ("config", '{"oauthAccount": {"emailAddress": "other@test"}}'),
        ("sequence", '{"accounts": {}}'),
        ("sequence", "{"),
        ("sequence", '{"accounts": []}'),
        ("sequence", '{"accounts": {"1": null}}'),
        (
            "sequence",
            '{"accounts": {"1": {"email": "same@test", "organizationUuid": "org-b", "kind": "api_key"}}}',
        ),
        (
            "sequence",
            '{"accounts": {"1": {"email": "same@test", "organizationUuid": "org-b"}, "2": {"email": "same@test", "organizationUuid": "org-b"}}}',
        ),
    ],
)
def test_unknown_or_ambiguous_local_login_fails_closed(local_login, target, value):
    provider, accounts, config, sequence = local_login
    (config if target == "config" else sequence).write_text(value)
    assert provider.active(accounts) is None


def test_missing_login_fails_closed(local_login):
    provider, accounts, config, _ = local_login
    config.unlink()
    assert provider.active(accounts) is None
