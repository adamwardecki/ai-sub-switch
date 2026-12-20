import sqlite3
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from .app_supervisor import has_uncertain
from .contracts import (
    Binding,
    HostAdapter,
    HostWaiting,
    ProviderBackend,
    verify_binding,
)
from .domain import Account, Config
from .operations import BusyError, OperationGate
from .queue import Queue, recovery_key
from .rules import eligible_candidates, select_recovery


def _activate_bound(
    account: Account, binding: Binding, backend: ProviderBackend
) -> bool:
    """Swap the login; return False when the account was already active."""
    active = backend.active(binding.scope_id)
    if active == account.id:
        return False
    if active is None or not backend.can_activate(account):
        raise RuntimeError("Provider login cannot be verified or activated")
    backend.activate(account, binding)
    if backend.active(binding.scope_id) != account.id:
        raise RuntimeError("Provider did not confirm the selected account")
    return True


def switch_account(
    account: Account,
    binding: Binding,
    providers: Mapping[str, ProviderBackend],
    gate: OperationGate,
) -> bool:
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
        return _activate_bound(account, binding, backend)


def switch_and_record(account: Account, backend, state: Path) -> bool:
    """Switch the Claude login under the shared gate and record it as active.

    Returns False when the account was already the live login. A failed switch
    raises before anything is recorded.
    """
    gate = OperationGate(state.parent / "live.lock", lambda: has_uncertain(state))
    swapped = switch_account(
        account, backend.binding(account), {"claude": backend}, gate
    )
    with Queue(state) as queue:
        queue.record_active_login(account.id, datetime.now(UTC))
    return swapped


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
