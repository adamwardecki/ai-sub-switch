import hashlib
import json
import os
import shutil
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..contracts import Binding, verify_binding
from ..domain import Account, Availability
from ..rules import CLAUDE_FRESHNESS

# Availability.reason when Claude Code's own login works but cswap's saved
# copy of it is spent. Re-saving the current login (accounts.repair) fixes it.
SAVED_LOGIN_STALE = "saved_login_stale"


def live_login_verdict(email: str, organization: str) -> str:
    """Judge Claude Code's live login for an enrolled (email, organization).

    cswap quarantines a slot after one invalid_grant and binds the strike to
    the refresh-token generation it sent. Claude Code may have rotated past
    that generation since, leaving its own login working while cswap's saved
    copy is spent. Reads the pinned cswap's files and the live credential;
    writes nothing.

    - "outlived": the slot is struck, and Claude Code holds a newer generation.
    - "dead": Claude Code's login has lapsed, or is the struck generation.
    - "healthy": the slot is not struck.
    - "unknown": another login is live, or something could not be read.
    """
    try:
        from claude_swap import oauth
        from claude_swap.switcher import ClaudeAccountSwitcher

        with (
            open(os.devnull, "w", encoding="utf-8") as sink,
            redirect_stdout(sink),
            redirect_stderr(sink),
        ):
            switcher = ClaudeAccountSwitcher(interactive=False)
            identity = switcher._get_current_identity_triple()
            if identity is None or identity[:2] != (email, organization):
                return "unknown"
            live = switcher._read_credentials()
            if not live or not oauth.extract_oauth_data(live):
                return "unknown"
            lapses = oauth.login_expires_at_epoch(live)
            if lapses is not None and lapses <= datetime.now(UTC).timestamp():
                return "dead"
            slot = switcher._find_account_slot(
                switcher._get_sequence_data() or {}, email, organization
            )
            if slot is None:
                return "unknown"
            entry = switcher._usage_store.entries({slot: (email, organization)})[slot]
            if not entry.token_dead():
                return "healthy"
            fingerprint = oauth.credential_fingerprint(live)
            return "dead" if entry.token_dead(stored_fp=fingerprint) else "outlived"
    except Exception:  # noqa: BLE001 - an unreadable store proves nothing
        return "unknown"


def resolve_cswap():
    bundled = Path(sys.executable).absolute().with_name("cswap")
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    return shutil.which("cswap")


def _timestamp(value):
    if isinstance(value, str):
        try:
            result = datetime.fromisoformat(value)
            return result if result.tzinfo else None
        except ValueError:
            return None
    return None


def _usage_percentage(window):
    value = window.get("pct") if isinstance(window, dict) else None
    return value if type(value) in (float, int) and 0 <= value <= 100 else None


class Cswap:
    def __init__(self, executable, *, bundled=False):
        self.argv = (
            tuple(executable) if isinstance(executable, tuple) else (executable,)
        )
        self.bundled = bundled

    def _command(self, *args):
        result = subprocess.run(
            [*self.argv, *args, "--json"],
            capture_output=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        try:
            data = json.loads(result.stdout)
        except ValueError:
            raise RuntimeError("cswap did not return JSON") from None
        if result.returncode or data.get("schemaVersion") != 1 or data.get("error"):
            raise RuntimeError("cswap command failed; check login and Keychain access")
        return data

    @staticmethod
    def matches(row, account):
        if (
            account.organization_id is not None
            and (row.get("organizationUuid") or "") != account.organization_id
        ):
            return False
        return account.backend_ref in (
            row.get("alias"),
            row.get("email"),
            str(row.get("number")),
        )

    def enrolled(self):
        accounts = []
        for row in self._command("list").get("accounts", []):
            email = row.get("email")
            if (
                not isinstance(email, str)
                or not email.strip()
                or row.get("kind") == "api_key"
                or row.get("usageStatus") == "api_key"
            ):
                continue
            organization = row.get("organizationUuid") or ""
            if not isinstance(organization, str):
                raise RuntimeError(  # noqa: TRY004 - invalid external response
                    "Invalid organization identity in enrolled account"
                )
            identity = hashlib.sha256(f"{email}\0{organization}".encode()).hexdigest()[
                :12
            ]
            accounts.append(
                Account(
                    f"claude-{identity}",
                    row.get("alias") or email,
                    "claude",
                    email,
                    not bool(row.get("disabled")),
                    organization,
                )
            )
        if len({a.id for a in accounts}) != len(accounts):
            raise RuntimeError(
                "Duplicate enrolled account identity; inspect aisub accounts list"
            )
        return tuple(accounts)

    def enroll(self, label):
        # add is interactive and does not support --json in cswap 1.2.0.
        result = subprocess.run([*self.argv, "add", "--alias", label], check=False)
        if result.returncode:
            raise RuntimeError(
                "Account enrollment failed; sign in through Claude Code and try again"
            )
        return self.enrolled()

    def active(self, accounts):
        bundled = Path(sys.executable).absolute().with_name("cswap")
        if self.bundled or Path(self.argv[0]).resolve() == bundled.resolve():
            row = self._local_identity()
        else:
            # Explicit external backends retain their own identity contract.
            row = self._command("status").get("active") or {}
        if row.get("managed") is False:
            return None
        matches = [account.id for account in accounts if self.matches(row, account)]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def _local_identity():
        """Read the pinned backend's login metadata without fetching usage.

        cswap 1.2.0 status reads these same files, then fetches quota data.
        Recovery preconditions must not wait on that network request. Keep
        path resolution in the pinned package (including custom profiles).
        This reads no credential store and writes no metadata.
        """
        from claude_swap.paths import get_backup_root, get_global_config_path

        try:
            config = json.loads(get_global_config_path().read_text())
            sequence = json.loads((get_backup_root() / "sequence.json").read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(config, dict) or not isinstance(sequence, dict):
            return {}
        identity = config.get("oauthAccount")
        stored = sequence.get("accounts")
        if not isinstance(identity, dict) or not isinstance(stored, dict):
            return {}
        email = identity.get("emailAddress")
        org = identity.get("organizationUuid") or ""
        if not isinstance(email, str) or not email or not isinstance(org, str):
            return {}
        matches = [
            (number, row)
            for number, row in stored.items()
            if isinstance(row, dict)
            and row.get("email") == email
            and (row.get("organizationUuid") or "") == org
        ]
        if len(matches) != 1:
            return {}
        number, row = matches[0]
        if row.get("kind") == "api_key":
            return {}
        return {
            "email": email,
            "organizationUuid": org,
            "alias": row.get("alias"),
            "number": number,
        }

    def usage(self, accounts):
        rows = self._command("list").get("accounts", [])
        now = datetime.now(UTC)
        result = {}
        for account in accounts:
            matched = [row for row in rows if self.matches(row, account)]
            if len(matched) != 1:
                continue
            row = matched[0]
            status = row.get("usageStatus")
            usage = row.get("usage") or {}
            windows = [
                usage[k]
                for k in ("fiveHour", "sevenDay")
                if isinstance(usage.get(k), dict)
            ]
            age = row.get("usageAgeSeconds")
            state, reset = "unknown", None
            observed_at = now
            valid_age = (
                type(age) in (float, int)
                and 0 <= age <= CLAUDE_FRESHNESS.total_seconds()
            )
            if valid_age:
                observed_at = now - timedelta(seconds=age)
            reason = status or ""
            if status == "relogin_required":
                state = "reauth"
                if self._live_login_current(row):
                    # Claude Code holds a newer login than the one cswap
                    # condemned. Usage is still unreadable until the slot is
                    # re-saved, so this is "unknown", never "ready".
                    state, reason = "unknown", SAVED_LOGIN_STALE
            elif (status == "ok" and windows and valid_age) and all(
                isinstance(window.get("pct"), (int, float)) for window in windows
            ):
                full = [window for window in windows if window["pct"] >= 100]
                state = "exhausted" if full else "ready"
                resets = [_timestamp(window.get("resetsAt")) for window in full]
                reset = max((value for value in resets if value), default=None)
            if row.get("disabled") or row.get("kind") == "api_key":
                state = "unknown"

            known_usage = usage if state in {"ready", "exhausted"} else {}

            result[account.id] = Availability(
                account.id,
                state,
                reset,
                observed_at,
                reason,
                _usage_percentage(known_usage.get("fiveHour")),
                _usage_percentage(known_usage.get("sevenDay")),
            )
        return result

    def _live_login_current(self, row):
        """Whether the active slot's dead-login verdict is only about cswap's copy.

        See :func:`live_login_verdict`. Any doubt answers False, which keeps
        "Sign-in required".
        """
        bundled = Path(sys.executable).absolute().with_name("cswap")
        if not (self.bundled or Path(self.argv[0]).resolve() == bundled.resolve()):
            return False
        email = row.get("email")
        if row.get("active") is not True or not isinstance(email, str):
            return False
        return (
            live_login_verdict(email, row.get("organizationUuid") or "") == "outlived"
        )

    def activate(self, account, accounts):
        reference = account.backend_ref
        if account.organization_id is not None:
            matches = [
                row
                for row in self._command("list").get("accounts", [])
                if self.matches(row, account)
            ]
            if len(matches) != 1 or type(matches[0].get("number")) is not int:
                raise RuntimeError("Claude account identity is missing or ambiguous")
            reference = str(matches[0]["number"])
        self._command("switch", reference)
        if self.active(accounts) != account.id:
            raise RuntimeError("Claude account identity could not be verified")


class DefaultClaudeBackend:
    """Provider contract for the existing, explicitly scoped Claude login."""

    scope = "claude:default"

    def __init__(
        self, switcher: Cswap, executable: Path, accounts: tuple[Account, ...] = ()
    ) -> None:
        self.switcher = switcher
        self.executable = executable.absolute()
        self.accounts = accounts

    @staticmethod
    def _check_profile() -> None:
        if os.environ.get("CLAUDE_CONFIG_DIR") or os.environ.get(
            "CLAUDE_SECURESTORAGE_CONFIG_DIR"
        ):
            raise ValueError("This operation requires the default Claude profile")

    def binding(self, account: Account) -> Binding:
        self._check_profile()
        if account.provider != "claude":
            raise ValueError("Account is not a Claude account")
        return Binding(
            "claude",
            account.id,
            self.scope,
            self.executable,
            "default",
            datetime.now(UTC),
        )

    def enrolled(self) -> tuple[Account, ...]:
        self._check_profile()
        return self.switcher.enrolled()

    def active(self, scope_id: str) -> str | None:
        if scope_id != self.scope:
            return None
        self._check_profile()
        return self.switcher.active(self.accounts or self.enrolled())

    def fresh_for(self, account: Account) -> timedelta:
        return CLAUDE_FRESHNESS

    def can_activate(self, account: Account) -> bool:
        return account.provider == "claude" and account.enabled

    def usage_many(self, accounts: tuple[Account, ...]) -> dict[str, Availability]:
        self._check_profile()
        return self.switcher.usage(accounts)

    def usage(self, account: Account, binding: Binding) -> Availability:
        if not verify_binding(self.binding(account), binding):
            return Availability(
                account.id, "unknown", None, datetime.now(UTC), "Unverified profile"
            )
        return self.usage_many((account,)).get(account.id) or Availability(
            account.id, "unknown", None, datetime.now(UTC), "No quota reading"
        )

    def activate(self, account: Account, binding: Binding) -> None:
        if not self.can_activate(account) or not verify_binding(
            self.binding(account), binding
        ):
            raise ValueError(
                "Cannot activate this account in the default Claude profile"
            )
        accounts = self.enrolled()
        matches = [item for item in accounts if item.id == account.id]
        if len(matches) != 1 or not matches[0].enabled:
            raise ValueError("The enrolled Claude account could not be verified")
        self.switcher.activate(matches[0], accounts)
