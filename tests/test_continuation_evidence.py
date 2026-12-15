import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conductor_db import add_chat, add_user_turn, make_db

from ai_sub_switch.adapters.conductor import Conductor
from ai_sub_switch.contracts import Binding, Candidate
from ai_sub_switch.domain import Account, BlockedTurn, ModelChoice
from ai_sub_switch.probe import Probe
from ai_sub_switch.queue import Queue

PROBES = {
    "detect": Probe(True),
    "retry": Probe(True),
    "handoff_codex": Probe(True),
    "handoff_claude": Probe(True),
}

WORKSPACE = "11111111-1111-4111-8111-111111111111"
SOURCE = "22222222-2222-4222-8222-222222222222"
SOURCE_TURN = "33333333-3333-4333-8333-333333333333"
DESTINATION = "44444444-4444-4444-8444-444444444444"
DESTINATION_TURN = "55555555-5555-4555-8555-555555555555"
NOW = datetime(2026, 11, 27, 20, tzinfo=UTC)


@pytest.fixture
def handoff(tmp_path):
    host_db = tmp_path / "conductor.sqlite"
    queue_db = tmp_path / "recovery.sqlite"
    turn = BlockedTurn(
        WORKSPACE,
        SOURCE,
        SOURCE_TURN,
        "quota-event",
        "claude",
        ModelChoice("claude", "sonnet", "high"),
        NOW,
        None,
    )
    target = Candidate(
        Account("codex", "Codex", "codex", "fixture@example.invalid", True),
        ModelChoice("codex", "gpt-6.2-sol", "high"),
        Binding("codex", "codex", "profile", Path("/codex"), "/profile", NOW),
        "continue_new_chat",
    )
    with Queue(queue_db) as queue:
        queue.add(turn)
        intent = queue.create_intent(turn, target)
        assert queue.record_submission(intent, NOW, DESTINATION)
    marker = f"AISUB-{intent.id}"
    content = (
        f"@⟦Transcript of Source.md⟧(.context%2Fattachments%2Ff1xtur%2F"
        f"session-transcript-{SOURCE}.md) Read the attached transcript and "
        f"continue the unfinished request. Handoff reference {marker}."
    )
    make_db(host_db, workspace=WORKSPACE)
    add_chat(host_db, SOURCE, agent="claude", model="sonnet", workspace=WORKSPACE)
    add_chat(
        host_db,
        DESTINATION,
        agent="codex",
        model="gpt-6.2-sol",
        claude_effort="low",
        codex_effort="high",
        workspace=WORKSPACE,
    )
    add_user_turn(
        host_db, SOURCE, SOURCE_TURN, message="source", event_id="source-event"
    )
    add_user_turn(
        host_db, DESTINATION, DESTINATION_TURN, message=content, event_id="sent-event"
    )
    return host_db, queue_db


def test_conductor_reconciles_exact_sent_handoff_after_restart(handoff):
    from ai_sub_switch.adapters.conductor_retry import ConductorRetryAdapter

    host_db, queue_db = handoff
    with Queue(queue_db) as queue:
        (intent,) = queue.unresolved()
        adapter = ConductorRetryAdapter("conductor", host_db, None, None, queue, PROBES)
        receipt = adapter.reconcile(intent)
        assert receipt is not None
        assert receipt.destination_session == DESTINATION
        assert receipt.source_turn == SOURCE_TURN
        assert receipt.sent_event_id == "sent-event"
        assert receipt.destination_turn == DESTINATION_TURN
        assert receipt.transcript_ref == f"session-transcript-{SOURCE}.md"
        assert queue.reconcile_receipt(intent, receipt)
        assert not queue.has_uncertain()


@pytest.mark.parametrize(
    "change",
    [
        f"UPDATE session_events SET content=json_set(content,'$.turnId','other') WHERE session_id='{SOURCE}'",
        f"UPDATE session_events SET content=json_set(content,'$.state','queued') WHERE session_id='{SOURCE}'",
        "UPDATE session_events SET content=json_set(content,'$.message',replace(json_extract(content,'$.message'),'%2Fsession-transcript','%2Fother-session-transcript')) WHERE event_id='sent-event'",
        f"UPDATE sessions SET agent_type='codex' WHERE id='{SOURCE}'",
        "UPDATE sessions SET workspace_id='other' WHERE agent_type='codex'",
        "UPDATE sessions SET agent_type='claude' WHERE agent_type='codex'",
        "UPDATE sessions SET model='other' WHERE agent_type='codex'",
        "UPDATE sessions SET codex_thinking_level='low' WHERE agent_type='codex'",
        "UPDATE session_events SET reverted_at='reverted' WHERE event_id='sent-event'",
        "UPDATE session_events SET content='invalid json' WHERE event_id='sent-event'",
        "UPDATE session_events SET content=json_set(content,'$.state','draft') WHERE event_id='sent-event'",
        "UPDATE session_events SET content=json_set(content,'$.message','different content') WHERE event_id='sent-event'",
        f"UPDATE session_events SET reverted_at='reverted' WHERE session_id='{SOURCE}'",
        f"UPDATE session_events SET content='invalid json' WHERE session_id='{SOURCE}'",
        f"INSERT INTO session_events SELECT 'duplicate',session_id,session_index+10,event_type,content,received_at,NULL FROM session_events WHERE session_id='{DESTINATION}'",
    ],
)
def test_conductor_requires_unambiguous_sent_handoff(handoff, change):
    host_db, queue_db = handoff
    with sqlite3.connect(host_db) as db:
        db.execute(change)
    with Queue(queue_db) as queue:
        (intent,) = queue.unresolved()
        assert Conductor(host_db).continuation_receipt(intent) is None
        assert queue.has_uncertain()


def test_transcript_filename_in_plain_text_is_not_an_attachment_receipt(handoff):
    host_db, queue_db = handoff
    with sqlite3.connect(host_db) as db:
        db.execute(
            "UPDATE session_events SET content=json_set(content,'$.message',"
            "substr(json_extract(content,'$.message'),"
            "instr(json_extract(content,'$.message'),'session-transcript-'))) "
            "WHERE event_id='sent-event'"
        )
    with Queue(queue_db) as queue:
        (intent,) = queue.unresolved()
        assert Conductor(host_db).continuation_receipt(intent) is None


def test_conductor_confirms_a_codex_chat_continued_in_claude(tmp_path):
    host_db = tmp_path / "conductor.sqlite"
    turn = BlockedTurn(
        WORKSPACE,
        SOURCE,
        SOURCE_TURN,
        "limit-event",
        "codex",
        ModelChoice("codex", "gpt-6.2-sol", "high"),
        NOW,
        None,
    )
    model = ModelChoice("claude", "opus-5-5-1m", "high")
    target = Candidate(
        Account("c1", "Mine", "claude", "fixture@example.invalid", True),
        model,
        Binding("claude", "c1", "claude:default", Path("/claude"), "default", NOW),
        "continue_new_chat",
    )
    with Queue(tmp_path / "recovery.sqlite") as queue:
        queue.add(turn)
        intent = queue.create_intent(turn, target)
        assert queue.record_submission(intent, NOW, DESTINATION)
        (intent,) = queue.unresolved()
        content = (
            f"@⟦Transcript of Source.md⟧(.context%2Fattachments%2Ff1xtur%2F"
            f"session-transcript-{SOURCE}.md) Read the attached transcript and "
            f"continue the unfinished request. Handoff reference AISUB-{intent.id}."
        )
        make_db(host_db, workspace=WORKSPACE)
        add_chat(
            host_db, SOURCE, agent="codex", model="gpt-6.2-sol", workspace=WORKSPACE
        )
        # The two effort columns differ, so reading the wrong one is caught.
        add_chat(
            host_db,
            DESTINATION,
            agent="claude",
            model="opus-5-5-1m",
            claude_effort="high",
            codex_effort="low",
            workspace=WORKSPACE,
        )
        add_user_turn(host_db, SOURCE, SOURCE_TURN, message="source")
        add_user_turn(
            host_db,
            DESTINATION,
            DESTINATION_TURN,
            message=content,
            event_id="sent-event",
        )
        receipt = Conductor(host_db).continuation_receipt(intent)
        assert receipt is not None
        assert receipt.destination_session == DESTINATION
        assert receipt.destination_turn == DESTINATION_TURN
        assert receipt.sent_event_id == "sent-event"
        assert receipt.model == model
        assert receipt.transcript_ref == f"session-transcript-{SOURCE}.md"
        assert queue.reconcile_receipt(intent, receipt)
        with sqlite3.connect(host_db) as db:
            db.execute(
                "UPDATE sessions SET claude_effort_level='low' WHERE id=?",
                (DESTINATION,),
            )
        assert Conductor(host_db).continuation_receipt(intent) is None
