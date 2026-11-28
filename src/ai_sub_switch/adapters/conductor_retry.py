"""Conductor's native same-chat action behind the scoped host contract."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from ..backends.claude import DefaultClaudeBackend
from ..contracts import (
    Capabilities,
    HostStatus,
    HostWaiting,
    PreparedAction,
    Receipt,
    RecoveryIntent,
)
from ..errors import DesktopUnavailable
from ..native_helper import NativeDesktop, NativeHandoff
from ..queue import Queue
from .conductor import Conductor

BEGINNING = datetime.min.replace(tzinfo=UTC)


class ConductorRetryAdapter:
    def __init__(
        self,
        instance_id: str,
        database: Path,
        desktop: NativeDesktop,
        backend: DefaultClaudeBackend,
        queue: Queue,
        version: str,
    ) -> None:
        self.instance_id = instance_id
        self.observer = Conductor(database)
        self.desktop = desktop
        self.handoff = NativeHandoff(desktop)
        self.backend = backend
        self.queue = queue
        self.version = version

    def detect(self) -> HostStatus:
        installed = self.observer.path.is_file()
        compatible = installed and self.version in {"0.96.0", "0.100.0"}
        reason = (
            "" if compatible else "Conductor database or supported version unavailable"
        )
        return HostStatus(installed, compatible, reason)

    def observe(self, since):
        active = self.backend.active(self.backend.scope)
        previous = self.queue.get("active")
        baseline = self.queue.get("account_since")
        if previous and previous != active:
            changed = datetime.now(UTC)
            self.queue.set("account_since", changed.isoformat())
            baseline = changed.isoformat()
        self.queue.set("active", active or "")
        if not active:
            return ()
        floor = max(since, datetime.fromisoformat(baseline)) if baseline else since
        return tuple(
            replace(turn, host_instance=self.instance_id)
            for session in self.observer.sessions()
            if (turn := self.observer.blocked(session, floor, active)) is not None
        )

    def binding(self, account):
        return self.backend.binding(account) if account.provider == "claude" else None

    def capabilities(self, turn):
        return Capabilities(same_chat_retry=turn.source.provider == "claude")

    def supports(self, turn, candidate):
        return candidate.action == "retry" and candidate.model == turn.source

    def busy(self, scope_id):
        return self.observer.busy() if scope_id == self.backend.scope else False

    def revalidate(self, turn):
        current = self.observer.blocked(turn.session_id, BEGINNING, turn.account_id)
        if current is None or (
            current.workspace_id,
            current.turn_id,
            current.event_id,
            current.source,
        ) != (turn.workspace_id, turn.turn_id, turn.event_id, turn.source):
            return False
        try:
            self.desktop.front()
        except DesktopUnavailable as exc:
            raise HostWaiting(str(exc)) from None
        return True

    def _source(self, intent):
        key = intent.key
        turn = self.observer.blocked(key.session_id, BEGINNING, None)
        if turn is None or (turn.workspace_id, turn.turn_id, turn.source) != (
            key.workspace_id,
            key.turn_id,
            intent.candidate.model,
        ):
            raise ValueError("Source turn changed")
        return turn

    def prepare(self, intent: RecoveryIntent) -> PreparedAction:
        if intent.candidate.action != "retry":
            raise ValueError("Conductor has no verified transcript handoff")
        self.handoff.prepare_retry(self._source(intent))
        cursor = self.observer.retry_cursor(intent.key.session_id)
        return PreparedAction(intent.id, intent.key.session_id, str(cursor))

    def submit(self, intent, prepared):
        if (
            not prepared.evidence
            or prepared.destination_session != intent.key.session_id
        ):
            raise ValueError("Missing native retry evidence")
        self.handoff.submit_retry(self._source(intent))

    def reconcile(self, intent):
        if intent.candidate.action == "continue_new_chat":
            return self.observer.continuation_receipt(intent)
        if intent.evidence is None:
            return None
        key = intent.key
        event = self.observer.retry_event(
            key.session_id, key.turn_id, int(intent.evidence)
        )
        if event is None:
            return None
        return Receipt(
            intent.id,
            key.session_id,
            key.workspace_id,
            key.turn_id,
            None,
            intent.candidate.model,
            event,
        )
