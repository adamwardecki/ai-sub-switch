"""Conductor operations behind the scoped host contract."""

import json
import os
import pwd
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from ..backends.claude import DefaultClaudeBackend
from ..backends.codex import BoundCodexBackend
from ..contracts import (
    Capabilities,
    HostStatus,
    HostWaiting,
    PreparedAction,
    Receipt,
    RecoveryIntent,
    verify_binding,
)
from ..domain import ModelChoice
from ..errors import DesktopUnavailable
from ..native_helper import NativeDesktop, NativeHandoff
from ..queue import Queue
from .conductor import Conductor
from .conductor_codex import DATA, _verify_signature, verify_draft

BEGINNING = datetime.min.replace(tzinfo=UTC)
CODEX_TARGET = ModelChoice("codex", "gpt-6.2-sol", "high")


def verify_default_claude_login(account) -> None:
    executable = (DATA / "bin/claude").resolve(strict=True)
    if (
        executable.name != "claude"
        or executable.parents[1] != (DATA / "agent-binaries/claude").resolve()
    ):
        raise ValueError("Unsupported managed Claude executable")
    _verify_signature(executable, "com.anthropic.claude-code", "Q6L2SF6YDW")
    home = Path.home()
    user = pwd.getpwuid(os.getuid()).pw_name
    result = subprocess.run(
        [str(executable), "auth", "status", "--json"],
        env={"HOME": str(home), "PATH": os.defpath, "USER": user, "LOGNAME": user},
        capture_output=True,
        check=True,
        timeout=8,
        stdin=subprocess.DEVNULL,
    )
    status = json.loads(result.stdout)
    if (
        not isinstance(status, dict)
        or status.get("loggedIn") is not True
        or status.get("authMethod") != "claude.ai"
        or status.get("apiProvider") != "firstParty"
        or status.get("configDirectory") != str(home / ".claude")
        or status.get("email") != account.backend_ref
        or (
            account.organization_id is not None
            and (status.get("orgId") or "") != account.organization_id
        )
    ):
        raise ValueError("Claude did not confirm the selected default subscription")


class ConductorRetryAdapter:
    def __init__(
        self,
        instance_id: str,
        database: Path,
        desktop: NativeDesktop,
        backend: DefaultClaudeBackend,
        queue: Queue,
        version: str,
        codex: BoundCodexBackend | None = None,
    ) -> None:
        self.instance_id = instance_id
        self.observer = Conductor(database)
        self.desktop = desktop
        self.handoff = NativeHandoff(desktop)
        self.backend = backend
        self.queue = queue
        self.version = version
        self.codex = codex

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
        if account.provider == "claude":
            return self.backend.binding(account)
        if self.codex is not None and account == self.codex.account:
            return self.codex.binding()
        return None

    def capabilities(self, turn):
        claude = turn.source.provider == "claude"
        return Capabilities(
            same_chat_retry=claude,
            transcript_handoff=(
                claude
                and self.version == "0.100.0"
                and self.codex is not None
                and self.observer.path == (DATA / "conductor.db").resolve()
                and self.desktop.status().get("continuation_protocol") == 2
            ),
        )

    def supports(self, turn, candidate):
        if candidate.action == "retry":
            return candidate.model == turn.source
        return candidate.model == CODEX_TARGET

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

    def settled(self, key):
        # Only positive evidence settles a held turn: a newer sent turn, or the
        # chat or workspace going away. A chat still working on the same turn
        # is not settled, because releasing is permanent for that turn.
        current = self.observer.latest_turn(key.session_id)
        return current is None or current != (key.workspace_id, key.turn_id)

    def _source(self, intent):
        key = intent.key
        turn = self.observer.blocked(key.session_id, BEGINNING, None)
        if turn is None or (turn.workspace_id, turn.turn_id) != (
            key.workspace_id,
            key.turn_id,
        ):
            raise ValueError("Source turn changed")
        if intent.candidate.action == "retry" and turn.source != intent.candidate.model:
            raise ValueError("Source turn changed")
        return turn

    def prepare(self, intent: RecoveryIntent) -> PreparedAction:
        turn = self._source(intent)
        if intent.candidate.action == "continue_new_chat":
            if not self.capabilities(turn).transcript_handoff or not self.supports(
                turn, intent.candidate
            ):
                raise RuntimeError("Conductor transcript handoff is unavailable")
            return self.handoff.prepare_continuation(turn, intent)
        self.handoff.prepare_retry(turn)
        cursor = self.observer.retry_cursor(intent.key.session_id)
        return PreparedAction(intent.id, intent.key.session_id, str(cursor))

    def refresh_retry(self, intent: RecoveryIntent) -> PreparedAction:
        turn = self._source(intent)
        if self.observer.path != (DATA / "conductor.db").resolve():
            raise ValueError("This Conductor database cannot be restarted locally")
        self.handoff.restart_retry(turn)
        verify_default_claude_login(intent.candidate.account)
        cursor = self.observer.retry_cursor(turn.session_id)
        return PreparedAction(intent.id, turn.session_id, str(cursor))

    def submit(self, intent, prepared):
        if intent.candidate.action == "continue_new_chat":
            binding = intent.candidate.binding
            destination = prepared.destination_session
            if (
                prepared.intent_id != intent.id
                or not destination
                or destination != intent.destination_session
            ):
                raise RuntimeError("Missing durable continuation destination")
            observed = verify_draft(
                self.observer,
                intent.key.workspace_id,
                destination,
                intent.candidate.account,
                binding.executable,
                Path(binding.profile),
            )
            if observed is None or not verify_binding(binding, observed.binding):
                raise RuntimeError("Could not verify the destination subscription")
            if self.queue.get("paused") == "1":
                raise HostWaiting("Recovery paused after preparing the draft")
            self.handoff.submit_continuation(
                self._source(intent), intent, prepared, observed.witness()
            )
            return
        if (
            not prepared.evidence
            or prepared.destination_session != intent.key.session_id
        ):
            raise ValueError("Missing native retry evidence")
        self.handoff.submit_retry(self._source(intent))

    def reconcile(self, intent):
        if intent.candidate.action == "continue_new_chat":
            receipt = self.observer.continuation_receipt(intent)
            if receipt is None:
                phase, destination = self.handoff.continuation_state(intent)
                self.queue.hold_unsubmitted_continuation(intent, phase, destination)
            return receipt
        if intent.evidence is None:
            return None
        key = intent.key
        submission = self.observer.retry_submission(
            key.session_id, key.turn_id, int(intent.evidence)
        )
        if submission is None:
            return None
        event, destination_turn = submission
        return Receipt(
            intent.id,
            key.session_id,
            key.workspace_id,
            key.turn_id,
            None,
            intent.candidate.model,
            event,
            destination_turn=destination_turn,
        )
