"""Run the scoped host coordinator as an app-owned child."""

import json
import sqlite3
import subprocess
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from time import monotonic, sleep

from . import catalog
from .adapters.conductor import Conductor
from .adapters.conductor_codex import verify_managed_executable
from .adapters.conductor_retry import ConductorRetryAdapter
from .adapters.managed import APP, DATA, managed_binary
from .app_supervisor import bundled_helper_client
from .backends.claude import Cswap, DefaultClaudeBackend
from .backends.codex import BoundCodexBackend
from .config import load_config
from .coordinator import tick_hosts
from .native_helper import NativeDesktop
from .operations import OperationGate
from .probe import (
    HANDOFF_OFF,
    Probe,
    ProbeSet,
    probe_detect,
    probe_handoff_claude,
    probe_handoff_codex,
    probe_retry,
    probe_switch,
)
from .queue import Queue
from .runtime import runtime_paths
from .setup import claude_targets, codex_account_ready, codex_target
from .standalone import tick_standalone


def conductor_busy(observer: Conductor) -> bool | None:
    if not observer.path.is_file():
        return False
    try:
        return observer.busy()
    except sqlite3.Error:
        return None


def configured_codex(config):
    """The Codex backend the monitor recovers with; None while handoff is off."""
    return codex_backend(config) if config.handoff else None


def codex_backend(config):
    """The single configured Codex subscription, or None when not set up."""
    if not codex_account_ready(config):
        return None
    accounts = [
        item for item in config.accounts if item.enabled and item.provider == "codex"
    ]
    profiles = {
        adapter.codex_profile
        for adapter in config.adapters
        if adapter.enabled and adapter.codex_profile
    }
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


def watched_files() -> tuple[Path, ...]:
    return (
        APP / "Contents/Info.plist",
        DATA / "bin/claude",
        DATA / "bin/codex",
        catalog.CATALOG,
    )


def static_checks(config, backend) -> dict[str, Probe]:
    """Checks that only change when Conductor or a managed binary changes.

    Retry is evaluated as if the helper were healthy; the monitor applies
    the helper's live state every tick.
    """
    detect = probe_detect(config.conductor_db)
    claude = tuple(a for a in config.accounts if a.provider == "claude" and a.enabled)
    switch = probe_switch(claude, backend.switcher._local_identity())
    retry = probe_retry(detect, helper=(True, True))
    if not config.handoff:
        return {
            "detect": detect,
            "switch": switch,
            "retry": retry,
            "handoff_codex": HANDOFF_OFF,
            "handoff_claude": HANDOFF_OFF,
        }
    return {
        "detect": detect,
        "switch": switch,
        "retry": retry,
        "handoff_codex": probe_handoff_codex(retry, codex_target(config)),
        "handoff_claude": probe_handoff_claude(
            retry,
            claude_targets(config),
            codex_ready=codex_account_ready(config),
            claude_ready=bool(claude),
        ),
    }


def live_checks(
    probes: ProbeSet, desktop
) -> tuple[dict[str, Probe], bool | None, bool | None]:
    """Combine cached probes with the helper's current state."""
    live = dict(probes.results)
    running = trusted = None
    if desktop is not None:
        desktop.status(fresh=True)
        running = desktop.error is None
        trusted = desktop.trusted() if running else None
        if live["retry"].ok:
            live["retry"] = probe_retry(
                live["detect"], lambda: None, helper=(running, trusted)
            )
    for name, side in (("handoff_codex", "Codex"), ("handoff_claude", "Claude")):
        if not live["retry"].ok and live.get(name) != HANDOFF_OFF:
            live[name] = Probe(False, f"Handoff to {side} needs Retry in Conductor")
        live.setdefault(name, Probe(False, f"Handoff to {side} is not set up"))
    return live, running, trusted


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
    codex = configured_codex(config)
    providers = {"claude": backend}
    if codex is not None:
        providers["codex"] = codex
    probes = ProbeSet(lambda: static_checks(config, backend), watched_files)
    current: dict[str, Probe] = {}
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
                current,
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
            probes.refresh()
            live, running, trusted = live_checks(probes, desktop)
            current.clear()
            current.update(live)
            if not live["switch"].ok:
                reports = {"switch": live["switch"].reason}
            elif desktop is None or not live["retry"].ok:
                # Without a working retry, still switch accounts; the user
                # clicks Retry in Conductor.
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
                if desktop is not None:
                    reports["retry"] = live["retry"].reason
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
                        "accessibility_trusted": trusted,
                        "helper_available": running,
                        "reports": reports,
                        "probes": {
                            name: {"ok": probe.ok, "reason": probe.reason}
                            for name, probe in live.items()
                        },
                    }
                ),
            )
            pause_between_ticks(desktop, queue)
