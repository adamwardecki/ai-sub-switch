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
from ..catalog import load_catalog
from ..contracts import (
    Capabilities,
    HostStatus,
    HostWaiting,
    PreparedAction,
    Receipt,
    RecoveryIntent,
    verify_binding,
)
from ..errors import DesktopUnavailable
from ..native_helper import NativeDesktop, NativeHandoff
from ..queue import Queue
from .conductor import Conductor
from .conductor_codex import verify_draft
from .managed import DATA, managed_version, verify_managed

BEGINNING = datetime.min.replace(tzinfo=UTC)
# A blocked chat continues in a new chat of the other provider.
HANDOFF_TARGET = {"claude": "codex", "codex": "claude"}


def verify_default_claude_login(account) -> None:
    executable = verify_managed("claude")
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
        probes,
        codex: BoundCodexBackend | None = None,
    ) -> None:
        self.instance_id = instance_id
        self.observer = Conductor(database)
        self.desktop = desktop
        self.handoff = NativeHandoff(desktop)
        self.backend = backend
        self.queue = queue
        # Mapping of probe name to Probe; the monitor updates it every tick.
        self.probes = probes
        self.codex = codex

    def detect(self) -> HostStatus:
        probe = self.probes["detect"]
        return HostStatus(self.observer.path.is_file(), probe.ok, probe.reason)

    def observe(self, since):
        active = self.backend.active(self.backend.scope)
        previous = self.queue.get("active")
        baseline = self.queue.get("account_since")
        if previous and previous != active:
            changed = datetime.now(UTC)
            self.queue.set("account_since", changed.isoformat())
            baseline = changed.isoformat()
        self.queue.set("active", active or "")
        claude_floor = (
            max(since, datetime.fromisoformat(baseline)) if baseline else since
        )
        accounts = {"claude": active} if active else {}
        if self.codex is not None:
            accounts["codex"] = self.codex.account.id
        turns = []
        for session in self.observer.sessions():
            turn = self.observer.blocked(session, since, accounts)
            if turn is None:
                continue
            if turn.source.provider == "claude" and turn.observed_at < claude_floor:
                continue
            turns.append(replace(turn, host_instance=self.instance_id))
        return tuple(turns)

    def binding(self, account):
        if account.provider == "claude":
            return self.backend.binding(account)
        if self.codex is not None and account == self.codex.account:
            return self.codex.binding()
        return None

    def capabilities(self, turn):
        source = turn.source.provider
        destination = HANDOFF_TARGET.get(source)
        probe = self.probes.get(f"handoff_{destination}") if destination else None
        handoff = (
            probe is not None
            and probe.ok
            and (destination != "codex" or self.codex is not None)
            and self.observer.path == (DATA / "conductor.db").resolve()
            and self.desktop.status().get("continuation_protocol") == 2
        )
        return Capabilities(
            same_chat_retry=source == "claude" and self.probes["retry"].ok,
            transcript_handoff=handoff,
        )

    def _catalog(self, provider):
        if provider == "claude":
            return load_catalog("claude", managed_version("claude"))
        return load_catalog("codex")

    def supports(self, turn, candidate):
        if candidate.action == "retry":
            return candidate.model == turn.source
        provider = candidate.model.provider
        if HANDOFF_TARGET.get(turn.source.provider) != provider:
            return False
        try:
            model = self._catalog(provider).model(candidate.model.model)
        except (OSError, ValueError, RuntimeError):
            # CatalogError is a ValueError. On Python 3.12 a symlink loop at
            # Conductor's bin/claude makes resolve() raise RuntimeError.
            return False
        # The helper cannot change effort in Conductor; it must be the default.
        return candidate.model.effort == model.default_effort

    def default_claude(self, workspace, destination, candidate) -> None:
        """Claude starts on the first Send with the shared login active then,
        so check the draft and that login immediately before Send."""
        account = candidate.account
        if (
            not self.observer.claude_draft(workspace, destination, candidate.model)
            or self.backend.active(self.backend.scope) != account.id
            or not verify_binding(candidate.binding, self.backend.binding(account))
        ):
            raise RuntimeError("Could not verify the destination subscription")
        verify_default_claude_login(account)

    def busy(self, scope_id):
        return self.observer.busy() if scope_id == self.backend.scope else False

    def revalidate(self, turn):
        current = self.observer.blocked(
            turn.session_id, BEGINNING, {turn.source.provider: turn.account_id}
        )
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
        turn = self.observer.blocked(
            key.session_id,
            BEGINNING,
            {"claude": None, "codex": None},
            now=BEGINNING,
        )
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
            provider = intent.candidate.model.provider
            witness = None
            if provider == "codex":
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
                witness = observed.witness()
            elif provider == "claude":
                self.default_claude(
                    intent.key.workspace_id, destination, intent.candidate
                )
            else:
                raise RuntimeError("Unsupported continuation destination")
            if self.queue.get("paused") == "1":
                raise HostWaiting("Recovery paused after preparing the draft")
            self.handoff.submit_continuation(
                self._source(intent), intent, prepared, witness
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
