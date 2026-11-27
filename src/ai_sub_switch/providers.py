import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .domain import Account, Availability
from .rules import CLAUDE_FRESHNESS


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


class Cswap:
    def __init__(self, executable):
        self.executable = executable

    def _command(self, *args):
        result = subprocess.run(
            [self.executable, *args, "--json"],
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
        result = subprocess.run([self.executable, "add", "--alias", label], check=False)
        if result.returncode:
            raise RuntimeError(
                "Account enrollment failed; sign in through Claude Code and try again"
            )
        return self.enrolled()

    def active(self, accounts):
        bundled = Path(sys.executable).absolute().with_name("cswap")
        if Path(self.executable).resolve() == bundled.resolve():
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
        This reads no credential store and never migrates or writes metadata.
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
            if status == "relogin_required":
                state = "reauth"
            elif (status == "ok" and windows and valid_age) and all(
                isinstance(window.get("pct"), (int, float)) for window in windows
            ):
                full = [window for window in windows if window["pct"] >= 100]
                state = "exhausted" if full else "ready"
                resets = [_timestamp(window.get("resetsAt")) for window in full]
                reset = max((value for value in resets if value), default=None)
            if row.get("disabled") or row.get("kind") == "api_key":
                state = "unknown"
            result[account.id] = Availability(
                account.id, state, reset, observed_at, status or ""
            )
        return result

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


class Codex:
    def __init__(self, executable):
        self.executable = executable

    def usage(self, account):
        import selectors
        from time import monotonic

        state, reset = "unknown", None
        with (
            subprocess.Popen(
                [self.executable, "app-server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            ) as process,
            selectors.DefaultSelector() as selector,
        ):
            selector.register(process.stdout, selectors.EVENT_READ)
            buffer = b""
            deadline = monotonic() + 12

            def request(method, id_=None, params=None):
                nonlocal buffer
                message = {"method": method}
                if id_ is not None:
                    message["id"] = id_
                if params is not None:
                    message["params"] = params
                process.stdin.write((json.dumps(message) + "\n").encode())
                if id_ is None:
                    return {}
                while monotonic() < deadline:
                    if b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        reply = json.loads(line)
                        if reply.get("id") == id_:
                            return reply.get("result") or {}
                        continue
                    if not selector.select(max(0, deadline - monotonic())):
                        break
                    block = process.stdout.read(65536)
                    if not block or len(buffer) > 1_000_000:
                        break
                    buffer += block
                return {}

            try:
                init = request(
                    "initialize",
                    1,
                    {"clientInfo": {"name": "aisub", "version": "0.1.0"}},
                )
                if init:
                    request("initialized")
                    identity = (
                        request("account/read", 2, {"refreshToken": False}).get(
                            "account"
                        )
                        or {}
                    )
                    if identity.get("type") == "chatgpt":
                        reply = request("account/rateLimits/read", 3)
                        limits = reply.get("rateLimits") or {}
                        windows = [
                            limits[key]
                            for key in ("primary", "secondary")
                            if limits.get(key)
                        ]
                        if windows and all(
                            isinstance(w.get("usedPercent"), (int, float))
                            for w in windows
                        ):
                            full = [w for w in windows if w["usedPercent"] >= 100]
                            allowed = reply.get("ordinaryUsageAllowed")
                            state = "exhausted" if full or allowed is False else "ready"
                            times = [
                                w["resetsAt"]
                                for w in full
                                if type(w.get("resetsAt")) is int
                                and 0 < w["resetsAt"] < 4_102_444_800
                            ]
                            reset = (
                                datetime.fromtimestamp(max(times), UTC)
                                if times
                                else None
                            )
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
        return Availability(account.id, state, reset, datetime.now(UTC), "")
