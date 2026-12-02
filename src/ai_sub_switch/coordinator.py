import sqlite3
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

from .contracts import (
    Binding,
    HostAdapter,
    HostWaiting,
    ProviderBackend,
    verify_binding,
)
from .desktop import DesktopUnavailable
from .domain import Account, Config
from .operations import BusyError, OperationGate
from .queue import Queue, recovery_key
from .rules import eligible_candidates, select_recovery, select_target


class UnlockCycle:
    def __init__(self):
        self.saw_lock = False
        self.complete = False

    def observe(self, state):
        if state == "locked":
            self.saw_lock = True
        elif state == "unlocked" and self.saw_lock:
            self.complete = True
        return self.complete and state == "unlocked"


def tick(
    queue,
    config,
    session,
    since,
    conductor,
    provider,
    desktop,
    handoff,
    live=False,
    codex=None,
    observed=False,
):
    claude = tuple(a for a in config.accounts if a.provider == "claude")
    unlocked = desktop.unlocked()
    if observed:
        active = queue.get("active")
    elif unlocked:
        active = provider.active(claude)
        previous = queue.get("active")
        if active and (previous is None or active == previous):
            if previous is None:
                queue.set("active", active)
            if turn := conductor.blocked(session, since, active):
                queue.add(turn)
        elif active:
            queue.set("active", active)
        else:
            queue.set("active", "")
    elif (active := queue.get("active")) and (
        turn := conductor.blocked(session, since, active)
    ):
        queue.add(turn)
    pending = [turn for turn in queue.pending() if turn.session_id == session]
    if not pending:
        return "No eligible blocked turn"
    if not unlocked:
        return getattr(desktop, "error", None) or "Waiting for unlock"
    for turn in pending:
        latest = conductor.blocked(turn.session_id, since, turn.account_id)
        if not latest or latest.turn_id != turn.turn_id or latest.source != turn.source:
            queue.transition(turn, "pending", "cancelled", "The source turn changed")
            continue
        if not active:
            return "Waiting for an enrolled Claude login"
        if active != turn.account_id and not observed:
            queue.transition(
                turn, "pending", "attention", "Active Claude account changed"
            )
            continue
        availability = provider.usage(claude)
        now = datetime.now(UTC)
        selection_config = config
        if observed and active != turn.account_id:
            current = availability.get(active)
            if current and current.state == "ready":
                # Prefer the managed login without pretending that this other
                # account produced the original failure. Its cached reading can
                # legitimately predate a failure on the source account.
                selection_config = replace(
                    config, order=(active, *(a for a in config.order if a != active))
                )
        selection = select_target(turn, selection_config, availability, now)
        if selection.kind == "wait" and codex:
            for account in config.accounts:
                if account.enabled and account.provider == "codex":
                    availability[account.id] = codex.usage(account)
            selection = select_target(turn, config, availability, datetime.now(UTC))
        if selection.kind in {"wait", "attention"}:
            if selection.kind == "attention" and live:
                queue.transition(turn, "pending", "attention", selection.reason)
            return selection.reason
        same_thread = (
            selection.model == turn.source and turn.source.provider == "claude"
        )
        if not same_thread and not getattr(handoff, "supports_model_change", True):
            return "The native helper supports same-chat Retry only; model/provider handoffs are disabled"
        if not live:
            action = (
                "retry in the same chat" if same_thread else "continue in a new chat"
            )
            return (
                f"Would {action} using {selection.account_id} / {selection.model.model}"
            )
        if queue.get("paused") == "1":
            return "Recovery paused"
        if not queue.can_attempt(session):
            return "Waiting after repeated recovery attempts"
        try:
            desktop.front()
        except DesktopUnavailable as exc:
            return str(exc)
        target = next(a for a in config.accounts if a.id == selection.account_id)
        if target.provider == "claude" and target.id != active and conductor.busy():
            return "Waiting for other Claude work to settle"
        title = None if same_thread else conductor.title(turn)
        marker = uuid4().hex
        if not queue.transition(turn, "pending", "preparing", marker):
            continue
        queue.record_attempt(turn)
        try:
            desktop.require()
            if same_thread:
                handoff.prepare_retry(turn)
                current = conductor.blocked(turn.session_id, since, turn.account_id)
                if (
                    not current
                    or current.turn_id != turn.turn_id
                    or current.source != turn.source
                ):
                    queue.transition(
                        turn, "preparing", "cancelled", "The source turn changed"
                    )
                    continue
            if queue.get("paused") == "1":
                queue.transition(turn, "preparing", "pending", "Recovery paused")
                return "Recovery paused"
            if provider.active(claude) != active:
                queue.transition(turn, "preparing", "attention", "Claude login changed")
                return "Claude login changed during recovery"
            if target.provider == "claude" and target.id != active:
                if conductor.busy():
                    queue.transition(turn, "preparing", "pending", "Claude became busy")
                    return "Waiting for other Claude work to settle"
                provider.activate(target, claude)
                queue.set("active", target.id)
                queue.set("account_since", datetime.now(UTC).isoformat())
            if not same_thread:
                destination = handoff.prepare(turn, selection.model, title, marker)
            latest = conductor.blocked(turn.session_id, since, turn.account_id)
            if (
                not latest
                or latest.turn_id != turn.turn_id
                or latest.source != turn.source
            ):
                queue.transition(
                    turn, "preparing", "cancelled", "The source turn changed"
                )
                continue
            if queue.get("paused") == "1":
                queue.transition(turn, "preparing", "pending", "Recovery paused")
                return "Recovery paused"
            if provider.active(claude) != queue.get("active"):
                queue.transition(turn, "preparing", "attention", "Claude login changed")
                return "Claude login changed before submission"
            if same_thread:
                handoff.restart_retry(turn)
                if queue.get("paused") == "1":
                    queue.transition(turn, "preparing", "pending", "Recovery paused")
                    return "Recovery paused"
                if provider.active(claude) != target.id:
                    raise RuntimeError("Claude login changed during restart")
                cursor = conductor.retry_cursor(turn.session_id)
                current = conductor.blocked(turn.session_id, since, turn.account_id)
                if (
                    not current
                    or current.turn_id != turn.turn_id
                    or current.source != turn.source
                ):
                    queue.transition(
                        turn, "preparing", "cancelled", "The source turn changed"
                    )
                    continue
                if not queue.transition(turn, "preparing", "retrying", str(cursor)):
                    return "Retry intent could not be recorded"
                handoff.submit_retry(turn)
            else:
                if not queue.transition(
                    turn, "preparing", "submitting", f"{destination}:{marker}"
                ):
                    return "Submission intent could not be recorded"
                handoff.submit(turn, destination, marker, title)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            queue.transition(turn, "preparing", "attention", str(exc))
            return f"Recovery needs attention: {exc}"
        return reconcile(queue, conductor, session, wait=True)
    return "No eligible blocked turn"


def reconcile(queue, conductor, session, wait=False):
    for row in queue.status():
        state = row["state"]
        if row["session"] != session or state not in {"submitting", "retrying"}:
            continue
        turn = SimpleNamespace(session_id=session, turn_id=row["turn"])
        until = monotonic() + (6 if wait else 0)
        if state == "retrying":
            destination = session
            cursor = int(row["detail"])
        else:
            destination, marker = row["detail"].split(":", 1)
        while True:
            if state == "retrying":
                confirmed = conductor.retry_receipt(session, row["turn"], cursor)
            else:
                confirmed = conductor.receipt(destination, marker, session)
            if confirmed:
                queue.transition(turn, state, "verified", destination)
                return (
                    "Same-thread Retry recorded by Conductor"
                    if state == "retrying"
                    else "Continuation submitted and recorded by Conductor"
                )
            if monotonic() >= until:
                break
            sleep(0.2)
        return "Submission outcome is unconfirmed; inspect the chat before retrying"
    return None


# Collect the entire batch before changing a shared login. Otherwise a second
# chat's old failure would be attributed to the account selected for the first.
def tick_all(
    queue, config, since, conductor, provider, desktop, handoff, live=False, codex=None
):
    claude = tuple(a for a in config.accounts if a.provider == "claude")
    previous = queue.get("active")
    active = provider.active(claude) if desktop.unlocked() else previous
    changed = bool(previous) and active != previous
    if changed:
        for turn in queue.pending():
            queue.transition(
                turn, "pending", "attention", "Claude login changed outside recovery"
            )
        queue.set("account_since", datetime.now(UTC).isoformat())
    if active:
        queue.set("active", active)
    elif desktop.unlocked():
        queue.set("active", "")
    reports = {}
    sessions = conductor.sessions()
    account_since = queue.get("account_since")
    for session in sessions:
        try:
            if turn := conductor.blocked(session, since, active):
                inserted = queue.add(turn)
                if active and (
                    account_since
                    and turn.observed_at < datetime.fromisoformat(account_since)
                ):
                    # Existing pending records retain their original account and
                    # were already observed before our own switch.
                    existing = next(
                        (
                            t
                            for t in queue.pending()
                            if t.session_id == session and t.turn_id == turn.turn_id
                        ),
                        None,
                    )
                    if existing and (inserted or existing.account_id is None):
                        queue.transition(
                            turn,
                            "pending",
                            "attention",
                            "Failure predates the observed account change",
                        )
                elif active:
                    for pending in queue.pending():
                        if (
                            pending.session_id == session
                            and pending.turn_id == turn.turn_id
                        ):
                            queue.identify(pending, active)
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            reports[session] = f"Observation needs attention: {exc}"
    # Include disappeared sessions to cancel stale work and reconcile receipts.
    queued = list(dict.fromkeys(row["session"] for row in queue.status()))
    for session in queued:
        if session in reports:
            continue
        try:
            receipt = reconcile(queue, conductor, session)
            current = conductor.blocked(session, since, active)
            requested = queue.take(f"recheck:{session}")
            for row in queue.status():
                if row["session"] != session or row["state"] not in {
                    "preparing",
                    "attention",
                }:
                    continue
                recorded = SimpleNamespace(session_id=session, turn_id=row["turn"])
                if current is None or row["turn"] != current.turn_id:
                    queue.transition(
                        recorded,
                        row["state"],
                        "cancelled",
                        "The source turn is no longer blocked",
                    )
                elif (
                    requested == current.turn_id
                    and active
                    and row["state"] == "attention"
                ):
                    queue.transition(
                        recorded, "attention", "pending", "Explicit recheck requested"
                    )
            unresolved = any(
                row["session"] == session
                and row["state"] in {"preparing", "submitting", "retrying", "attention"}
                for row in queue.status()
            )
            if unresolved:
                reports[session] = (
                    receipt or "Recovery needs attention; inspect the chat"
                )
                continue
            reports[session] = tick(
                queue,
                config,
                session,
                since,
                conductor,
                provider,
                desktop,
                handoff,
                live,
                codex,
                observed=True,
            )
        except (
            OSError,
            RuntimeError,
            ValueError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as exc:
            reports[session] = f"Recovery needs attention: {exc}"
    return {"observed_chats": len(sessions), "reports": reports}


def _activate_bound(
    account: Account, binding: Binding, backend: ProviderBackend
) -> None:
    active = backend.active(binding.scope_id)
    if active == account.id:
        return
    if active is None or not backend.can_activate(account):
        raise RuntimeError("Provider login cannot be verified or activated")
    backend.activate(account, binding)
    if backend.active(binding.scope_id) != account.id:
        raise RuntimeError("Provider did not confirm the selected account")


def switch_account(
    account: Account,
    binding: Binding,
    providers: Mapping[str, ProviderBackend],
    gate: OperationGate,
) -> None:
    if not account.enabled or (binding.provider, binding.account_id) != (
        account.provider,
        account.id,
    ):
        raise ValueError("Account is disabled or binding does not match")
    backend = providers.get(account.provider)
    if backend is None:
        raise ValueError("Provider is not available")
    with gate.acquire("account activation"):
        if gate.has_uncertain is not None and gate.has_uncertain():
            raise BusyError("Recovery has an uncertain submission")
        _activate_bound(account, binding, backend)


def tick_hosts(
    hosts: Sequence[HostAdapter],
    providers: Mapping[str, ProviderBackend],
    config: Config,
    queue: Queue,
    gate: OperationGate,
    now: datetime,
    *,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, str]:
    hosts_by_id = {host.instance_id: host for host in hosts}
    reports: dict[str, str] = {}
    failures = (
        RuntimeError,
        OSError,
        ValueError,
        sqlite3.Error,
        subprocess.SubprocessError,
    )
    try:
        with gate.acquire("host recovery"):
            for intent in queue.unresolved():
                host = hosts_by_id.get(intent.key.host_instance)
                if host is None:
                    continue
                try:
                    receipt = host.reconcile(intent)
                    if receipt is not None and queue.reconcile_receipt(intent, receipt):
                        reports[host.instance_id] = (
                            "Claude retry sent in Conductor"
                            if intent.candidate.action == "retry"
                            else "Recovery recorded by host"
                        )
                except failures:
                    reports[host.instance_id] = "Could not verify recovery receipt"
            for host in hosts:
                try:
                    status = host.detect()
                    if not status.installed or not status.compatible:
                        reports[host.instance_id] = status.reason
                        continue
                    baseline = queue.get(f"baseline:{host.instance_id}")
                    since = datetime.fromisoformat(baseline) if baseline else now
                    if baseline is None:
                        queue.set(f"baseline:{host.instance_id}", now.isoformat())
                    for turn in host.observe(since):
                        if turn.host_instance == host.instance_id:
                            queue.add(turn)
                    for key in queue.held():
                        if key.host_instance == host.instance_id and host.settled(key):
                            queue.release(
                                key, "The chat moved on after recovery was held"
                            )
                except failures:
                    reports[host.instance_id] = "Could not read host recovery state"
            if queue.has_uncertain():
                reports["recovery"] = "A previous recovery needs confirmation"
                return reports
            if queue.get("paused") == "1":
                reports["recovery"] = "Recovery paused"
                return reports
            for turn in queue.pending():
                host = hosts_by_id.get(turn.host_instance)
                if host is None or host.instance_id in reports:
                    continue
                if not queue.can_submit(turn.origin_key or recovery_key(turn), now):
                    reports[turn.host_instance] = (
                        "Waiting after repeated recovery attempts"
                    )
                    continue
                try:
                    if not host.revalidate(turn):
                        queue.cancel(turn, "The source turn changed")
                        continue
                    rejected: dict[str, str] = {}
                    candidates = eligible_candidates(
                        turn,
                        config,
                        host,
                        providers,
                        now,
                        rejections=rejected,
                        clock=clock,
                    )
                    candidate = select_recovery(turn, candidates)
                    if candidate is None:
                        reports[host.instance_id] = next(
                            iter(rejected.values()), "No eligible fallback"
                        )
                        continue
                    binding = candidate.binding
                    backend = providers[candidate.account.provider]
                    needs_activation = (
                        backend.active(binding.scope_id) != candidate.account.id
                    )
                    if needs_activation and (
                        not backend.can_activate(candidate.account)
                        or any(
                            other.busy(binding.scope_id) is not False for other in hosts
                        )
                    ):
                        reports[host.instance_id] = (
                            "Waiting for shared login to be idle"
                        )
                        continue
                    if queue.get("paused") == "1" or not host.revalidate(turn):
                        continue
                    intent = queue.create_intent(turn, candidate)
                    prepared = host.prepare(intent)
                    if prepared.intent_id != intent.id or not host.revalidate(turn):
                        reports[host.instance_id] = "Source changed during preparation"
                        return reports
                    if needs_activation:
                        if any(
                            other.busy(binding.scope_id) is not False for other in hosts
                        ):
                            return {
                                **reports,
                                host.instance_id: "Shared login became busy",
                            }
                        _activate_bound(candidate.account, binding, backend)
                        if candidate.account.provider == "claude":
                            queue.record_active_login(
                                candidate.account.id, clock() if clock else now
                            )
                    if candidate.action == "retry":
                        if queue.get("paused") == "1":
                            queue.hold_prepared_retry(
                                intent, "Recovery paused before restarting Claude"
                            )
                            return {**reports, "recovery": "Recovery paused"}
                        try:
                            prepared = host.refresh_retry(intent)
                        except failures:
                            reason = "Claude restart could not be confirmed"
                            queue.hold_prepared_retry(intent, reason)
                            reports[host.instance_id] = reason
                            continue
                    observed = host.binding(candidate.account)
                    if (
                        prepared.intent_id != intent.id
                        or observed is None
                        or not verify_binding(binding, observed)
                        or backend.active(binding.scope_id) != candidate.account.id
                        or queue.get("paused") == "1"
                        or not host.revalidate(turn)
                    ):
                        if candidate.action == "retry":
                            queue.hold_prepared_retry(
                                intent, "Chat or Claude login changed before Retry"
                            )
                        return {
                            **reports,
                            host.instance_id: "Recovery needs confirmation after preparation",
                        }
                    if not queue.record_submission(
                        intent,
                        clock() if clock else now,
                        prepared.destination_session,
                        prepared.evidence,
                    ):
                        return {
                            **reports,
                            host.instance_id: "Recovery could not record submission intent",
                        }
                    intent = replace(
                        intent,
                        evidence=prepared.evidence,
                        destination_session=prepared.destination_session,
                    )
                    host.submit(intent, prepared)
                    receipt = host.reconcile(intent)
                    if receipt is None or not queue.reconcile_receipt(intent, receipt):
                        return {
                            **reports,
                            host.instance_id: "Submission is unconfirmed",
                        }
                    reports[host.instance_id] = (
                        "Claude retry sent in Conductor"
                        if candidate.action == "retry"
                        else "Recovery recorded by host"
                    )
                except HostWaiting as exc:
                    reports[host.instance_id] = str(exc)
                except failures:
                    reports[host.instance_id] = "Recovery could not proceed safely"
                    if queue.has_uncertain():
                        return reports
    except BusyError:
        reports["recovery"] = "Another recovery operation is running"
    return reports
