"""Opt-in Claude account rotation without a host recovery action."""

from collections.abc import Callable
from datetime import datetime, timedelta

from .operations import BusyError


def tick_standalone(
    accounts,
    backend,
    gate,
    now: datetime,
    *,
    paused,
    busy,
    clock: Callable[[], datetime] | None = None,
) -> str:
    try:
        with gate.acquire("standalone rotation"):
            if paused():
                return "Recovery paused"
            if gate.has_uncertain is not None and gate.has_uncertain():
                return "Waiting for an unconfirmed operation"
            enabled = [
                account
                for account in accounts
                if account.enabled and account.provider == "claude"
            ]
            if len(enabled) < 2:
                return "Configure two enabled Claude accounts"
            scope = backend.binding(enabled[0]).scope_id
            active = backend.active(scope)
            original = next(
                (account for account in enabled if account.id == active), None
            )
            if original is None:
                return "Waiting for an enrolled Claude login"
            readings = backend.usage_many(tuple(enabled))
            checked_at = clock() if clock is not None else now

            def fresh(account, state) -> bool:
                value = readings.get(account.id)
                return (
                    value is not None
                    and value.account_id == account.id
                    and value.state == state
                    and timedelta(0)
                    <= checked_at - value.observed_at
                    <= backend.fresh_for(account)
                )

            if not fresh(original, "exhausted"):
                return "Waiting for a confirmed quota limit"
            target = next(
                (
                    account
                    for account in enabled
                    if account.id != active and fresh(account, "ready")
                ),
                None,
            )
            if target is None:
                return "Waiting for capacity"
            if busy() is not False or paused() or backend.active(scope) != active:
                return "Waiting for the shared login to be idle"
            backend.activate(target, backend.binding(target))
            if backend.active(scope) != target.id:
                return "Account activation unconfirmed"
            return "Claude account switched"
    except BusyError:
        return "Another recovery operation is running"
