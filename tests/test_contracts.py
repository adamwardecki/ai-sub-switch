from ai_sub_switch import providers, recovery


def test_unknown_capability_is_unavailable():
    from ai_sub_switch.contracts import Capabilities

    capabilities = Capabilities()
    assert capabilities.same_chat_retry is False
    assert capabilities.transcript_handoff is False


def test_existing_provider_imports_remain_valid():
    from ai_sub_switch.adapters import BUILTIN_HOSTS
    from ai_sub_switch.backends import BUILTIN_PROVIDERS
    from ai_sub_switch.backends.claude import resolve_cswap

    assert BUILTIN_PROVIDERS["claude"] is providers.Cswap
    assert BUILTIN_PROVIDERS["codex"] is providers.Codex
    assert BUILTIN_HOSTS["conductor"] is recovery.Conductor
    assert resolve_cswap is providers.resolve_cswap


def test_recovery_origin_round_trips(tmp_path):
    from datetime import UTC, datetime

    from ai_sub_switch.contracts import RecoveryKey
    from ai_sub_switch.domain import BlockedTurn, ModelChoice

    origin = RecoveryKey("source-host", "workspace", "source-chat", "source-turn")
    turn = BlockedTurn(
        "workspace",
        "destination-chat",
        "destination-turn",
        "quota-event",
        "account",
        ModelChoice("claude", "model", None),
        datetime.now(UTC),
        None,
        host_instance="destination-host",
        origin_key=origin,
    )
    with recovery.Queue(tmp_path / "queue.sqlite") as queue:
        queue.add(turn)
    with recovery.Queue(tmp_path / "queue.sqlite") as queue:
        assert queue.pending() == [turn]
