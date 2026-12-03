"""Status and recovery controls for the native menu."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .config import load_config


def menu_status(config_path: Path, state_path: Path) -> dict:
    config = load_config(config_path) if config_path.exists() else None
    active = None
    accessibility = None
    pending = attention = 0
    retry_message = None
    recovery = "stopped" if config else "unconfigured"
    has_state = state_path.exists()
    if has_state:
        with closing(
            sqlite3.connect(
                state_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2
            )
        ) as database:
            database.execute("BEGIN")
            version = database.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 2):
                raise ValueError("Unsupported recovery state version")
            table = "scoped_recovery" if version == 2 else "recovery"
            settings = dict(
                database.execute(
                    "SELECT key, value FROM settings WHERE key IN ('active', 'paused', 'monitor')"
                )
            )
            counts = dict(
                database.execute(f"SELECT state, COUNT(*) FROM {table} GROUP BY state")
            )
        active = settings.get("active")
        pending = counts.get("pending", 0)
        attention = sum(
            counts.get(state, 0)
            for state in (
                "attention",
                "preparing",
                "retrying",
                "submitting",
            )
        )
        monitor = json.loads(settings.get("monitor") or "null") or {}
        heartbeat = monitor.get("heartbeat")
        if isinstance(heartbeat, str):
            age = (
                datetime.now(UTC) - datetime.fromisoformat(heartbeat)
            ).total_seconds()
            if 0 <= age < 120:
                if (
                    monitor.get("live") is True
                    and monitor.get("helper_available") is False
                ):
                    recovery = "helper_stopped"
                elif monitor.get("live") is True:
                    recovery = "running"
                    trusted = monitor.get("accessibility_trusted")
                    accessibility = trusted if isinstance(trusted, bool) else None
                    reports = monitor.get("reports")
                    if isinstance(reports, dict):
                        for message in (
                            "Claude restart could not be confirmed",
                            "Claude retry sent in Conductor",
                        ):
                            if message in reports.values():
                                retry_message = message
                                break
                else:
                    recovery = "observe_only"
            else:
                recovery = "stale"
        if settings.get("paused") == "1":
            recovery = "paused"

    return {
        "version": 1,
        "can_control": has_state and bool(config and config.accounts),
        "accounts": [
            {
                "id": account.id,
                "label": account.label[:100],
                "provider": account.provider,
                "active": account.id == active,
                "enabled": account.enabled,
            }
            for account in config.accounts[:100]
        ]
        if config
        else [],
        "recovery": recovery,
        "pending": pending,
        "attention": attention,
        "accessibility": accessibility,
        **({"retry_message": retry_message} if retry_message else {}),
    }


def set_menu_pause(state_path: Path, paused: bool) -> None:
    """Set the same pause flag as the CLI without initializing or rewriting the queue."""
    with (
        closing(
            sqlite3.connect(
                state_path.resolve().as_uri() + "?mode=rw", uri=True, timeout=2
            )
        ) as database,
        database,
    ):
        database.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('paused', ?)",
            ("1" if paused else "0",),
        )
