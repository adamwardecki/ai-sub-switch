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
