"""Restartable upgrade of legacy configuration and the recovery queue."""

import hashlib
import os
import sqlite3
import tempfile
import tomllib
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import tomlkit

from .config import load_config
from .operations import OperationGate
from .queue import SCHEMA, encode_key, encode_turn, recovery_key
from .recovery import _decode


def _write(path: Path, content: bytes) -> None:
    fd, name = tempfile.mkstemp(prefix=".aisub-migration-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _backup_database(database: sqlite3.Connection, path: Path) -> None:
    fd, name = tempfile.mkstemp(prefix=".aisub-database-", dir=path.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        with closing(sqlite3.connect(temporary)) as target:
            database.backup(target)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _copy_legacy_queue(
    database: sqlite3.Connection, host: str, fingerprint: str
) -> None:
    with database:
        database.execute("BEGIN IMMEDIATE")
        for statement in SCHEMA:
            database.execute(statement)
        tables = {
            row[0]
            for row in database.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if {"recovery", "attempts"} <= tables:
            for payload, state, detail, latest in database.execute(
                """SELECT r.payload,r.state,r.detail,
                          (SELECT max(a.created_at) FROM attempts a WHERE a.session=r.session AND a.turn=r.turn)
                   FROM recovery r ORDER BY r.rowid"""
            ):
                turn = replace(_decode(payload), host_instance=host)
                key = recovery_key(turn)
                submitted_at = (
                    latest if state in ("submitting", "retrying", "verified") else None
                )
                database.execute(
                    """INSERT INTO scoped_recovery(recovery_key,origin_key,payload,state,detail,submitted_at)
                       VALUES(?,?,?,?,?,?)""",
                    (
                        encode_key(key),
                        encode_key(turn.origin_key or key),
                        encode_turn(turn),
                        state,
                        detail,
                        submitted_at,
                    ),
                )
        database.execute(
            "INSERT OR IGNORE INTO settings(key,value) SELECT ?,value FROM settings WHERE key='baseline:all'",
            (f"baseline:{host}",),
        )
        database.executemany(
            "INSERT INTO settings(key,value) VALUES(?,?)",
            [("migration:v1:host", host), ("migration:v1:config", fingerprint)],
        )
        database.execute("PRAGMA user_version = 2")


def migrate_state(config_path: Path, state_path: Path, legacy_host: str) -> None:
    """Upgrade a stopped legacy runner's files, preserving unresolved submissions."""
    if not legacy_host or legacy_host != legacy_host.strip():
        raise ValueError("A single legacy host instance is required")
    with (
        OperationGate(state_path.with_suffix(".lock")).acquire("migration"),
        closing(
            sqlite3.connect(state_path.resolve().as_uri() + "?mode=rw", uri=True)
        ) as database,
    ):
        source = config_path.read_bytes()
        config_version = tomllib.loads(source.decode())["schema_version"]
        config = load_config(config_path)
        version = database.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 2):
            raise ValueError("Unsupported recovery state version")
        if config_version == 2:
            if version != 2:
                raise ValueError(
                    "Configuration and recovery state versions do not match"
                )
            return

        fingerprint = hashlib.sha256(source).hexdigest()
        document = tomlkit.parse(source.decode())
        document["schema_version"] = 2
        document.pop("conductor_db", None)
        document["adapters"] = [
            {
                "id": legacy_host,
                "kind": "conductor",
                "database": str(config.conductor_db),
            }
        ]
        document["handoff_consent"] = []
        if version == 0:
            _write(config_path.with_suffix(config_path.suffix + ".v1.bak"), source)
            _backup_database(
                database, state_path.with_suffix(state_path.suffix + ".v1.bak")
            )
            _copy_legacy_queue(database, legacy_host, fingerprint)
        else:
            journal = dict(
                database.execute(
                    "SELECT key,value FROM settings WHERE key IN ('migration:v1:host','migration:v1:config')"
                )
            )
            if journal != {
                "migration:v1:host": legacy_host,
                "migration:v1:config": fingerprint,
            }:
                raise ValueError(
                    "Legacy host or configuration changed since migration began"
                )
        _write(config_path, tomlkit.dumps(document).encode())
