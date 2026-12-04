import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ai_sub_switch.adapters.conductor import Conductor
from ai_sub_switch.contracts import Binding, Candidate
from ai_sub_switch.domain import Account, BlockedTurn, ModelChoice
from ai_sub_switch.probe import Probe
from ai_sub_switch.queue import Queue

PROBES = {"detect": Probe(True), "retry": Probe(True), "codex": Probe(True)}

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
    with sqlite3.connect(host_db) as db:
        db.executescript("""
            CREATE TABLE workspaces(local_id TEXT,state TEXT);
            CREATE TABLE sessions(id TEXT,workspace_id TEXT,agent_type TEXT,model TEXT,
                                  codex_thinking_level TEXT,is_hidden INTEGER);
            CREATE TABLE session_messages(id TEXT,session_id TEXT,role TEXT,turn_id TEXT,
                                          content TEXT,model TEXT,sent_at TEXT,cancelled_at TEXT);
            CREATE TABLE session_events(event_id TEXT, session_id TEXT,event_type TEXT,
                                        reverted_at TEXT,content TEXT);
        """)
        db.execute("INSERT INTO workspaces VALUES(?,'ready')", (WORKSPACE,))
        db.execute(
            "INSERT INTO sessions VALUES(?,?,'claude','sonnet',NULL,0)",
            (SOURCE, WORKSPACE),
        )
        db.execute(
            "INSERT INTO sessions VALUES(?,?,'codex','gpt-6.2-sol','high',0)",
            (DESTINATION, WORKSPACE),
        )
        db.execute(
            "INSERT INTO session_messages VALUES('source',?,'user',?,'source','sonnet','sent',NULL)",
            (SOURCE, SOURCE_TURN),
        )
        db.execute(
            "INSERT INTO session_messages VALUES('destination',?,'user',?,?,'gpt-6.2-sol','sent',NULL)",
            (DESTINATION, DESTINATION_TURN, content),
        )
        event = {"state": "sent", "turnId": DESTINATION_TURN, "message": content}
        db.execute(
            "INSERT INTO session_events VALUES('sent-event',?,'userMessage',NULL,?)",
            (DESTINATION, json.dumps(event)),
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
        assert receipt.transcript_ref == f"session-transcript-{SOURCE}.md"
        assert queue.reconcile_receipt(intent, receipt)
        assert not queue.has_uncertain()


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE session_messages SET sent_at=NULL WHERE id='destination'",
        "UPDATE session_messages SET cancelled_at='cancelled' WHERE id='destination'",
        "UPDATE session_messages SET turn_id='other' WHERE id='source'",
        "UPDATE session_messages SET model='other' WHERE id='destination'",
        "UPDATE sessions SET workspace_id='other' WHERE agent_type='codex'",
        "UPDATE sessions SET agent_type='claude' WHERE agent_type='codex'",
        "UPDATE sessions SET model='other' WHERE agent_type='codex'",
        "UPDATE sessions SET codex_thinking_level='low' WHERE agent_type='codex'",
        "UPDATE session_events SET reverted_at='reverted'",
        "UPDATE session_events SET content='invalid json'",
        "UPDATE session_events SET content=json_set(content,'$.state','draft')",
        "UPDATE session_events SET content=json_set(content,'$.message','different content')",
        "UPDATE session_messages SET content=replace(content,'%2Fsession-transcript','%2Fother-session-transcript')",
        "INSERT INTO session_events SELECT 'duplicate',session_id,event_type,NULL,content FROM session_events",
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
            "UPDATE session_messages SET content=substr(content, instr(content, 'session-transcript-')) WHERE id='destination'"
        )
        db.execute(
            "UPDATE session_events SET content=json_set(content,'$.message',(SELECT content FROM session_messages WHERE id='destination'))"
        )
    with Queue(queue_db) as queue:
        (intent,) = queue.unresolved()
        assert Conductor(host_db).continuation_receipt(intent) is None
