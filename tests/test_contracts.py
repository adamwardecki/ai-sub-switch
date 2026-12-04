def test_unknown_capability_is_unavailable():
    from ai_sub_switch.contracts import Capabilities

    capabilities = Capabilities()
    assert capabilities.same_chat_retry is False
    assert capabilities.transcript_handoff is False


def test_recovery_origin_round_trips(tmp_path):
    from datetime import UTC, datetime

    from ai_sub_switch.domain import BlockedTurn, ModelChoice, RecoveryKey
    from ai_sub_switch.queue import Queue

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
    with Queue(tmp_path / "queue.sqlite") as queue:
        queue.add(turn)
    with Queue(tmp_path / "queue.sqlite") as queue:
        assert queue.pending() == [turn]
