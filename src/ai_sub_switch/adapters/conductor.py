"""Read-only observation and recovery receipts for local Conductor chats."""

import json
import plistlib
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from ..contracts import Receipt, RecoveryIntent
from ..domain import BlockedTurn, ModelChoice

CONDUCTOR_APP = Path("/Applications/Conductor.app")


def conductor_version(app: Path = CONDUCTOR_APP) -> str:
    with (app / "Contents/Info.plist").open("rb") as stream:
        return plistlib.load(stream)["CFBundleShortVersionString"]


def continuation_prompt(intent_id: str) -> str:
    return (
        "Read the attached transcript and continue the unfinished request. "
        f"Handoff reference AISUB-{intent_id}."
    )


def quota_failure(events):
    rejection = None
    terminal = False
    for event in events:
        if event.get("parent_tool_use_id") or event.get("agent_id"):
            continue
        info = event.get("rate_limit_info") or {}
        if (
            event.get("type") == "rate_limit_event"
            and info.get("status") == "rejected"
            and info.get("rateLimitType") in {"five_hour", "seven_day"}
        ):
            reset = info.get("resetsAt")
            if type(reset) is int and 0 < reset < 4_102_444_800:
                rejection = datetime.fromtimestamp(reset, UTC)
        if (
            event.get("type") == "assistant"
            and event.get("error") == "rate_limit"
            and event.get("api_error_status") == 429
        ):
            terminal = True
    return rejection if terminal else None


class Conductor:
    def __init__(self, path):
        self.path = path.resolve()

    def _connect(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=1)
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        return closing(db)

    def codex_draft_workspace(self, workspace: str, session: str) -> Path | None:
        with self._connect() as db:
            row = db.execute(
                """
                SELECT w.workspace_path FROM sessions s
                JOIN workspaces w ON w.local_id=s.workspace_id
                WHERE s.id=? AND s.workspace_id=? AND s.agent_type='codex'
                    AND s.status='idle' AND COALESCE(s.is_hidden,0)=0 AND s.closed_at IS NULL
                    AND w.state='ready' AND COALESCE(w.hosting_server_url,'') IN ('','/')
                    AND NOT EXISTS (SELECT 1 FROM session_messages m WHERE m.session_id=s.id)
                """,
                (session, workspace),
            ).fetchone()
        if row is None or not row[0] or not Path(row[0]).is_absolute():
            return None
        return Path(row[0]).resolve(strict=True)

    def busy(self):
        with self._connect() as db:
            return bool(
                db.execute("""
                SELECT 1 FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id
                WHERE s.agent_type='claude' AND w.state='ready' AND
                COALESCE(s.is_hidden,0)=0 AND s.status IN ('working','waiting') LIMIT 1
            """).fetchone()
            )

    def blocked(self, session_id, since, account_id):
        with self._connect() as db:
            row = db.execute(
                """
                SELECT s.*, w.state workspace_state
                FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id WHERE s.id=?
            """,
                (session_id,),
            ).fetchone()
            if (
                not row
                or row["agent_type"] != "claude"
                or row["status"] not in {"idle", "error"}
                or row["workspace_state"] != "ready"
                or row["is_hidden"]
            ):
                return None
            message = db.execute(
                """
                SELECT turn_id,cancelled_at,sent_at FROM session_messages
                WHERE role='user' AND session_id=?
                ORDER BY COALESCE(sent_at,created_at) DESC,rowid DESC LIMIT 1
            """,
                (session_id,),
            ).fetchone()
            if (
                not message
                or not message["sent_at"]
                or message["cancelled_at"]
                or not message["turn_id"]
            ):
                return None
            events = db.execute(
                """
                SELECT event_id,received_at,content FROM session_events
                WHERE session_id=? AND event_type='agent' AND reverted_at IS NULL
                ORDER BY session_index DESC LIMIT 500
            """,
                (session_id,),
            ).fetchall()
        selected = []
        for item in reversed(events):
            body = json.loads(item["content"])
            if body.get("turnId") == message["turn_id"] and isinstance(
                body.get("rawPayload"), dict
            ):
                selected.append((item, body["rawPayload"]))
        reset = quota_failure([value for _, value in selected])
        if reset is None:
            return None
        item = next(
            item
            for item, value in reversed(selected)
            if value.get("type") == "assistant"
            and value.get("error") == "rate_limit"
            and not value.get("parent_tool_use_id")
            and not value.get("agent_id")
        )
        observed = datetime.fromisoformat(item["received_at"])
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=UTC)
        if observed < since:
            return None
        return BlockedTurn(
            row["workspace_id"],
            session_id,
            message["turn_id"],
            item["event_id"],
            account_id,
            ModelChoice("claude", row["model"], row["claude_effort_level"]),
            observed,
            reset,
        )

    def latest_turn(self, session_id):
        """Return (workspace, turn) of the latest sent user message, or None
        once the chat is hidden, deleted or its workspace is no longer ready."""
        with self._connect() as db:
            row = db.execute(
                """
                SELECT s.workspace_id, s.is_hidden, w.state workspace_state
                FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id WHERE s.id=?
            """,
                (session_id,),
            ).fetchone()
            if not row or row["is_hidden"] or row["workspace_state"] != "ready":
                return None
            message = db.execute(
                """
                SELECT turn_id FROM session_messages
                WHERE role='user' AND session_id=? AND sent_at IS NOT NULL
                ORDER BY sent_at DESC,rowid DESC LIMIT 1
            """,
                (session_id,),
            ).fetchone()
        return row["workspace_id"], message["turn_id"] if message else None

    def sessions(self):
        with self._connect() as db:
            return [
                row[0]
                for row in db.execute("""
                SELECT s.id FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id
                WHERE w.state='ready' AND s.agent_type='claude' AND COALESCE(s.is_hidden,0)=0
                AND s.status IN ('idle','error')
            """)
            ]

    def disposable_workspace(self, session):
        with self._connect() as db:
            row = db.execute(
                "SELECT workspace_id FROM sessions WHERE id=? AND title=? AND agent_type='claude' AND COALESCE(is_hidden,0)=0",
                (session, f"Disposable shared login test {session[:8]}"),
            ).fetchone()
        if row is None:
            raise RuntimeError("The disposable source chat could not be verified")
        return row[0]

    def title(self, turn):
        with self._connect() as db:
            names = db.execute(
                """
                SELECT id,title FROM sessions WHERE workspace_id=? AND COALESCE(is_hidden,0)=0
            """,
                (turn.workspace_id,),
            ).fetchall()
        title = next(
            (row["title"] for row in names if row["id"] == turn.session_id), None
        )
        if not title or sum(row["title"] == title for row in names) != 1:
            raise RuntimeError("Source chat title is missing or ambiguous")
        return title

    def retry_cursor(self, session):
        with self._connect() as db:
            return db.execute(
                "SELECT COALESCE(MAX(session_index), -1) FROM session_events WHERE session_id=?",
                (session,),
            ).fetchone()[0]

    def retry_receipt(self, session, source_turn, cursor):
        return self.retry_event(session, source_turn, cursor) is not None

    def retry_event(self, session, source_turn, cursor):
        submission = self.retry_submission(session, source_turn, cursor)
        return submission[0] if submission else None

    def retry_submission(self, session, source_turn, cursor):
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT session_index,content,event_id FROM session_events
                WHERE session_id=? AND event_type='userMessage' AND reverted_at IS NULL
                ORDER BY session_index
                """,
                (session,),
            ).fetchall()
        events = [
            (index, json.loads(payload), event_id) for index, payload, event_id in rows
        ]
        original = next(
            (
                event.get("message")
                for index, event, _ in reversed(events)
                if index <= cursor
                and event.get("turnId") == source_turn
                and event.get("state") == "sent"
            ),
            None,
        )
        if not isinstance(original, str):
            return None
        return next(
            (
                (event_id, event["turnId"])
                for index, event, event_id in events
                if index > cursor
                and event.get("message") == original
                and isinstance(event.get("turnId"), str)
                and event["turnId"] not in ("", source_turn)
                and event.get("resume") == session
                and event.get("state") == "sent"
            ),
            None,
        )

    def continuation_receipt(self, intent: RecoveryIntent) -> Receipt | None:
        key = intent.key
        model = intent.candidate.model
        destination = intent.destination_session
        if (
            intent.candidate.action != "continue_new_chat"
            or model.provider != "codex"
            or not destination
            or destination == key.session_id
            or not re.fullmatch(r"[a-f0-9]{32}", intent.id)
        ):
            return None
        prompt = continuation_prompt(intent.id)
        with self._connect() as db:
            sent = db.execute(
                """
                SELECT e.event_id, m.content FROM sessions d
                JOIN workspaces w ON w.local_id=d.workspace_id
                JOIN session_messages m ON m.session_id=d.id
                JOIN session_events e ON e.session_id=d.id AND e.event_type='userMessage'
                    AND e.reverted_at IS NULL AND json_valid(e.content)
                    AND json_extract(e.content,'$.state')='sent'
                    AND json_extract(e.content,'$.turnId')=m.turn_id
                    AND json_extract(e.content,'$.message')=m.content
                WHERE d.id=? AND d.workspace_id=? AND w.state='ready'
                    AND d.agent_type='codex' AND d.model=?
                    AND d.codex_thinking_level IS ? AND COALESCE(d.is_hidden,0)=0
                    AND m.role='user' AND m.sent_at IS NOT NULL AND m.cancelled_at IS NULL
                    AND m.model=? AND m.turn_id<>? AND instr(m.content,?)>0
                    AND EXISTS (
                        SELECT 1 FROM sessions s JOIN session_messages original ON original.session_id=s.id
                        WHERE s.id=? AND s.workspace_id=d.workspace_id AND s.agent_type='claude'
                            AND original.role='user' AND original.turn_id=?
                            AND original.sent_at IS NOT NULL AND original.cancelled_at IS NULL
                    )
                LIMIT 2
                """,
                (
                    destination,
                    key.workspace_id,
                    model.model,
                    model.effort,
                    model.model,
                    key.turn_id,
                    prompt,
                    key.session_id,
                    key.turn_id,
                ),
            ).fetchall()
        if len(sent) != 1 or not sent[0]["event_id"]:
            return None
        transcript = f"session-transcript-{key.session_id}.md"
        # Conductor inserts a native attachment mention ahead of the user text.
        # Correlate its exact generated path, not a filename pasted into a prompt.
        mention = r"@⟦[^⟦⟧\r\n]+⟧\(\.context%2Fattachments%2F[A-Za-z0-9_-]+%2F"
        if not re.fullmatch(
            mention + re.escape(transcript) + r"\)[ \r\n]+" + re.escape(prompt),
            sent[0]["content"],
        ):
            return None
        return Receipt(
            intent.id,
            destination,
            key.workspace_id,
            key.turn_id,
            transcript,
            model,
            sent[0]["event_id"],
        )

    def receipt(self, session, marker, source_session):
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT content,full_message FROM session_messages
                WHERE session_id=? AND role='user' AND sent_at IS NOT NULL
            """,
                (session,),
            )
            attachment = f"session-transcript-{source_session}.md"
            return any(
                marker in f"{row[0] or ''} {row[1] or ''}"
                and attachment in f"{row[0] or ''} {row[1] or ''}"
                for row in rows
            )
