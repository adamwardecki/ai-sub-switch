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
    cfg = replace(config(), handoff=True)
    host = Host(Capabilities(True, True), lambda item: item.account != DESTINATION)
    assert select(cfg, host).account == ALTERNATE


def test_retry_only_host_rejects_cross_provider():
    cfg = replace(config(alternate=False), handoff=True)
    assert select(cfg, Host(Capabilities(same_chat_retry=True))) is None


def test_handoff_requires_mapping_and_consent():
    host = Host(Capabilities(True, True))
    cfg = config(alternate=False)
    assert select(cfg, host) is None
    consented = replace(cfg, handoff=True)
    assert select(replace(consented, mappings=()), host) is None
    selected = select(consented, host)
    assert selected.account == DESTINATION
    assert selected.action == "continue_new_chat"
    assert selected.model == CODEX


CONSENT = "Transcript transfer requires consent"
CODEX_SOURCE = ModelChoice("codex", "gpt-astra", "high")
CODEX_TURN = BlockedTurn("ws", "s", "t", "e", DESTINATION.id, CODEX_SOURCE, NOW, None)
TO_CLAUDE = ModelMapping(
    "codex", "*", "claude", None, ModelChoice("claude", "opus", "high")
)


class ActiveBackend(Backend):
    def __init__(self, active):
        self.current = active

    def active(self, scope_id):
        return self.current


def select_codex(cfg, active):
    from ai_sub_switch.rules import eligible_candidates, select_recovery

    providers = {"claude": ActiveBackend(active), "codex": Backend()}
    rejected = {}
    found = eligible_candidates(
        CODEX_TURN,
        cfg,
        Host(Capabilities(False, True)),
        providers,
        NOW,
        rejections=rejected,
    )
    return select_recovery(CODEX_TURN, found), rejected


def test_codex_source_hands_off_to_the_active_claude_account_first():
    cfg = replace(config(), mappings=(TO_CLAUDE,), handoff=True)
    selected, rejected = select_codex(cfg, ALTERNATE.id)
    assert selected.account == ALTERNATE
    assert selected.model == ModelChoice("claude", "opus", "high")
    assert DESTINATION.id not in rejected  # the source is skipped, not "unsupported"


def test_exact_mapping_wins_over_the_wildcard():
    exact = ModelMapping(
        "codex", "gpt-astra", "claude", None, ModelChoice("claude", "sonnet", "high")
    )
    cfg = replace(config(), mappings=(TO_CLAUDE, exact), handoff=True)
    assert select_codex(cfg, SOURCE.id)[0].model.model == "sonnet"


def test_handoff_off_blocks_both_directions():
    cfg = replace(config(), mappings=(MAPPING, TO_CLAUDE))
    selected, rejected = select_codex(cfg, SOURCE.id)
    assert selected is None
    assert rejected[SOURCE.id] == rejected[ALTERNATE.id] == CONSENT
    rejections = {}
    from ai_sub_switch.rules import eligible_candidates

    found = eligible_candidates(
        TURN,
        cfg,
        Host(Capabilities(False, True)),
        {"claude": Backend(), "codex": Backend()},
        NOW,
        rejections=rejections,
    )
    assert found == ()
    assert rejections[DESTINATION.id] == CONSENT


def test_unreadable_active_login_keeps_configured_order():
    class Raising(ActiveBackend):
        def active(self, scope_id):
            raise OSError("login unreadable")

    cfg = replace(config(), mappings=(TO_CLAUDE,), handoff=True)
    from ai_sub_switch.rules import eligible_candidates

    providers = {"claude": Raising(None), "codex": Backend()}
    found = eligible_candidates(
        CODEX_TURN, cfg, Host(Capabilities(False, True)), providers, NOW
    )
    # Activation is possible for Claude, so both stay eligible, in order.
    assert [item.account for item in found] == [SOURCE, ALTERNATE]


def test_claude_source_without_retry_keeps_its_rejection_reason():
    from ai_sub_switch.rules import eligible_candidates

    rejected = {}
    eligible_candidates(
        TURN,
        replace(config(), handoff=True),
        Host(Capabilities(False, True)),
        {"claude": Backend(), "codex": Backend()},
        NOW,
        rejections=rejected,
    )
    assert rejected[SOURCE.id] == "Host does not support this recovery action"


def test_unscoped_exact_mapping_beats_scoped_wildcard():
    scoped = ModelMapping(
        "codex", "*", "claude", ALTERNATE.id, ModelChoice("claude", "haiku", "high")
    )
    exact = ModelMapping(
        "codex", "gpt-astra", "claude", None, ModelChoice("claude", "sonnet", "high")
    )
    cfg = replace(config(), mappings=(scoped, exact), handoff=True)
    assert select_codex(cfg, ALTERNATE.id)[0].model.model == "sonnet"
