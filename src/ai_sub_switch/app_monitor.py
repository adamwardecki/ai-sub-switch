"""Run the scoped host coordinator as an app-owned child."""

import json
import sqlite3
import subprocess
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from time import monotonic, sleep

from .adapters.conductor import Conductor, conductor_version
from .adapters.conductor_codex import verify_managed_executable
from .adapters.conductor_retry import ConductorRetryAdapter
from .adapters.managed import managed_binary
from .app_supervisor import bundled_helper_client
from .backends.claude import Cswap, DefaultClaudeBackend
from .backends.codex import BoundCodexBackend
from .config import load_config
from .coordinator import tick_hosts
from .native_helper import NativeDesktop
from .operations import OperationGate
from .queue import Queue
from .runtime import runtime_paths
from .standalone import tick_standalone


def conductor_busy(observer: Conductor) -> bool | None:
    if not observer.path.is_file():
        return False
    try:
        return observer.busy()
    except sqlite3.Error:
        return None


def configured_codex(config, version):
    if version != "0.100.0" or "codex" not in config.handoff_consent:
        return None
    accounts = [
        item for item in config.accounts if item.enabled and item.provider == "codex"
    ]
    profiles = {
        adapter.codex_profile
        for adapter in config.adapters
        if adapter.enabled and adapter.codex_profile is not None
    }
    if len(accounts) != 1 or accounts[0].organization_id or len(profiles) != 1:
        return None
    try:
        return BoundCodexBackend(
            managed_binary("codex"),
            profiles.pop(),
            accounts[0],
            validate_executable=verify_managed_executable,
        )
    except (OSError, ValueError):
        return None


def _ready(desktop) -> bool:
    state = desktop.status()
    return (
        state.get("session_state") == "unlocked"
        and state.get("front_conductor") is True
    )


def pause_between_ticks(desktop, queue, *, sleep=sleep, clock=monotonic) -> None:
    """Wait for the next tick, waking early when Conductor gains focus.

    Recovery can only act while Conductor is the focused app. With a turn
    waiting, poll the helper every two seconds so a brief switch to Conductor
    is enough, and tick right away when it becomes ready.
    """
    if desktop is None:
        sleep(30)
        return
    waiting = queue.get("paused") != "1" and bool(queue.pending())
    if not waiting:
        sleep(10 if not desktop.unlocked() else 30)
        return
    # Only a change to ready ends the wait early; staying ready must not turn
    # a turn that cannot be submitted yet into a two-second loop.
    was_ready = _ready(desktop)
    deadline = clock() + 30
    while clock() < deadline:
        sleep(2)
        desktop.status(fresh=True)
        ready = _ready(desktop)
        if ready and not was_ready:
            return
        was_ready = ready


def monitor(config_path: Path, state: Path, *, standalone: bool = False) -> int:
    config = load_config(config_path)
    clock = partial(datetime.now, UTC)
    paths = runtime_paths()
    desktop = None if standalone else NativeDesktop(bundled_helper_client(paths))
    backend = DefaultClaudeBackend(
        Cswap(paths.claude_argv, bundled=True),
        Path(paths.claude_argv[0]),
        tuple(account for account in config.accounts if account.provider == "claude"),
    )
    version = conductor_version() if desktop else ""
    codex = configured_codex(config, version)
    providers = {"claude": backend}
    if codex is not None:
        providers["codex"] = codex
    with (
        OperationGate(state.parent / "live.lock").acquire("app monitor"),
        OperationGate(state.with_suffix(".lock")).acquire("state ownership"),
        Queue(state) as queue,
    ):
        hosts = [
            ConductorRetryAdapter(
                adapter.instance_id,
                adapter.database,
                desktop,
                backend,
                queue,
                version,
                codex=codex if adapter.codex_profile is not None else None,
            )
            for adapter in config.adapters
            if desktop and adapter.enabled and adapter.kind == "conductor"
        ]
        if not hosts and not standalone:
            return 2
        gate = OperationGate(state.parent / "operation.lock", queue.has_uncertain)
        while True:
            now = clock()
            if desktop is None:
                accounts = {account.id: account for account in config.accounts}
                observer = Conductor(config.conductor_db)

                try:
                    report = tick_standalone(
                        tuple(accounts[key] for key in config.order),
                        backend,
                        gate,
                        now,
                        paused=lambda: queue.get("paused") == "1",
                        busy=lambda observer=observer: conductor_busy(observer),
                        clock=clock,
                    )
                    queue.set("active", backend.active(backend.scope) or "")
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    report = "Couldn’t verify Claude capacity or login"
                reports = {"standalone": report}
            else:
                reports = tick_hosts(
                    hosts, providers, config, queue, gate, now, clock=clock
                )
            helper_available = None
            trusted = None
            if desktop:
                desktop.status(fresh=True)
                helper_available = desktop.error is None
                trusted = desktop.trusted() if helper_available else None
            queue.set(
                "monitor",
                json.dumps(
                    {
                        "heartbeat": clock().isoformat(),
                        "live": True,
                        "accessibility_trusted": trusted,
                        "helper_available": helper_available,
                        "reports": reports,
                    }
                ),
            )
            pause_between_ticks(desktop, queue)
