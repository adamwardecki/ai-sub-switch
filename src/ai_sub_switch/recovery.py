"""Durable recovery queue and compatibility imports for Conductor."""

import json
import os
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from .adapters.conductor import Conductor, quota_failure
from .domain import BlockedTurn, ModelChoice, RecoveryKey

__all__ = ["Conductor", "Queue", "quota_failure"]


def _decode(payload):
    row = json.loads(payload)
    row["source"] = ModelChoice(**row["source"])
    if row.get("origin_key") is not None:
        row["origin_key"] = RecoveryKey(**row["origin_key"])
    for key in ("observed_at", "resets_at"):
        if row[key]:
            row[key] = datetime.fromisoformat(row[key])
    return BlockedTurn(**row)


class Queue:
    def __init__(self, path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path)
        if self.db.execute("PRAGMA user_version").fetchone()[0] != 0:
            self.db.close()
            raise ValueError("Legacy recovery cannot open this state version")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS recovery (
              session TEXT NOT NULL, turn TEXT NOT NULL, payload TEXT NOT NULL,
              state TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
              PRIMARY KEY (session, turn)
            );
            CREATE TABLE IF NOT EXISTS attempts (
              session TEXT NOT NULL, turn TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def get(self, key):
        row = self.db.execute(
            "SELECT value FROM settings WHERE key=?", (key,)
        ).fetchone()
        return row[0] if row else None

    def set(self, key, value):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value)
            )

    def take(self, key):
        with self.db:
            row = self.db.execute(
                "DELETE FROM settings WHERE key=? RETURNING value", (key,)
            ).fetchone()
            return row[0] if row else None

    def add(self, turn):
        payload = asdict(turn)
        for key in ("observed_at", "resets_at"):
            if payload[key]:
                payload[key] = payload[key].isoformat()
        with self.db:
            row = self.db.execute(
                "INSERT OR IGNORE INTO recovery(session,turn,payload,state) VALUES(?,?,?,'pending')",
                (turn.session_id, turn.turn_id, json.dumps(payload)),
            )
            return row.rowcount == 1

    def identify(self, turn, account):
        """Resolve a staged observation after the first successful login read."""
        if turn.account_id is not None:
            return
        with self.db:
            self.db.execute(
                "UPDATE recovery SET payload=json_set(payload,'$.account_id',?) "
                "WHERE session=? AND turn=? AND state='pending' "
                "AND json_extract(payload,'$.account_id') IS NULL",
                (account, turn.session_id, turn.turn_id),
            )

    def pending(self):
        return [
            _decode(row[0])
            for row in self.db.execute(
                "SELECT payload FROM recovery WHERE state='pending' ORDER BY rowid"
            )
        ]

    def status(self):
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT session,turn,state,detail FROM recovery ORDER BY rowid"
            )
        ]

    def can_attempt(self, session):
        since = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        count = self.db.execute(
            "SELECT COUNT(*) FROM attempts WHERE session=? AND created_at>?",
            (session, since),
        ).fetchone()[0]
        return count < 3

    def record_attempt(self, turn):
        with self.db:
            self.db.execute(
                "INSERT INTO attempts VALUES (?,?,?)",
                (turn.session_id, turn.turn_id, datetime.now(UTC).isoformat()),
            )

    def transition(self, turn, old, new, detail=""):
        with self.db:
            row = self.db.execute(
                "UPDATE recovery SET state=?,detail=? WHERE session=? AND turn=? AND state=?",
                (new, detail, turn.session_id, turn.turn_id, old),
            )
            return row.rowcount == 1
