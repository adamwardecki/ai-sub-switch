from pathlib import Path

import pytest

from ai_sub_switch.config import ConfigError, load_config

EXAMPLE = Path(__file__).parents[1] / "examples" / "config.toml"


def test_example_encodes_two_claude_accounts_and_codex():
    config = load_config(EXAMPLE)
    assert config.order == ("claude-a", "claude-b", "codex")
    assert [account.provider for account in config.accounts] == [
        "claude",
        "claude",
        "codex",
    ]
    directions = {(m.source_provider, m.destination_provider) for m in config.mappings}
    assert directions == {("claude", "codex"), ("codex", "claude")}
    assert config.handoff is True


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ('"claude-b", "codex"', '"claude-a", "codex"', "duplicate"),
        ('"claude-b", "codex"', '"typo", "codex"', "unknown"),
        ('provider = "codex"', 'provider = "unsupported"', "unsupported"),
        ("schema_version = 1", 'schema_version = 1\napi_key = "test"', "unknown"),
        ("handoff = true", 'handoff_consent = ["codex"]', "unknown"),
        ("handoff = true", 'handoff = "yes"', "true or false"),
    ],
)
def test_invalid_configuration_reports_the_problem(tmp_path, old, new, reason):
    path = tmp_path / "config.toml"
    path.write_text(EXAMPLE.read_text().replace(old, new, 1))
    with pytest.raises(ConfigError, match=reason):
        load_config(path)


def test_missing_adapters_default_to_local_conductor(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        'schema_version = 1\norder = ["a"]\n'
        '[[accounts]]\nid = "a"\nprovider = "claude"\nbackend_ref = "a@x"\n'
    )
    config = load_config(path)
    assert [adapter.instance_id for adapter in config.adapters] == ["conductor"]
    assert (
        config.adapters[0].database
        == Path(
            "~/Library/Application Support/com.conductor.app/conductor.db"
        ).expanduser()
    )
    assert config.conductor_db == config.adapters[0].database


@pytest.mark.parametrize(
    "content",
    [
        "schema_version = 2\norder = []\naccounts = []\n",
        'schema_version = 1\nconductor_db = "x"\norder = []\naccounts = []\n',
    ],
)
def test_only_schema_one_is_accepted(tmp_path, content):
    path = tmp_path / "config.toml"
    path.write_text(content)
    with pytest.raises(ConfigError):
        load_config(path)
