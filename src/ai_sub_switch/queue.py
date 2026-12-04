"""Versioned recovery state keyed by host, workspace, session and turn."""

import json
import os
import sqlite3
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from .contracts import Binding, Candidate, Receipt, RecoveryIntent
from .domain import Account, BlockedTurn, ModelChoice, RecoveryKey


def _decode(payload: str) -> BlockedTurn:
    row = json.loads(payload)
    row["source"] = ModelChoice(**row["source"])
    if row.get("origin_key") is not None:
        row["origin_key"] = RecoveryKey(**row["origin_key"])
    for key in ("observed_at", "resets_at"):
        if row[key]:
            row[key] = datetime.fromisoformat(row[key])
    return BlockedTurn(**row)


def recovery_key(turn: BlockedTurn) -> RecoveryKey:
    return RecoveryKey(
        turn.host_instance, turn.workspace_id, turn.session_id, turn.turn_id
    )


def encode_key(key: RecoveryKey) -> str:
    return json.dumps(
        [key.host_instance, key.workspace_id, key.session_id, key.turn_id]
    )


def decode_key(value: str) -> RecoveryKey:
    return RecoveryKey(*json.loads(value))


def encode_turn(turn: BlockedTurn) -> str:
    payload = asdict(turn)
    payload["observed_at"] = turn.observed_at.isoformat()
    payload["resets_at"] = turn.resets_at.isoformat() if turn.resets_at else None
    return json.dumps(payload)


def encode_candidate(candidate: Candidate) -> str:
    payload = asdict(candidate)
    payload["binding"]["executable"] = str(candidate.binding.executable)
    payload["binding"]["verified_at"] = candidate.binding.verified_at.isoformat()
    return json.dumps(payload)


def decode_candidate(payload: str) -> Candidate:
    data = json.loads(payload)
    binding = data["binding"]
    binding["executable"] = Path(binding["executable"])
    binding["verified_at"] = datetime.fromisoformat(binding["verified_at"])
    return Candidate(
        Account(**data["account"]),
        ModelChoice(**data["model"]),
        Binding(**binding),
        data["action"],
    )


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS scoped_recovery (
           recovery_key TEXT PRIMARY KEY, origin_key TEXT NOT NULL,
           payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
           detail TEXT NOT NULL DEFAULT '', intent_id TEXT UNIQUE, candidate TEXT,
           prepared_destination TEXT, submitted_at TEXT
       )""",
    """CREATE INDEX IF NOT EXISTS recovery_origin_submission
       ON scoped_recovery(origin_key, submitted_at)""",
    "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
)


class Queue:
    def __init__(self, path: Path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path, timeout=2)
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if (
                    version == 0
                    and self.db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='recovery'"
                    ).fetchone()
                ):
                    raise ValueError("Recovery state requires migration")
                if version not in (0, 2):
                    raise ValueError("Unsupported recovery state version")
                for statement in SCHEMA:
                    self.db.execute(statement)
                self.db.execute("PRAGMA user_version = 2")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def get(self, name: str) -> str | None:
        row = self.db.execute(
            "SELECT value FROM settings WHERE key=?", (name,)
        ).fetchone()
        return row[0] if row else None

    def set(self, name: str, value: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (name, value)
            )

    def record_active_login(self, account: str, observed_at: datetime) -> None:
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                (("active", account), ("account_since", observed_at.isoformat())),
            )

    def add(self, turn: BlockedTurn) -> bool:
        key = recovery_key(turn)
        with self.db:
            if origin := self.get(f"retry-origin:{encode_key(key)}"):
                turn = replace(turn, origin_key=decode_key(origin))
            return (
                self.db.execute(
                    "INSERT OR IGNORE INTO scoped_recovery(recovery_key,origin_key,payload) VALUES(?,?,?)",
                    (
                        encode_key(key),
                        encode_key(turn.origin_key or key),
                        encode_turn(turn),
                    ),
                ).rowcount
                == 1
            )

    def pending(self) -> list[BlockedTurn]:
        return [
            _decode(row[0])
            for row in self.db.execute(
                "SELECT payload FROM scoped_recovery WHERE state='pending' ORDER BY rowid"
            )
        ]

    def cancel(self, turn: BlockedTurn, reason: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE scoped_recovery SET state='cancelled', detail=? WHERE recovery_key=? AND state='pending'",
                (reason, encode_key(recovery_key(turn))),
            )

    def create_intent(self, turn: BlockedTurn, candidate: Candidate) -> RecoveryIntent:
        key = recovery_key(turn)
        intent = RecoveryIntent(uuid4().hex, key, turn.origin_key or key, candidate)
        with self.db:
            count = self.db.execute(
                """UPDATE scoped_recovery SET state='preparing',intent_id=?,candidate=?
                   WHERE recovery_key=? AND origin_key=? AND state='pending'""",
                (
                    intent.id,
                    encode_candidate(candidate),
                    encode_key(key),
                    encode_key(intent.origin_key),
                ),
            ).rowcount
            if count != 1:
                raise ValueError("Recovery requires a pending turn")
        return intent

    def can_submit(self, origin: RecoveryKey, now: datetime) -> bool:
        cutoff = (now.astimezone(UTC) - timedelta(minutes=5)).isoformat()
        return (
            self.db.execute(
                "SELECT count(*) FROM scoped_recovery WHERE origin_key=? AND submitted_at>?",
                (encode_key(origin), cutoff),
            ).fetchone()[0]
            < 3
        )

    def hold_prepared_retry(self, intent: RecoveryIntent, reason: str) -> None:
        with self.db:
            self.db.execute(
                """UPDATE scoped_recovery SET state='attention', detail=?
                   WHERE recovery_key=? AND intent_id=? AND state='preparing'""",
                (reason, encode_key(intent.key), intent.id),
            )

    def record_submission(
        self,
        intent: RecoveryIntent,
        now: datetime,
        destination: str | None = None,
        evidence: str | None = None,
    ) -> bool:
        if intent.candidate.action == "continue_new_chat" and (
            not destination or destination == intent.key.session_id
        ):
            return False
        # The budget check and state transition are one write transaction.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not self.can_submit(intent.origin_key, now):
                return False
            return (
                self.db.execute(
                    """UPDATE scoped_recovery SET state='submitting',submitted_at=?,prepared_destination=?,detail=?
                   WHERE intent_id=? AND recovery_key=? AND origin_key=? AND state='preparing'""",
                    (
                        now.astimezone(UTC).isoformat(),
                        destination,
                        evidence or "",
                        intent.id,
                        encode_key(intent.key),
                        encode_key(intent.origin_key),
                    ),
                ).rowcount
                == 1
            )

    def unresolved(self) -> list[RecoveryIntent]:
        return [
            RecoveryIntent(
                intent_id,
                decode_key(key),
                decode_key(origin),
                decode_candidate(candidate),
                detail or None,
                destination,
            )
            for key, origin, intent_id, candidate, detail, destination in self.db.execute(
                """SELECT recovery_key,origin_key,intent_id,candidate,detail,prepared_destination FROM scoped_recovery
                   WHERE state IN ('preparing','submitting','retrying') AND intent_id IS NOT NULL
                   ORDER BY rowid"""
            )
        ]

    def hold_unsubmitted_continuation(
        self, intent: RecoveryIntent, phase: str, destination: str | None
    ) -> None:
        if intent.candidate.action != "continue_new_chat":
            return
        descriptions = {
            "unstarted": "The helper did not start creating a continuation",
            "creating": "Inspect Conductor for a draft created during interruption",
            "prepared": "Inspect the prepared Codex draft. The helper did not authorize Send",
        }
        if phase not in descriptions:
            return
        if intent.destination_session and (
            phase != "prepared" or destination != intent.destination_session
        ):
            return
        with self.db:
            self.db.execute(
                """
                UPDATE scoped_recovery SET state='attention',detail=?,
                    prepared_destination=COALESCE(prepared_destination,?)
                WHERE intent_id=? AND recovery_key=? AND candidate=?
                AND ((state='preparing' AND prepared_destination IS NULL)
                  OR (state='submitting' AND ?='prepared' AND prepared_destination=?))
                """,
                (
                    descriptions[phase],
                    destination,
                    intent.id,
                    encode_key(intent.key),
                    encode_candidate(intent.candidate),
                    phase,
                    destination,
                ),
            )

    def held(self) -> list[RecoveryKey]:
        return [
            decode_key(row[0])
            for row in self.db.execute(
                "SELECT recovery_key FROM scoped_recovery WHERE state='attention' ORDER BY rowid"
            )
        ]

    def rows(self) -> list[dict[str, str]]:
        result = []
        for raw, state, detail in self.db.execute(
            "SELECT recovery_key,state,detail FROM scoped_recovery ORDER BY rowid"
        ):
            key = decode_key(raw)
            result.append(
                {
                    "host": key.host_instance,
                    "workspace": key.workspace_id,
                    "session": key.session_id,
                    "turn": key.turn_id,
                    "state": state,
                    "detail": detail,
                }
            )
        return result

    def recheck(self, session_id: str) -> int:
        moved = 0
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            held = self.db.execute(
                "SELECT recovery_key FROM scoped_recovery WHERE state='attention' ORDER BY rowid"
            ).fetchall()
            for (raw,) in held:
                if decode_key(raw).session_id == session_id:
                    moved += self.db.execute(
                        "UPDATE scoped_recovery SET state='pending', detail=? WHERE recovery_key=? AND state='attention'",
                        ("Recheck requested", raw),
                    ).rowcount
        return moved

    def release(self, key: RecoveryKey, reason: str) -> bool:
        with self.db:
            return (
                self.db.execute(
                    "UPDATE scoped_recovery SET state='cancelled', detail=? WHERE recovery_key=? AND state='attention'",
                    (reason, encode_key(key)),
                ).rowcount
                == 1
            )

    def has_uncertain(self) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM scoped_recovery WHERE state IN ('preparing','submitting','retrying') LIMIT 1"
            ).fetchone()
            is not None
        )

    def reconcile_receipt(self, intent: RecoveryIntent, receipt: Receipt) -> bool:
        if (
            receipt.intent_id != intent.id
            or receipt.workspace_id != intent.key.workspace_id
            or receipt.source_turn != intent.key.turn_id
            or receipt.model != intent.candidate.model
            or not receipt.sent_event_id
            or not receipt.destination_session
        ):
            return False
        if intent.candidate.action == "retry":
            if receipt.destination_session != intent.key.session_id:
                return False
        elif (
            receipt.destination_session == intent.key.session_id
            or receipt.destination_session != intent.destination_session
            or not receipt.transcript_ref
        ):
            return False
        with self.db:
            updated = (
                self.db.execute(
                    """UPDATE scoped_recovery SET state='verified', detail=?
                   WHERE recovery_key=? AND intent_id=? AND candidate=? AND state='submitting'
                   AND (prepared_destination IS NULL OR prepared_destination=?)""",
                    (
                        receipt.destination_session,
                        encode_key(intent.key),
                        intent.id,
                        encode_candidate(intent.candidate),
                        receipt.destination_session,
                    ),
                ).rowcount
                == 1
            )
            if (
                updated
                and intent.candidate.action == "retry"
                and receipt.destination_turn
            ):
                destination = replace(intent.key, turn_id=receipt.destination_turn)
                self.db.execute(
                    "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
                    (
                        f"retry-origin:{encode_key(destination)}",
                        encode_key(intent.origin_key),
                    ),
                )
            return updated
