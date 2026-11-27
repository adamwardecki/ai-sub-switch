from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ai_sub_switch.contracts import Binding, Capabilities, HostStatus
from ai_sub_switch.domain import (
    Account,
    Availability,
    BlockedTurn,
    Config,
    ModelChoice,
    ModelMapping,
)

NOW = datetime(2026, 11, 27, tzinfo=UTC)
SOURCE = Account("source", "Source", "claude", "source", True)
ALTERNATE = Account("alternate", "Alternate", "claude", "alternate", True)
DESTINATION = Account("dest", "Destination", "codex", "dest", True)
CLAUDE = ModelChoice("claude", "source-model", None)
CODEX = ModelChoice("codex", "target-model", "high")
TURN = BlockedTurn("ws", "session", "turn", "event", SOURCE.id, CLAUDE, NOW, None)
MAPPING = ModelMapping("claude", CLAUDE.model, "codex", None, CODEX)


class Host:
    def __init__(self, caps, supported=lambda _: True):
        self.caps = caps
        self.supported = supported

    def detect(self):
        return HostStatus(True, True, "")

    def capabilities(self, turn):
        return self.caps

    def binding(self, account):
        return Binding(
            account.provider, account.id, "profile", Path("/runtime"), "default", NOW
        )

    def supports(self, turn, candidate):
        return self.supported(candidate)


class Backend:
    def active(self, scope_id):
        return DESTINATION.id

    def usage(self, account, binding):
        return Availability(account.id, "ready", None, NOW, "")

    def can_activate(self, account):
        return account.provider == "claude"

    def fresh_for(self, account):
        return timedelta(minutes=1)


def config(alternate=True):
    accounts = (SOURCE, DESTINATION, ALTERNATE) if alternate else (SOURCE, DESTINATION)
    return Config(accounts, tuple(a.id for a in accounts), (MAPPING,), Path("/db"))


def select(cfg, host):
    from ai_sub_switch.rules import eligible_candidates, select_recovery

    providers = {"claude": Backend(), "codex": Backend()}
    return select_recovery(TURN, eligible_candidates(TURN, cfg, host, providers, NOW))


def test_skips_unsupported_first_fallback():
    cfg = replace(config(), handoff_consent=frozenset({"codex"}))
    host = Host(Capabilities(True, True), lambda item: item.account != DESTINATION)
    assert select(cfg, host).account == ALTERNATE


def test_retry_only_host_rejects_cross_provider():
    cfg = replace(config(alternate=False), handoff_consent=frozenset({"codex"}))
    assert select(cfg, Host(Capabilities(same_chat_retry=True))) is None


def test_handoff_requires_mapping_and_consent():
    host = Host(Capabilities(True, True))
    cfg = config(alternate=False)
    assert select(cfg, host) is None
    consented = replace(cfg, handoff_consent=frozenset({"codex"}))
    assert select(replace(consented, mappings=()), host) is None
    selected = select(consented, host)
    assert selected.account == DESTINATION
    assert selected.action == "continue_new_chat"
    assert selected.model == CODEX
