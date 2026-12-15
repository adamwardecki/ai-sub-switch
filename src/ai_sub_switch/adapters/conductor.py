"""Read-only observation and recovery receipts for local Conductor chats."""

import json
import plistlib
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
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


RESET = re.compile(
    r"(?i)try again at (?:([A-Z][a-z]{2}) (\d{1,2})(?:st|nd|rd|th), (\d{4}) )?"
    r"(\d{1,2}):(\d{2}) (AM|PM)"
)
MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def codex_reset(message, zone=None, failed_at=None) -> datetime | None:
    """The reset time Codex prints, in the Mac's local time unless `zone` is given.

    Without a zone the naive time is interpreted by the system, which applies
    the right DST offset for that date (a fixed offset would not). A reset that
    prints only a time is on the local date of `failed_at` (the failure event),
    or the next day when that time is more than 12 hours before the failure.
    """
    match = RESET.search(message) if isinstance(message, str) else None
    if match is None:
        return None
    hour = int(match[4]) % 12 + (12 if match[6].upper() == "PM" else 0)
    try:
        if match[1] is not None:
            month = match[1].capitalize()
            if month not in MONTHS:
                return None
            naive = datetime(
                int(match[3]),
                MONTHS.index(month) + 1,
                int(match[2]),
                hour,
                int(match[5]),
            )
        else:
            if failed_at is None:
                return None
            failed = failed_at.astimezone(zone) if zone else failed_at.astimezone()
            wall = failed.replace(tzinfo=None)
            naive = wall.replace(
                hour=hour, minute=int(match[5]), second=0, microsecond=0
            )
            if wall - naive > timedelta(hours=12):
                naive += timedelta(days=1)
    except ValueError:
        return None
    return naive.replace(tzinfo=zone) if zone is not None else naive.astimezone()


def _codex_failure(event) -> dict | None:
    inner = event.get("event")
    if not isinstance(inner, dict) or inner.get("type") != "turn.failed":
        return None
    error = inner.get("error")
    if isinstance(error, dict) and error.get("codexErrorInfo") == "usageLimitExceeded":
        return error
    return None


TURN_BOUNDARIES = {"turn.started", "turn.completed", "turn.failed"}


def _codex_block(selected):
    """The latest usage-limit failure as (row, error), unless the turn went on.

    Conductor can reuse the failed turnId when the chat resumes, so any turn
    start, completion or failure after it ends the block. Other events (such
    as codex.subAgentStatus) arrive after real failures and do not.
    """
    for position in range(len(selected) - 1, -1, -1):
        item, value = selected[position]
        error = _codex_failure(value)
        if error is None:
            continue
        for _, later in selected[position + 1 :]:
            inner = later.get("event")
            if isinstance(inner, dict) and inner.get("type") in TURN_BOUNDARIES:
                return None
        return item, error
    return None


def codex_limit(events) -> bool:
    return any(_codex_failure(event) is not None for event in events)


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


EFFORT_COLUMN = {"claude": "claude_effort_level", "codex": "codex_thinking_level"}


def _latest_user_turn(db, session_id, *, sent_only):
    """Turn id of the newest user message (or newest sent one), read from
    session_events since Conductor 0.103.0. An unreadable row fails closed."""
    rows = db.execute(
        """
        SELECT CASE WHEN json_valid(content)
                    THEN json_extract(content,'$.turnId') END turn_id,
               CASE WHEN json_valid(content)
                    THEN json_extract(content,'$.state') END state
        FROM session_events WHERE session_id=? AND event_type='userMessage'
        AND reverted_at IS NULL
        ORDER BY session_index DESC
        """,
        (session_id,),
    )
    for row in rows:
        if row["state"] == "sent":
            turn = row["turn_id"]
            return turn if isinstance(turn, str) and turn else None
        if row["state"] is None:
            if sent_only:
                continue
            return None
        if not sent_only:
            return None
    return None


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
                    AND NOT EXISTS (SELECT 1 FROM session_events e
                                    WHERE e.session_id=s.id AND e.event_type='userMessage')
                """,
                (session, workspace),
            ).fetchone()
        if row is None or not row[0] or not Path(row[0]).is_absolute():
            return None
        return Path(row[0]).resolve(strict=True)

    def claude_draft(self, workspace: str, session: str, model: ModelChoice) -> bool:
        """An empty, local Claude draft on the mapped model and effort. No
        claude process runs for it yet; Claude starts on the first Send."""
        if model.provider != "claude":
            return False
        with self._connect() as db:
            row = db.execute(
                """
                SELECT 1 FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id
                WHERE s.id=? AND s.workspace_id=? AND s.agent_type='claude'
                    AND s.model=? AND s.claude_effort_level IS ?
                    AND s.status='idle' AND COALESCE(s.is_hidden,0)=0 AND s.closed_at IS NULL
                    AND w.state='ready' AND COALESCE(w.hosting_server_url,'') IN ('','/')
                    AND NOT EXISTS (SELECT 1 FROM session_events e
                                    WHERE e.session_id=s.id AND e.event_type='userMessage')
                """,
                (session, workspace, model.model, model.effort),
            ).fetchone()
        return row is not None

    def busy(self):
        with self._connect() as db:
            return bool(
                db.execute("""
                SELECT 1 FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id
                WHERE s.agent_type='claude' AND w.state='ready' AND
                COALESCE(s.is_hidden,0)=0 AND s.status IN ('working','waiting') LIMIT 1
            """).fetchone()
            )

    def blocked(self, session_id, since, accounts, *, now=None):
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
                or row["agent_type"] not in accounts
                or row["status"] not in {"idle", "error"}
                or row["workspace_state"] != "ready"
                or row["is_hidden"]
            ):
                return None
            turn_id = _latest_user_turn(db, session_id, sent_only=False)
            if turn_id is None:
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
            try:
                body = json.loads(item["content"])
            except (TypeError, ValueError):
                continue  # An unreadable row is no evidence of a block.
            if not isinstance(body, dict):
                continue
            if body.get("turnId") == turn_id and isinstance(
                body.get("rawPayload"), dict
            ):
                selected.append((item, body["rawPayload"]))
        payloads = [value for _, value in selected]
        if row["agent_type"] == "codex":
            found = _codex_block(selected)
            if found is None:
                return None
            item, error = found
            failed_at = datetime.fromisoformat(item["received_at"])
            if failed_at.tzinfo is None:
                failed_at = failed_at.replace(tzinfo=UTC)
            reset = codex_reset(error.get("message"), failed_at=failed_at)
            if reset is not None and reset <= (now or datetime.now(UTC)):
                return None  # Codex has capacity again; the user retries in place.
            effort = row["codex_thinking_level"]
        else:
            reset = quota_failure(payloads)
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
            effort = row["claude_effort_level"]
        observed = datetime.fromisoformat(item["received_at"])
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=UTC)
        if observed < since:
            return None
        return BlockedTurn(
            row["workspace_id"],
            session_id,
            turn_id,
            item["event_id"],
            accounts[row["agent_type"]],
            ModelChoice(row["agent_type"], row["model"], effort),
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
            return row["workspace_id"], _latest_user_turn(
                db, session_id, sent_only=True
            )

    def sessions(self):
        with self._connect() as db:
            return [
                row[0]
                for row in db.execute("""
                SELECT s.id FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id
                WHERE w.state='ready' AND s.agent_type IN ('claude','codex') AND COALESCE(s.is_hidden,0)=0
                AND s.status IN ('idle','error')
            """)
            ]

    def retry_cursor(self, session):
        with self._connect() as db:
            return db.execute(
                "SELECT COALESCE(MAX(session_index), -1) FROM session_events WHERE session_id=?",
                (session,),
            ).fetchone()[0]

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
            or model.provider not in EFFORT_COLUMN
            or not destination
            or destination == key.session_id
            or not re.fullmatch(r"[a-f0-9]{32}", intent.id)
        ):
            return None
        prompt = continuation_prompt(intent.id)
        effort = EFFORT_COLUMN[model.provider]
        with self._connect() as db:
            sent = db.execute(
                f"""
                -- MATERIALIZED with CASE guards: SQLite may evaluate json_extract
                -- before json_valid and raise "malformed JSON".
                WITH sent AS MATERIALIZED (
                    SELECT event_id, session_id,
                           CASE WHEN json_valid(content)
                                THEN json_extract(content,'$.turnId') END turn,
                           CASE WHEN json_valid(content)
                                THEN json_extract(content,'$.state') END state,
                           CASE WHEN json_valid(content)
                                THEN json_extract(content,'$.message') END message
                    FROM session_events
                    WHERE event_type='userMessage' AND reverted_at IS NULL
                        AND session_id IN (?, ?)
                )
                SELECT e.event_id, e.message, e.turn
                FROM sessions d JOIN workspaces w ON w.local_id=d.workspace_id
                JOIN sent e ON e.session_id=d.id
                WHERE d.id=? AND d.workspace_id=? AND w.state='ready'
                    AND d.agent_type=? AND d.model=? AND d.{effort} IS ?
                    AND COALESCE(d.is_hidden,0)=0
                    AND e.state='sent' AND e.turn<>?
                    AND instr(e.message,?)>0
                    AND EXISTS (
                        SELECT 1 FROM sessions s JOIN sent o ON o.session_id=s.id
                        WHERE s.id=? AND s.workspace_id=d.workspace_id
                            AND s.agent_type<>d.agent_type
                            AND o.turn=? AND o.state='sent'
                    )
                LIMIT 2
                """,
                (
                    destination,
                    key.session_id,
                    destination,
                    key.workspace_id,
                    model.provider,
                    model.model,
                    model.effort,
                    key.turn_id,
                    prompt,
                    key.session_id,
                    key.turn_id,
                ),
            ).fetchall()
        if len(sent) != 1 or not sent[0]["event_id"] or not sent[0]["turn"]:
            return None
        transcript = f"session-transcript-{key.session_id}.md"
        # Conductor inserts a native attachment mention ahead of the user text.
        # Correlate its exact generated path, not a filename pasted into a prompt.
        mention = r"@⟦[^⟦⟧\r\n]+⟧\(\.context%2Fattachments%2F[A-Za-z0-9_-]+%2F"
        if not re.fullmatch(
            mention + re.escape(transcript) + r"\)[ \r\n]+" + re.escape(prompt),
            sent[0]["message"] or "",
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
            destination_turn=sent[0]["turn"],
        )
