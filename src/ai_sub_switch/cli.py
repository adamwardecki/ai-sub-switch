"""Thin command line over the app's recovery state."""

import argparse
import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from .adapters.conductor import conductor_version
from .adapters.managed import DATA
from .backends.claude import Cswap, DefaultClaudeBackend
from .config import ConfigError, load_config
from .coordinator import switch_and_record
from .operations import BusyError
from .probe import (
    HANDOFF_OFF,
    probe_detect,
    probe_handoff_claude,
    probe_handoff_codex,
    probe_retry,
)
from .queue import Queue
from .runtime import CONFIG_PATH, STATE_PATH, runtime_paths
from .setup import claude_targets, codex_account_ready, codex_target


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="aisub")
    root.add_argument("--config", type=Path, default=CONFIG_PATH)
    root.add_argument("--state", type=Path, default=STATE_PATH)
    actions = root.add_subparsers(dest="command", required=True)
    status = actions.add_parser("status", help="Show monitor health and recoveries")
    status.add_argument("--json", action="store_true")
    actions.add_parser("pause", help="Pause automatic recovery")
    actions.add_parser("resume", help="Resume automatic recovery")
    recheck = actions.add_parser(
        "recheck", help="Return a held chat to the recovery queue"
    )
    recheck.add_argument("--session", type=UUID, required=True)
    actions.add_parser("doctor", help="Report Conductor, configuration and monitor")
    accounts = actions.add_parser("accounts", help="Enrolled Claude subscriptions")
    accounts.add_subparsers(dest="action", required=True).add_parser(
        "list", help="List configured subscriptions"
    )
    switch = actions.add_parser("switch", help="Switch the active Claude subscription")
    switch.add_argument("account", help="Account id or alias (case-insensitive)")
    return root


def status_report(queue: Queue) -> dict:
    monitor = json.loads(queue.get("monitor") or "null")
    report = {
        "paused": queue.get("paused") == "1",
        "recoveries": queue.rows(),
        "monitor": monitor,
    }
    if monitor:
        age = (
            datetime.now(UTC) - datetime.fromisoformat(monitor["heartbeat"])
        ).total_seconds()
        report["heartbeat_fresh"] = 0 <= age < 120
    return report


def print_accessibility(monitor: dict | None) -> None:
    if monitor and monitor.get("helper_available") is False:
        print(
            f"Native helper: stopped (last check: {monitor['heartbeat']}); "
            "the app restarts it automatically"
        )
        return
    trusted = (monitor or {}).get("accessibility_trusted")
    if isinstance(trusted, bool):
        label = "allowed" if trusted else "denied"
        print(f"Native helper Accessibility: {label}")


def print_status(queue: Queue, as_json: bool) -> None:
    report = status_report(queue)
    if as_json:
        print(json.dumps(report, indent=2))
        return
    print("Recovery paused" if report["paused"] else "Recovery enabled")
    monitor = report["monitor"]
    if not monitor:
        print("No monitor heartbeat yet. Start recovery in the app.")
    else:
        print_accessibility(monitor)
        stale = "" if report["heartbeat_fresh"] else " (stale; is the app running?)"
        print(f"Last monitor update: {monitor['heartbeat']}{stale}")
        for name, message in (monitor.get("reports") or {}).items():
            print(f"{name}: {message}")
    for row in report["recoveries"]:
        if row["state"] not in {"verified", "cancelled"}:
            print(f"{row['session']}: {row['state']} {row['detail']}".rstrip())


LABELS = {
    "detect": "Chat detection",
    "retry": "Retry in Conductor",
    "handoff_codex": "Handoff to Codex",
    "handoff_claude": "Handoff to Claude",
}


def doctor_probes(config) -> dict:
    database = config.conductor_db if config else DATA / "conductor.db"
    detect = probe_detect(database)
    # The helper runs inside the app, so doctor checks only what it can see.
    retry = probe_retry(detect, helper=(True, True))
    if config is not None and not config.handoff:
        return {
            "detect": detect,
            "retry": retry,
            "handoff_codex": HANDOFF_OFF,
            "handoff_claude": HANDOFF_OFF,
        }
    return {
        "detect": detect,
        "retry": retry,
        "handoff_codex": probe_handoff_codex(
            retry, codex_target(config) if config else None
        ),
        "handoff_claude": probe_handoff_claude(
            retry,
            claude_targets(config) if config else set(),
            codex_ready=bool(config) and codex_account_ready(config),
            claude_ready=bool(config)
            and any(a.provider == "claude" and a.enabled for a in config.accounts),
        ),
    }


def doctor(config: Path, state: Path) -> None:
    try:
        version = conductor_version()
    except (OSError, KeyError, ValueError):
        version = "not installed"
    print(f"Conductor: {version}")
    loaded = None
    if not config.exists():
        print(f"Configuration: missing ({config})")
    else:
        try:
            loaded = load_config(config)
            print(f"Configuration: valid ({config})")
        except ConfigError as exc:
            print(f"Configuration: invalid ({exc})")
    for name, probe in doctor_probes(loaded).items():
        print(f"{LABELS[name]}: {'on' if probe.ok else f'off ({probe.reason})'}")
    if not state.exists():
        print("Recovery state: none yet")
        return
    with Queue(state) as queue:
        monitor = json.loads(queue.get("monitor") or "null")
        print("Recovery paused" if queue.get("paused") == "1" else "Recovery enabled")
    print_accessibility(monitor)


def claude_backend() -> DefaultClaudeBackend:
    paths = runtime_paths()
    if not paths.claude_argv:
        raise RuntimeError("Account backend is unavailable")
    return DefaultClaudeBackend(
        Cswap(paths.claude_argv, bundled=paths.bundled), Path(paths.claude_argv[0])
    )


def active_account(state: Path) -> str | None:
    if not state.exists():
        return None
    with Queue(state) as queue:
        return queue.get("active")


def list_accounts(config: Path, state: Path) -> None:
    accounts = load_config(config).accounts
    if not accounts:
        print("No subscriptions enrolled. Add one in the app.")
        return
    active = active_account(state)
    for account in accounts:
        enabled = "enabled" if account.enabled else "disabled"
        is_active = account.provider == "claude" and account.id == active
        print(
            f"{'*' if is_active else ' '} {account.id}  {account.label}  "
            f"{account.provider}  {enabled}" + ("  (active)" if is_active else "")
        )


def resolve_account(config: Path, name: str):
    accounts = load_config(config).accounts
    for account in accounts:
        if account.id == name:
            return account
    matches = [a for a in accounts if a.label.casefold() == name.casefold()]
    if not matches:
        raise LookupError(f'No subscription named "{name}". Run aisub accounts list.')
    if len(matches) > 1:
        ids = ", ".join(a.id for a in matches)
        raise LookupError(f'More than one subscription is named "{name}": {ids}.')
    return matches[0]


def switch(config: Path, state: Path, name: str) -> int:
    try:
        account = resolve_account(config, name)
    except LookupError as exc:
        print(exc, file=sys.stderr)
        return 2
    if account.provider != "claude":
        print(
            f"{account.label} is a Codex subscription and can't be switched.",
            file=sys.stderr,
        )
        return 2
    if not account.enabled:
        print(f"{account.label} is disabled and can't be switched.", file=sys.stderr)
        return 2
    try:
        backend = claude_backend()
    except RuntimeError:
        print(
            "Can't switch: the Claude account backend isn't available. "
            "Check that Claude Code is installed, then try again.",
            file=sys.stderr,
        )
        return 3
    try:
        swapped = switch_and_record(account, backend, state)
    except BusyError:
        print(
            "Can't switch now: the recovery monitor or another switch holds the "
            "login, or a recovery submission is uncertain.",
            file=sys.stderr,
        )
        return 3
    except RuntimeError as exc:
        if "confirm" in str(exc):
            print(
                f"Claude didn't confirm the switch to {account.label}. "
                "Check which account is signed in, then try again.",
                file=sys.stderr,
            )
        else:
            print(
                f"Can't switch to {account.label}: sign in to Claude Code with "
                "that account first, or check that its saved login still works.",
                file=sys.stderr,
            )
        return 3
    except ValueError:
        print(
            f"Can't switch to {account.label}: it is disabled or its saved "
            "login belongs to a different account.",
            file=sys.stderr,
        )
        return 3
    print(
        f"Claude login switched to {account.label}."
        if swapped
        else f"{account.label} is already active."
    )
    return 0


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "status":
            if not args.state.exists():
                print("No recovery state yet. Start recovery in the app.")
                return 0
            with Queue(args.state) as queue:
                print_status(queue, args.json)
        elif args.command in {"pause", "resume"}:
            with Queue(args.state) as queue:
                queue.set("paused", "1" if args.command == "pause" else "0")
            print("Recovery paused" if args.command == "pause" else "Recovery enabled")
        elif args.command == "recheck":
            with Queue(args.state) as queue:
                moved = queue.recheck(str(args.session))
            if not moved:
                raise RuntimeError("This chat has no held recovery to recheck")
            print("Recheck queued. The monitor revalidates the chat first.")
        elif args.command == "doctor":
            doctor(args.config, args.state)
        elif args.command == "switch":
            return switch(args.config, args.state, args.account)
        else:
            list_accounts(args.config, args.state)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    except (
        OSError,
        RuntimeError,
        ValueError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        print(exc, file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
