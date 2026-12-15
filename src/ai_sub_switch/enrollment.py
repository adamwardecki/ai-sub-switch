"""Enroll the current default Claude login after the user reviews its identity."""

import hashlib
import json
import os
import re
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path

from claude_swap.paths import get_default_global_config_path
from claude_swap.switcher import ClaudeAccountSwitcher

from .backends.claude import DefaultClaudeBackend, live_login_verdict
from .domain import Account
from .operations import OperationGate
from .setup import import_accounts


class LoginRequired(RuntimeError):
    pass


class IdentityChanged(RuntimeError):
    pass


class EnrollmentUncertain(RuntimeError):
    pass


class LoginMismatch(RuntimeError):
    """Claude Code is signed in as a different account than the one to repair."""


@dataclass(frozen=True)
class Identity:
    email: str
    organization: str
    account: str

    @property
    def fingerprint(self) -> str:
        identity = json.dumps((self.email, self.organization, self.account))
        return hashlib.sha256(identity.encode()).hexdigest()


def read_default_identity() -> Identity:
    DefaultClaudeBackend._check_profile()
    try:
        data = json.loads(get_default_global_config_path().read_text(encoding="utf-8"))
        identity = data["oauthAccount"]
        values = (
            identity["emailAddress"],
            identity.get("organizationUuid", ""),
            identity.get("accountUuid", ""),
        )
        if not all(isinstance(value, str) for value in values) or not values[0].strip():
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise LoginRequired("Sign in to Claude Code first") from None
    return Identity(*values)


def capture_default_login(identity: Identity, label: str | None) -> None:
    """Save the current login; an enrolled login is refreshed in place.

    A ``None`` label keeps the alias cswap already has for that slot.
    """
    DefaultClaudeBackend._check_profile()
    expected = (identity.email, identity.organization, identity.account)

    class CheckedSwitcher(ClaudeAccountSwitcher):
        def _get_current_identity_triple(self):
            observed = super()._get_current_identity_triple()
            if observed != expected:
                raise IdentityChanged("Claude login changed")
            return observed

    with (
        open(os.devnull, "w", encoding="utf-8") as sink,
        redirect_stdout(sink),
        redirect_stderr(sink),
    ):
        CheckedSwitcher(interactive=False).add_account(
            slot=None, assume_yes=False, alias=label
        )


def confirm_enrollment(
    config: Path,
    gate: OperationGate,
    fingerprint: str,
    label: str,
    acknowledged: bool,
    *,
    enrolled: Callable[[], tuple[Account, ...]],
    read_identity: Callable[[], Identity] = read_default_identity,
    capture: Callable[[Identity, str], None] = capture_default_login,
) -> Account:
    if acknowledged is not True or not label.strip() or len(label) > 80:
        raise ValueError("A label and storage acknowledgment are required")
    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ValueError("Invalid identity fingerprint")
    marker = gate.path.parent / "enrollment.pending"
    with gate.acquire("account enrollment"):
        identity = _begin(gate, marker, fingerprint, read_identity)
        known = enrolled()
        if any(
            item.label.casefold() == label.casefold()
            and (item.backend_ref, item.organization_id or "")
            != (identity.email, identity.organization)
            for item in known
        ):
            raise ValueError("That label belongs to another account")
        return _capture(
            marker,
            identity,
            lambda: capture(identity, label.strip()),
            enrolled,
            lambda matches: import_accounts(config, matches),
        )


def _begin(gate: OperationGate, marker: Path, fingerprint: str, read_identity):
    if gate.has_uncertain is not None and gate.has_uncertain():
        raise EnrollmentUncertain("Inspect uncertain recovery before enrolling")
    if marker.exists():
        raise EnrollmentUncertain("Inspect the prior capture before retrying")
    identity = read_identity()
    if fingerprint != identity.fingerprint:
        raise IdentityChanged("Review the current Claude login again")
    return identity


def _capture(marker, identity, capture, enrolled, finish=None) -> Account:
    fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(identity.fingerprint + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    try:
        capture()
        matches = [
            item
            for item in enrolled()
            if (item.backend_ref, item.organization_id or "")
            == (identity.email, identity.organization)
        ]
        if len(matches) != 1:
            raise RuntimeError("Cannot identify the saved account")
        if finish is not None:
            finish(matches)
    except Exception as exc:
        raise EnrollmentUncertain("Inspect the prior capture before retrying") from exc
    marker.unlink()
    return matches[0]


def repair_enrollment(
    gate: OperationGate,
    account: Account,
    fingerprint: str,
    *,
    enrolled: Callable[[], tuple[Account, ...]],
    read_identity: Callable[[], Identity] = read_default_identity,
    capture: Callable[[Identity, str | None], None] = capture_default_login,
    verdict: Callable[[str, str], str] = live_login_verdict,
) -> Account:
    """Re-save Claude Code's current login over an enrolled account's spent copy.

    Only the account Claude Code is signed in as can be repaired: the login
    the user reviewed must still be current, must be this account, and must
    already be enrolled, and must not be the generation cswap condemned (saving
    that would lift the quarantine on a login that still fails). The storage choice was acknowledged at enrollment,
    and the account's labels are left as they are.
    """
    if account.provider != "claude":
        raise ValueError("Only Claude accounts can be repaired")
    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ValueError("Invalid identity fingerprint")
    marker = gate.path.parent / "enrollment.pending"
    with gate.acquire("account repair"):
        identity = _begin(gate, marker, fingerprint, read_identity)
        if identity.email != account.backend_ref or (
            account.organization_id is not None
            and identity.organization != account.organization_id
        ):
            raise LoginMismatch("Claude Code is signed in as another account")
        if not any(
            (item.backend_ref, item.organization_id or "")
            == (identity.email, identity.organization)
            for item in enrolled()
        ):
            raise ValueError("This login is not enrolled")
        if verdict(identity.email, identity.organization) == "dead":
            raise LoginRequired("Sign in to Claude Code again first")
        return _capture(marker, identity, lambda: capture(identity, None), enrolled)
