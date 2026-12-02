from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ai_sub_switch.contracts import Binding, verify_binding
from ai_sub_switch.domain import Account, Availability


def test_other_codex_profile_is_ineligible():
    binding = Binding(
        "codex", "account", "scope", Path("/runtime"), "profile", datetime.now(UTC)
    )
    assert verify_binding(binding, replace(binding, verified_at=datetime.now(UTC)))
    assert not verify_binding(binding, replace(binding, profile="different"))


class StoredClaude:
    account = Account("a", "Personal", "claude", "private", True)

    def enrolled(self):
        return (self.account,)

    def active(self, accounts):
        assert accounts == (self.account,)
        return self.account.id

    def usage(self, accounts):
        return {
            a.id: Availability(a.id, "ready", None, datetime.now(UTC), "")
            for a in accounts
        }


def test_standalone_without_conductor(monkeypatch):
    from ai_sub_switch.backends.claude import DefaultClaudeBackend

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_SECURESTORAGE_CONFIG_DIR", raising=False)
    backend = DefaultClaudeBackend(StoredClaude(), Path("/bundled-engine"))
    (account,) = backend.enrolled()
    binding = backend.binding(account)
    assert backend.active(binding.scope_id) == account.id
    assert backend.usage(account, binding).state == "ready"


def test_custom_profile_is_not_treated_as_default(monkeypatch):
    from ai_sub_switch.backends.claude import DefaultClaudeBackend

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/custom")
    with pytest.raises(ValueError, match="profile"):
        DefaultClaudeBackend(StoredClaude(), Path("/bundled-engine")).enrolled()


def test_bound_codex_rejects_another_account_and_cannot_activate(tmp_path):
    import sys

    from ai_sub_switch.backends.codex import BoundCodexBackend

    profile = tmp_path / "selected profile"
    profile.mkdir()
    harness = tmp_path / "codex"
    harness.write_text(
        f"#!{sys.executable}\n"
        "import sys, json, os\n"
        "for line in sys.stdin:\n"
        "  msg = json.loads(line)\n"
        "  if 'id' not in msg: continue\n"
        "  result = {'server':'fixture'}\n"
        "  if msg['method'] == 'account/read':\n"
        "    assert msg['params'] == {'refreshToken': False}\n"
        "    result = {'account': {'type': 'chatgpt', 'email': 'fixture@example.invalid'}}\n"
        "  if msg['method'] == 'account/rateLimits/read':\n"
        "    result = {'rateLimits': {'primary': {'usedPercent': 25}}}\n"
        "  print(json.dumps({'id': msg['id'], 'result': result}), flush=True)\n"
    )
    harness.chmod(0o700)
    account = Account("codex", "Codex", "codex", "fixture@example.invalid", True)
    backend = BoundCodexBackend(harness, profile, account)
    binding = backend.binding()
    assert backend.active(binding.scope_id) == account.id
    assert not backend.can_activate(account)
    reading = backend.usage(account, binding)
    assert (reading.state, reading.five_hour_pct, reading.seven_day_pct) == (
        "ready",
        25.0,
        None,
    )
    assert backend.usage(account, replace(binding, profile="other")).state == "unknown"
    wrong = BoundCodexBackend(
        harness, profile, replace(account, backend_ref="other@example.invalid")
    )
    assert wrong.active(wrong.binding().scope_id) is None


def test_codex_windows_map_to_five_hour_and_seven_day():
    from ai_sub_switch.backends.codex import _window_percentages

    assert _window_percentages(
        {
            "primary": {"usedPercent": 10, "windowDurationMins": 10080},
            "secondary": {"usedPercent": 40, "windowDurationMins": 300},
        }
    ) == (40.0, 10.0)
    assert _window_percentages(
        {"primary": {"usedPercent": 5}, "secondary": {"usedPercent": 60}}
    ) == (5.0, 60.0)
