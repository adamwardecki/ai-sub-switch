"""Quota probing for the authenticated Codex subscription."""

import json
import math
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..contracts import Binding, verify_binding
from ..domain import Account, Availability


def _window_percentages(limits):
    """Map Codex's primary/secondary windows to 5-hour and 7-day percentages."""
    result = {}
    for position, key in enumerate(("primary", "secondary")):
        window = limits.get(key)
        if not isinstance(window, dict):
            continue
        minutes = window.get("windowDurationMins")
        if type(minutes) in (int, float):
            name = "five_hour" if minutes <= 360 else "seven_day"
        else:
            name = ("five_hour", "seven_day")[position]
        result.setdefault(name, float(window["usedPercent"]))
    return result.get("five_hour"), result.get("seven_day")


class Codex:
    def __init__(
        self, executable, *, environment=None, cwd=None, validate_executable=None
    ):
        self.executable = executable
        self.environment = environment
        self.cwd = cwd
        self.validate_executable = validate_executable

    def usage(self, account):
        return self._probe(account)[1]

    def _probe(self, account, *, read_limits=True):
        import selectors
        from time import monotonic

        state, reset, email = "unknown", None, None
        five_hour = seven_day = None
        if self.validate_executable is not None:
            self.validate_executable(Path(self.executable))
        with (
            subprocess.Popen(
                [self.executable, "app-server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                env=self.environment,
                cwd=self.cwd,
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
                    if identity.get("type") == "chatgpt" and isinstance(
                        identity.get("email"), str
                    ):
                        email = identity["email"].strip().casefold() or None
                    if read_limits and identity.get("type") == "chatgpt":
                        reply = request("account/rateLimits/read", 3)
                        limits = reply.get("rateLimits") or {}
                        windows = [
                            limits[key]
                            for key in ("primary", "secondary")
                            if limits.get(key)
                        ]
                        if windows and all(
                            isinstance(w, dict)
                            and type(w.get("usedPercent")) in (int, float)
                            and math.isfinite(w["usedPercent"])
                            and 0 <= w["usedPercent"] <= 100
                            for w in windows
                        ):
                            full = [w for w in windows if w["usedPercent"] >= 100]
                            allowed = reply.get("ordinaryUsageAllowed")
                            state = "exhausted" if full or allowed is False else "ready"
                            five_hour, seven_day = _window_percentages(limits)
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
        return email, Availability(
            account.id, state, reset, datetime.now(UTC), "", five_hour, seven_day
        )


class BoundCodexBackend:
    """Quota-only access to an explicitly configured subscription and profile."""

    def __init__(
        self,
        executable: Path,
        profile: Path,
        account: Account,
        *,
        workspace_directory: Path | None = None,
        validate_executable=None,
    ) -> None:
        if (
            not executable.is_absolute()
            or not profile.is_absolute()
            or account.provider != "codex"
        ):
            raise ValueError(
                "Codex requires an explicit absolute executable, profile and account"
            )
        self.executable = executable.resolve(strict=True)
        self.profile = profile.resolve(strict=True)
        if not self.executable.is_file() or not self.profile.is_dir():
            raise ValueError("Codex executable or profile is unavailable")
        self.account = account
        environment = {
            "CODEX_HOME": str(self.profile),
            "HOME": str(Path.home()),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LC_ALL": "en_US.UTF-8",
        }
        if workspace_directory is not None:
            environment["CODEX_WORKING_DIR"] = str(workspace_directory)
        self.runtime = Codex(
            str(self.executable),
            environment=environment,
            cwd="/" if workspace_directory is not None else None,
            validate_executable=validate_executable,
        )

    def binding(self) -> Binding:
        return Binding(
            "codex",
            self.account.id,
            f"codex:{self.profile}",
            self.executable,
            str(self.profile),
            datetime.now(UTC),
        )

    def active(self, scope_id: str) -> str | None:
        if scope_id != self.binding().scope_id:
            return None
        email, _ = self.runtime._probe(self.account, read_limits=False)
        return (
            self.account.id
            if email and email == self.account.backend_ref.casefold()
            else None
        )

    def enrolled(self) -> tuple[Account, ...]:
        return (self.account,) if self.active(self.binding().scope_id) else ()

    def fresh_for(self, account: Account) -> timedelta:
        return timedelta(seconds=60)

    def can_activate(self, account: Account) -> bool:
        return False

    def activate(self, account: Account, binding: Binding) -> None:
        raise ValueError("Codex account activation is not supported")

    def usage(self, account: Account, binding: Binding) -> Availability:
        if account == self.account and verify_binding(self.binding(), binding):
            email, availability = self.runtime._probe(account)
            if email and email == self.account.backend_ref.casefold():
                return availability
        return Availability(
            account.id, "unknown", None, datetime.now(UTC), "Unverified Codex login"
        )
