"""Run the scoped host coordinator as an app-owned child."""

import json
import sqlite3
import subprocess
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from time import sleep

from .adapters.conductor import Conductor
from .adapters.conductor_codex import MANAGED_CODEX, verify_managed_executable
from .adapters.conductor_retry import ConductorRetryAdapter
from .app_supervisor import bundled_helper_client
from .backends.claude import Cswap, DefaultClaudeBackend
from .backends.codex import BoundCodexBackend
from .cli import detect_version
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
            MANAGED_CODEX,
            profiles.pop(),
            accounts[0],
            validate_executable=verify_managed_executable,
        )
    except (OSError, ValueError):
        return None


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
    version = detect_version() if desktop else ""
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
            queue.set(
                "monitor",
                json.dumps(
                    {
                        "heartbeat": clock().isoformat(),
                        "live": True,
                        "accessibility_trusted": desktop.trusted() if desktop else None,
                        "reports": reports,
                    }
                ),
            )
            sleep(10 if desktop and not desktop.unlocked() else 30)
