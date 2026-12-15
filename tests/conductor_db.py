"""A Conductor database with the columns the engine reads (Conductor 0.103.0)."""

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE workspaces(local_id TEXT, state TEXT, workspace_path TEXT,
                        hosting_server_url TEXT);
CREATE TABLE sessions(id TEXT, workspace_id TEXT, agent_type TEXT, status TEXT,
                      is_hidden INTEGER, closed_at TEXT, model TEXT,
                      claude_effort_level TEXT, codex_thinking_level TEXT, title TEXT);
CREATE TABLE session_events(event_id TEXT, session_id TEXT, session_index INTEGER,
                            event_type TEXT, content TEXT, received_at TEXT,
                            reverted_at TEXT);
"""


def make_db(path: Path, workspace: str = "ws", workspace_path: str = "/w") -> Path:
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO workspaces VALUES(?,'ready',?,NULL)",
            (workspace, workspace_path),
        )
    return path


def add_chat(
    path,
    session,
    *,
    agent="claude",
    model="opus",
    claude_effort="high",
    codex_effort="medium",
    status="idle",
    workspace="ws",
    title=None,
):
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO sessions VALUES(?,?,?,?,0,NULL,?,?,?,?)",
            (
                session,
                workspace,
                agent,
                status,
                model,
                claude_effort,
                codex_effort,
                title or f"Chat {session}",
            ),
        )


def _next_index(db, session):
    return db.execute(
        "SELECT COALESCE(MAX(session_index),-1)+1 FROM session_events WHERE session_id=?",
        (session,),
    ).fetchone()[0]


def add_user_turn(
    path,
    session,
    turn,
    *,
    message="hello",
    state="sent",
    event_id=None,
    received_at="2026-12-15T10:00:00Z",
):
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO session_events VALUES(?,?,?,'userMessage',?,?,NULL)",
            (
                event_id or f"user-{turn}",
                session,
                _next_index(db, session),
                json.dumps({"turnId": turn, "state": state, "message": message}),
                received_at,
            ),
        )


def add_agent_event(
    path, session, turn, payload, *, event_id, received_at="2026-12-15T10:00:05Z"
):
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO session_events VALUES(?,?,?,'agent',?,?,NULL)",
            (
                event_id,
                session,
                _next_index(db, session),
                json.dumps({"turnId": turn, "rawPayload": payload}),
                received_at,
            ),
        )


CLAUDE_LIMIT = [
    {
        "type": "rate_limit_event",
        "rate_limit_info": {
            "status": "rejected",
            "rateLimitType": "five_hour",
            "resetsAt": 1765900000,
        },
    },
    {"type": "assistant", "error": "rate_limit", "api_error_status": 429},
]
