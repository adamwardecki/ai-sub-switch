"""Contracts for provider identity and host recovery."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol

from .domain import Account, Availability, BlockedTurn, ModelChoice, RecoveryKey


@dataclass(frozen=True)
class Binding:
    provider: str
    account_id: str
    scope_id: str
    executable: Path
    profile: str
    verified_at: datetime


@dataclass(frozen=True)
class Receipt:
    intent_id: str
    destination_session: str
    workspace_id: str
    source_turn: str
    transcript_ref: str | None
    model: ModelChoice
    sent_event_id: str
    destination_turn: str | None = None


@dataclass(frozen=True)
class Capabilities:
    same_chat_retry: bool = False
    transcript_handoff: bool = False


@dataclass(frozen=True)
class Candidate:
    account: Account
    model: ModelChoice
    binding: Binding
    action: Literal["retry", "continue_new_chat"]


@dataclass(frozen=True)
class HostStatus:
    installed: bool
    compatible: bool
    reason: str


@dataclass(frozen=True)
class PreparedAction:
    intent_id: str
    destination_session: str | None
    evidence: str | None = None


@dataclass(frozen=True)
class RecoveryIntent:
    id: str
    key: RecoveryKey
    origin_key: RecoveryKey
    candidate: Candidate
    evidence: str | None = None
    destination_session: str | None = None


class HostWaiting(RuntimeError):
    pass


class ProviderBackend(Protocol):
    def enrolled(self) -> tuple[Account, ...]: ...
    def active(self, scope_id: str) -> str | None: ...
    def usage(self, account: Account, binding: Binding) -> Availability: ...
    def fresh_for(self, account: Account) -> timedelta: ...
    def can_activate(self, account: Account) -> bool: ...
    def activate(self, account: Account, binding: Binding) -> None: ...


class HostAdapter(Protocol):
    instance_id: str

    def detect(self) -> HostStatus: ...
    def observe(self, since: datetime) -> tuple[BlockedTurn, ...]: ...
    def binding(self, account: Account) -> Binding | None: ...
    def capabilities(self, turn: BlockedTurn) -> Capabilities: ...
    def supports(self, turn: BlockedTurn, candidate: Candidate) -> bool: ...
    def busy(self, scope_id: str) -> bool | None: ...
    def revalidate(self, turn: BlockedTurn) -> bool: ...
    def settled(self, key: RecoveryKey) -> bool: ...
    def prepare(self, intent: RecoveryIntent) -> PreparedAction: ...
    def refresh_retry(self, intent: RecoveryIntent) -> PreparedAction: ...
    def submit(self, intent: RecoveryIntent, prepared: PreparedAction) -> None: ...
    def reconcile(self, intent: RecoveryIntent) -> Receipt | None: ...


def verify_binding(expected: Binding, observed: Binding) -> bool:
    return (
        expected.provider == observed.provider
        and expected.account_id == observed.account_id
        and expected.scope_id == observed.scope_id
        and expected.profile == observed.profile
        and expected.executable.resolve() == observed.executable.resolve()
    )
