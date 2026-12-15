"""Runtime checks that turn off only the action they cannot support."""

import json
import os
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .adapters.managed import (
    APP,
    DATA,
    managed_version,
    verify_managed,
    verify_signature,
)
from .catalog import CatalogError, load_catalog

COLUMNS = {
    "sessions": {
        "id",
        "workspace_id",
        "agent_type",
        "status",
        "is_hidden",
        "closed_at",
        "model",
        "claude_effort_level",
        "codex_thinking_level",
        "title",
    },
    "workspaces": {"local_id", "state", "workspace_path", "hosting_server_url"},
    "session_events": {
        "session_id",
        "event_id",
        "event_type",
        "content",
        "received_at",
        "reverted_at",
        "session_index",
    },
}
FAILURES = (
    OSError,
    ValueError,
    RuntimeError,
    sqlite3.Error,
    subprocess.SubprocessError,
)


@dataclass(frozen=True)
class Probe:
    ok: bool
    reason: str = ""


HANDOFF_OFF = Probe(False, "Handoff is off")


def probe_detect(database: Path) -> Probe:
    if not database.is_file():
        return Probe(False, "Conductor's chat database was not found")
    try:
        with closing(
            sqlite3.connect(
                database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1
            )
        ) as db:
            for table, needed in COLUMNS.items():
                have = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                missing = sorted(needed - have)
                if missing:
                    names = ", ".join(f"{table}.{name}" for name in missing)
                    return Probe(False, f"Conductor's chat database changed ({names})")
            rows = db.execute(
                "SELECT content FROM session_events WHERE event_type='agent' "
                "AND reverted_at IS NULL ORDER BY rowid DESC LIMIT 50"
            ).fetchall()
            users = db.execute(
                "SELECT content FROM session_events WHERE event_type='userMessage' "
                "AND reverted_at IS NULL ORDER BY rowid DESC LIMIT 50"
            ).fetchall()
    except sqlite3.Error:
        return Probe(False, "Conductor's chat database could not be read")
    for (content,) in rows:
        try:
            body = json.loads(content)
        except (TypeError, ValueError):
            body = None
        if not (
            isinstance(body, dict)
            and isinstance(body.get("turnId"), str)
            and isinstance(body.get("rawPayload"), dict)
        ):
            return Probe(False, "Conductor's chat events changed format")
    for (content,) in users:
        try:
            body = json.loads(content)
        except (TypeError, ValueError):
            body = None
        if not (
            isinstance(body, dict)
            and isinstance(body.get("turnId"), str)
            and isinstance(body.get("state"), str)
            and isinstance(body.get("message"), str)
        ):
            return Probe(False, "Conductor's user messages changed format")
    return Probe(True)


def probe_switch(claude_accounts: tuple, identity: dict) -> Probe:
    if os.environ.get("CLAUDE_CONFIG_DIR") or os.environ.get(
        "CLAUDE_SECURESTORAGE_CONFIG_DIR"
    ):
        return Probe(False, "Switching needs the default Claude profile")
    if not claude_accounts:
        return Probe(False, "Enrol a Claude account to start switching")
    if not identity:
        return Probe(False, "Sign in with an enrolled Claude account")
    return Probe(True)


def verify_retry_binaries() -> None:
    verify_managed("claude")
    verify_signature(APP, "com.conductor.app", "27XN666UJ7")


def probe_retry(
    detect: Probe,
    verify: Callable[[], None] = verify_retry_binaries,
    *,
    helper: tuple[bool | None, bool | None],
) -> Probe:
    """`helper` is (running, Accessibility trusted) from the native helper."""
    if not detect.ok:
        return Probe(False, f"Retry off: {detect.reason}")
    try:
        verify()
    except FAILURES:
        return Probe(
            False,
            "Retry off: Conductor or its Claude binary failed the signature check",
        )
    running, trusted = helper
    if not running:
        return Probe(False, "Retry off: the recovery helper is not running")
    if trusted is not True:
        return Probe(False, "Retry off: allow Accessibility for the recovery helper")
    return Probe(True)


def _stamp(path: Path) -> tuple | None:
    try:
        resolved = path.resolve(strict=True)
        info = resolved.stat()
    except OSError:
        return None
    return str(resolved), info.st_mtime_ns, info.st_size


class ProbeSet:
    """Cache probe results until Conductor or a managed binary changes."""

    def __init__(
        self,
        checks: Callable[[], dict[str, Probe]],
        watched: Callable[[], tuple[Path, ...]],
    ) -> None:
        self.checks = checks
        self.watched = watched
        self.results: dict[str, Probe] = {}
        self._stamp: tuple | None = None

    def refresh(self, *, force: bool = False) -> None:
        stamp = tuple(_stamp(path) for path in self.watched())
        if force or stamp != self._stamp or not self.results:
            self.results = self.checks()
            self._stamp = stamp

    def __getitem__(self, name: str) -> Probe:
        return self.results.get(name, Probe(False, "Not checked yet"))

    def report(self) -> dict[str, dict]:
        return {
            name: {"ok": probe.ok, "reason": probe.reason}
            for name, probe in self.results.items()
        }


DRAFTS = DATA / "local-storage.subsystem.composer-drafts.json"


def probe_handoff_codex(
    retry: Probe,
    target_model: str | None,
    *,
    verify: Callable[[], None] = lambda: verify_managed("codex"),
    drafts: Path = DRAFTS,
    catalog: Path | None = None,
) -> Probe:
    if not retry.ok:
        return Probe(False, "Handoff to Codex needs Retry in Conductor")
    if target_model is None:
        return Probe(False, "Handoff to Codex is not set up")
    try:
        verify()
    except FAILURES:
        return Probe(False, "Conductor's Codex binary failed the signature check")
    try:
        json.loads(drafts.read_text())
    except (OSError, ValueError):
        return Probe(False, "Conductor's composer drafts could not be read")
    try:
        load_catalog("codex", catalog=catalog).model(target_model)
    except CatalogError as exc:
        return Probe(False, str(exc))
    return Probe(True)


def probe_handoff_claude(
    retry: Probe,
    targets: set[str],
    *,
    codex_ready: bool,
    claude_ready: bool,
    version: Callable[[], str] = lambda: managed_version("claude"),
    catalog: Path | None = None,
) -> Probe:
    if not retry.ok:
        return Probe(False, "Handoff to Claude needs Retry in Conductor")
    if not targets:
        return Probe(False, "Handoff to Claude is not set up")
    if not codex_ready:
        return Probe(False, "Handoff to Claude needs a Codex account")
    if not claude_ready:
        return Probe(False, "Handoff to Claude needs a Claude account")
    try:
        models = load_catalog("claude", version(), catalog=catalog)
        for target in sorted(targets):
            models.model(target)
    except (CatalogError, OSError, ValueError, RuntimeError) as exc:
        return Probe(False, str(exc))
    return Probe(True)
