"""Quota probing for the authenticated Codex subscription."""

import json
import subprocess
from datetime import UTC, datetime

from ..domain import Availability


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
