import argparse
import json
import logging
import os
import plistlib
import sqlite3
import subprocess
import sys
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import sleep
from uuid import UUID

from .config import ConfigError, init_config, load_config
from .coordinator import UnlockCycle, reconcile, tick, tick_all
from .desktop import Desktop, Handoff
from .operations import BusyError, OperationGate
from .providers import Codex, Cswap, resolve_cswap
from .recovery import Conductor, Queue
from .runtime import runtime_paths

HOME = Path.home()
ROOT = HOME / "Library/Application Support/ai-sub-switch"
DEFAULT_CONFIG = HOME / ".config/ai-sub-switch/config.toml"
APP = Path("/Applications/Conductor.app/Contents/Info.plist")
DEFAULT_CODEX = HOME / "Library/Application Support/com.conductor.app/bin/codex"


def parser():
    root = argparse.ArgumentParser(prog="aisub")
    root.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    root.add_argument("--state", type=Path, default=ROOT / "state.sqlite3")
    backend = (
        runtime_paths().claude_argv
        if getattr(sys, "frozen", False)
        else resolve_cswap()
    )
    root.add_argument("--cswap", default=backend)
    root.add_argument("--codex", default=str(DEFAULT_CODEX))
    root.add_argument("--log-file", type=Path)
    actions = root.add_subparsers(dest="command", required=True)
    actions.add_parser("init", help="Create the example configuration")
    helper = actions.add_parser(
        "helper", help="Install and authorize the signed native UI helper"
    )
    helper_actions = helper.add_subparsers(dest="action", required=True)
    install = helper_actions.add_parser("install")
    install.add_argument("app", type=Path)
    for action in ("start", "stop", "status", "authorize", "uninstall"):
        helper_actions.add_parser(action)
    managed = actions.add_parser("service", help="Manage background recovery at login")
    managed.add_argument(
        "action", choices=("start", "stop", "restart", "status", "uninstall")
    )
    setup = actions.add_parser(
        "setup", help="Import accounts and enable background recovery"
    )
    setup.add_argument(
        "--no-start", action="store_true", help="Only prepare configuration"
    )
    setup.add_argument(
        "--yes", action="store_true", help="Enable automatic recovery without a prompt"
    )
    accounts = actions.add_parser(
        "accounts", help="Manage enrolled Claude subscriptions"
    )
    account_actions = accounts.add_subparsers(dest="action", required=True)
    account_actions.add_parser("list")
    add = account_actions.add_parser(
        "add", help="Save the currently signed-in Claude subscription"
    )
    add.add_argument("--name", required=True)
    status = actions.add_parser(
        "status", help="Show monitoring health and pending recovery"
    )
    status.add_argument("--json", action="store_true")
    recheck = actions.add_parser(
        "recheck",
        help="Recheck a held quota failure without resetting uncertain submissions",
    )
    recheck.add_argument("--session", type=UUID, required=True)
    for command in ("pause", "resume", "doctor", "validate"):
        actions.add_parser(command)
    run = actions.add_parser("run", help="Discover and watch eligible Conductor chats")
    run.add_argument("--session", type=UUID, help="Limit observation to this chat")
    run.add_argument(
        "--cross-provider",
        action="store_true",
        help="Allow configured provider/model handoffs",
    )
    run.add_argument("--live", action="store_true")
    run.add_argument(
        "--include-current",
        action="store_true",
        help="Include last blocked turn when enrolling this session",
    )
    run.add_argument("--once", action="store_true")
    run.add_argument(
        "--unlock-test",
        action="store_true",
        help="Wait for a lock and unlock before retrying one disposable Claude chat",
    )
    service = actions.add_parser(
        "launch-agent", help="Print a per-user LaunchAgent property list"
    )
    service.add_argument("--session", type=UUID, required=True)
    service.add_argument("--live", action="store_true")
    probe = actions.add_parser(
        "test-handoff", help="Run the disposable transcript test"
    )
    probe.add_argument("--session", type=UUID, required=True)
    probe.add_argument(
        "--same-thread",
        action="store_true",
        help="Retry a quota-blocked disposable Claude chat in place",
    )
    verify = actions.add_parser(
        "verify-codex-draft",
        help="Check the configured subscription of an empty Conductor Codex chat",
    )
    verify.add_argument("--workspace", type=UUID, required=True)
    verify.add_argument("--session", type=UUID, required=True)
    verify.add_argument("--account", required=True)
    verify.add_argument("--profile", type=Path, required=True)
    return root


def service_manager(args):
    from .service import ServiceManager

    command = [
        *runtime_paths().engine_argv,
        "--config",
        str(args.config.resolve()),
        "--state",
        str(args.state.resolve()),
        "--codex",
        str(Path(args.codex).absolute()),
        "--log-file",
        str(ROOT / "agent.log"),
    ]
    if isinstance(args.cswap, str) and args.cswap:
        command += ["--cswap", str(Path(args.cswap).absolute())]
    return ServiceManager(command + ["run", "--live"])


def configure_logging(path):
    if path:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        handler = RotatingFileHandler(path, maxBytes=1_048_576, backupCount=3)
        os.chmod(path, 0o600)
        logging.basicConfig(
            level=logging.INFO,
            handlers=[handler],
            format="%(asctime)s %(message)s",
            force=True,
        )


def report_message(args, message, error=False):
    if args.log_file:
        logging.getLogger("ai_sub_switch").log(
            logging.ERROR if error else logging.INFO, message
        )
    else:
        print(message, file=sys.stderr if error else sys.stdout, flush=True)


def launch_agent(args):
    executable = str(Path(sys.argv[0]).absolute())
    command = [
        executable,
        "--config",
        str(args.config.resolve()),
        "--state",
        str(args.state.resolve()),
        "--cswap",
        args.cswap,
        "--codex",
        args.codex,
        "run",
        "--session",
        str(args.session),
    ]
    if args.live:
        command.append("--live")
    print(
        plistlib.dumps(
            {
                "Label": "com.ai-sub-switch.agent",
                "ProgramArguments": command,
                "RunAtLoad": True,
                "KeepAlive": True,
                "ThrottleInterval": 30,
                "LimitLoadToSessionType": "Aqua",
                "ProcessType": "Background",
            }
        ).decode(),
        end="",
    )


def detect_version():
    with APP.open("rb") as stream:
        return plistlib.load(stream)["CFBundleShortVersionString"]


def run(args, config, queue, desktop):
    session = str(args.session) if args.session else None
    if args.live:
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    leases = [args.state.with_suffix(".lock")]
    if args.live:
        leases.insert(0, ROOT / "live.lock")
    with ExitStack() as occupancy:
        try:
            for lease in dict.fromkeys(leases):
                occupancy.enter_context(OperationGate(lease).acquire("recovery runner"))
        except BusyError:
            report_message(args, "Another recovery runner owns this state", error=True)
            return 4
        return watch(args, config, queue, desktop, session)


def watch(args, config, queue, desktop, session):
    version = detect_version()
    if version not in {"0.96.0", "0.100.0"}:
        raise RuntimeError(
            f"Conductor {version} has not been validated for this runner"
        )
    if args.unlock_test and session is None:
        raise RuntimeError("--unlock-test requires --session")
    since = observation_baseline(queue, session, args.include_current)
    if session is None and not args.cross_provider:
        accounts = tuple(a for a in config.accounts if a.provider == "claude")
        config = replace(
            config,
            accounts=accounts,
            order=tuple(a for a in config.order if a in {x.id for x in accounts}),
            mappings=(),
        )
    observer = Conductor(config.conductor_db)
    provider = Cswap(args.cswap, bundled=bool(getattr(sys, "frozen", False)))
    codex = Codex(args.codex)
    handoff = Handoff(desktop)
    if args.unlock_test:
        return watch_unlock_test(
            args, config, queue, desktop, session, since, observer, provider, handoff
        )
    last = None
    while True:
        health = {
            "live": args.live,
            "accessibility_trusted": desktop.trusted(),
            "helper_app": str(
                HOME / "Applications/AI Subscription Switcher Helper.app"
            ),
            "helper_error": getattr(desktop, "error", None),
        }
        try:
            if session is None:
                summary = tick_all(
                    queue,
                    config,
                    since,
                    observer,
                    provider,
                    desktop,
                    handoff,
                    args.live,
                    codex if args.cross_provider else None,
                )
                report = json.dumps(summary, sort_keys=True)
                health["helper_error"] = getattr(desktop, "error", None)
                queue.set(
                    "monitor",
                    json.dumps(
                        {
                            **summary,
                            **health,
                            "heartbeat": datetime.now(UTC).isoformat(),
                            "scope": "all",
                        }
                    ),
                )
            else:
                report = reconcile(queue, observer, session) or tick(
                    queue,
                    config,
                    session,
                    since,
                    observer,
                    provider,
                    desktop,
                    handoff,
                    args.live and queue.get("paused") != "1",
                    codex,
                )
        except (
            OSError,
            RuntimeError,
            ValueError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as exc:
            report = f"Waiting: {exc}"
            queue.set(
                "monitor",
                json.dumps(
                    {
                        "heartbeat": datetime.now(UTC).isoformat(),
                        "error": report,
                        **health,
                    }
                ),
            )
        if report != last or args.once:
            report_message(args, report)
            last = report
        if args.once:
            return 0
        sleep(10 if not desktop.unlocked() else 30)


def observation_baseline(queue, session, include_current):
    key = f"baseline:{session}" if session else "baseline:all"
    baseline = queue.get(key)
    if baseline is None:
        from datetime import timedelta

        since = datetime.now(UTC)
        if include_current:
            since -= timedelta(hours=8)
        queue.set(key, since.isoformat())
        return since
    return datetime.fromisoformat(baseline)


def watch_unlock_test(
    args, config, queue, desktop, session, since, observer, provider, handoff
):
    from time import monotonic

    if not args.live or not args.include_current or args.once:
        raise RuntimeError("--unlock-test requires --live and --include-current")
    observer.disposable_workspace(session)
    desktop.require()
    claude = tuple(a for a in config.accounts if a.provider == "claude")
    scoped = replace(
        config,
        accounts=claude,
        order=tuple(key for key in config.order if key in {a.id for a in claude}),
        mappings=(),
    )
    active = provider.active(claude)
    turn = observer.blocked(session, since, active)
    if not turn or not active:
        raise RuntimeError(
            "The disposable chat must have a current Claude quota failure"
        )
    if queue.get("paused") == "1":
        raise RuntimeError("Recovery is paused")
    if any(
        row["session"] == session
        and row["turn"] == turn.turn_id
        and row["state"] != "pending"
        for row in queue.status()
    ):
        raise RuntimeError("This disposable turn already has a recovery attempt")
    queue.set("active", active)
    queue.add(turn)
    print(
        "Blocked disposable turn queued. Bring Conductor forward, lock the Mac for at least 5 seconds, then unlock.",
        flush=True,
    )
    gate = UnlockCycle()
    end = monotonic() + 180
    last = None
    while monotonic() < end:
        state = desktop.session_state()
        if not gate.observe(state):
            report = "Mac locked. Recovery is queued." if state == "locked" else None
        else:
            try:
                desktop.front()
            except RuntimeError:
                if last != "Unlocked. Bring Conductor forward to continue.":
                    print("Unlocked. Bring Conductor forward to continue.", flush=True)
                    last = "Unlocked. Bring Conductor forward to continue."
                sleep(1)
                continue
            if observer.busy():
                if last != "Waiting for other Claude work to settle":
                    print("Waiting for other Claude work to settle", flush=True)
                    last = "Waiting for other Claude work to settle"
                sleep(2)
                continue
            if provider.active(claude) != active:
                raise RuntimeError("Claude login changed during the test")
            selection = provider.usage(claude)
            original = selection.get(active)
            if original is None or original.state != "exhausted":
                raise RuntimeError(
                    "The active Claude account is no longer confirmed exhausted"
                )
            from .rules import select_target

            target = select_target(turn, scoped, selection, datetime.now(UTC))
            if target.kind != "handoff" or target.account_id == active:
                raise RuntimeError(
                    "The test needs a different Claude account with available quota"
                )
            if queue.get("paused") == "1":
                raise RuntimeError("Recovery was paused")
            report = tick(
                queue,
                scoped,
                session,
                since,
                observer,
                provider,
                desktop,
                handoff,
                True,
            )
            if any(
                row["session"] == session
                and row["turn"] == turn.turn_id
                and row["state"] in {"verified", "retrying", "attention", "cancelled"}
                for row in queue.status()
            ):
                print(report, flush=True)
                return 0 if report == "Same-thread Retry recorded by Conductor" else 3
        if report and report != last:
            print(report, flush=True)
            last = report
        sleep(1)
    raise RuntimeError("Unlock test timed out; check the queue before restarting")


def test_handoff(config, session):
    from time import monotonic
    from uuid import uuid4

    from .domain import BlockedTurn, ModelChoice

    observer = Conductor(config.conductor_db)
    workspace = observer.disposable_workspace(session)
    source = ModelChoice("claude", "sonnet-5-5-1m", "high")
    turn = BlockedTurn(
        workspace, session, "", "", None, source, datetime.now(UTC), None
    )
    title = observer.title(turn)
    if title != f"Disposable shared login test {session[:8]}":
        raise RuntimeError("The disposable source chat could not be verified")
    desktop = Desktop()
    desktop.require()
    handoff = Handoff(desktop)
    marker = uuid4().hex
    destination = handoff.prepare(
        turn, ModelChoice("codex", "gpt-6.2-sol", "high"), title, marker
    )
    handoff.submit(turn, destination, marker, title)
    until = monotonic() + 12
    while monotonic() < until:
        if observer.receipt(destination, marker, session):
            print(
                f"Conductor recorded the test transcript and continuation in {destination}"
            )
            return 0
        sleep(0.25)
    print(
        "Test submission could not be confirmed. Inspect the new chat before retrying.",
        file=sys.stderr,
    )
    return 3


def test_retry(config, session, state):
    observer = Conductor(config.conductor_db)
    observer.disposable_workspace(session)
    desktop = Desktop()
    handoff = Handoff(desktop)
    with Queue(state) as queue:
        existing = reconcile(queue, observer, session)
        if existing:
            print(existing)
            return 0 if existing.startswith("Same-thread Retry recorded") else 3
        since = datetime.min.replace(tzinfo=UTC)
        turn = observer.blocked(session, since, None)
        if turn is None:
            raise RuntimeError(
                "The disposable chat has no current Claude quota failure"
            )
        handoff.prepare_retry(turn)
        cursor = observer.retry_cursor(session)
        current = observer.blocked(session, since, None)
        if current is None or current.turn_id != turn.turn_id:
            raise RuntimeError("The disposable chat changed before Retry")
        queue.add(turn)
        if not queue.transition(turn, "pending", "retrying", str(cursor)):
            raise RuntimeError("This disposable turn already has a recovery attempt")
        handoff.submit_retry(turn)
        result = reconcile(queue, observer, session, wait=True)
        print(result)
        return 0 if result == "Same-thread Retry recorded by Conductor" else 3


def setup_accounts(args):
    from .setup import import_accounts

    if not args.cswap:
        raise RuntimeError("Account backend is missing; reinstall ai-sub-switch")
    provider = Cswap(args.cswap, bundled=bool(getattr(sys, "frozen", False)))
    if args.command == "accounts" and args.action == "add":
        # Enrollment captures the current normal Claude login. Suspend recovery
        # while metadata is imported and leave existing pause preference intact.
        with Queue(args.state) as queue:
            paused = queue.get("paused") or "0"
            queue.set("paused", "1")
            try:
                accounts = provider.enroll(args.name)
                import_accounts(args.config, accounts)
            finally:
                queue.set("paused", paused)
        print(
            "Account saved. Run aisub setup to apply the account list to the service."
        )
        return 0
    accounts = provider.enrolled()
    if args.command == "accounts":
        for account in accounts:
            print(
                f"{account.label}  {account.backend_ref}  {'enabled' if account.enabled else 'disabled'}"
            )
        if not accounts:
            print(
                "No subscriptions enrolled. Sign in through Claude Code, then run aisub accounts add --name Work."
            )
        return 0
    if not accounts:
        raise RuntimeError(
            "No subscriptions enrolled. Sign in through Claude Code, run aisub accounts add --name Work, then rerun aisub setup."
        )
    config = import_accounts(args.config, accounts)
    print(f"Configured {len(config.accounts)} accounts in {args.config}")
    print(
        "Recovery observes all eligible local Claude chats. It waits for an unlocked Mac and foreground Conductor."
    )
    print(
        "Grant Accessibility to AI Subscription Switcher Helper with aisub helper authorize. Python needs no Accessibility permission."
    )
    if args.no_start:
        return 0
    enable = args.yes
    if not enable and sys.stdin.isatty():
        enable = input(
            "Enable automatic recovery at login? [y/N] "
        ).strip().lower() in {"y", "yes"}
    if enable:
        if not any(a.enabled and a.provider == "claude" for a in config.accounts):
            raise RuntimeError(
                "Enable at least one Claude account before starting recovery"
            )
        from .native_helper import start_helper

        start_helper()
        service_manager(args).restart()
        print(
            "Background recovery enabled. Check aisub status and aisub doctor for waiting conditions."
        )
    else:
        print("Configuration saved. Run aisub service start when ready.")
    return 0


def print_status(queue, as_json):
    monitor = json.loads(queue.get("monitor") or "null")
    report = {
        "paused": queue.get("paused") == "1",
        "recoveries": queue.status(),
        "monitor": monitor,
    }
    if monitor:
        age = (
            datetime.now(UTC) - datetime.fromisoformat(monitor["heartbeat"])
        ).total_seconds()
        report["heartbeat_fresh"] = 0 <= age < 120
    if as_json:
        print(json.dumps(report, indent=2))
        return
    print("Recovery paused" if report["paused"] else "Recovery enabled")
    if not monitor:
        print("No automatic-monitor heartbeat yet. Check aisub service status.")
    else:
        print_background_accessibility(monitor)
        print(
            f"Last monitor update: {monitor['heartbeat']}"
            + (
                " (stale; check aisub service status)"
                if not report["heartbeat_fresh"]
                else ""
            )
        )
        if monitor.get("error"):
            print(monitor["error"])
        else:
            print(f"Eligible chats observed: {monitor.get('observed_chats', 0)}")
            for session, message in monitor.get("reports", {}).items():
                if message != "No eligible blocked turn":
                    print(f"{session}: {message}")
    for row in report["recoveries"]:
        if row["state"] not in {"verified", "cancelled"}:
            print(f"{row['session']}: {row['state']} {row['detail']}")


def print_background_accessibility(monitor):
    if not monitor or not monitor.get("live"):
        return
    if monitor.get("helper_available") is False:
        print(
            f"Native helper: stopped (last check: {monitor['heartbeat']}); "
            "the app restarts it automatically"
        )
        return
    trusted = monitor.get("accessibility_trusted")
    label = "allowed" if trusted else "denied" if trusted is False else "unknown"
    if monitor.get("helper_error"):
        print(f"Native helper: {monitor['helper_error']}")
    print(f"Native helper Accessibility: {label} (last check: {monitor['heartbeat']})")
    if trusted is False:
        print(
            "Run aisub helper authorize and enable AI Subscription Switcher Helper in Accessibility settings."
        )


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if getattr(sys, "frozen", False):
            if not isinstance(args.cswap, tuple):
                raise ValueError("The app uses its embedded Claude backend")
            if args.command in {
                "helper",
                "service",
                "setup",
                "launch-agent",
                "test-handoff",
                "run",
            }:
                raise ValueError(
                    "Use the source CLI to manage the legacy recovery service"
                )
        configure_logging(args.log_file)
        if args.command == "helper":
            from .native_helper import APP as HELPER_APP
            from .native_helper import (
                HelperClient,
                helper_manager,
                install_helper,
                start_helper,
            )

            if args.action == "install":
                install_helper(args.app)
                print(
                    f"Installed signed helper: {HELPER_APP}. Run aisub helper authorize."
                )
            elif args.action == "start":
                start_helper()
            elif args.action in {"stop", "uninstall"}:
                getattr(helper_manager(), args.action)()
                print("Helper stopped; app and durable retry intents retained")
            else:
                if args.action == "authorize":
                    start_helper()
                print(
                    json.dumps(
                        HelperClient().request(
                            command="request-access"
                            if args.action == "authorize"
                            else "status"
                        ),
                        indent=2,
                    )
                )
            return 0
        if args.command in {"setup", "accounts"}:
            return setup_accounts(args)
        if args.command == "service":
            manager = service_manager(args)
            if args.action == "status":
                print(json.dumps(manager.health(), indent=2))
            else:
                if args.action in {"start", "restart"}:
                    load_config(args.config)
                    if not args.cswap:
                        raise RuntimeError(
                            "Run aisub setup to configure the account backend"
                        )
                    from .native_helper import start_helper

                    start_helper()
                getattr(manager, args.action)()
                print(f"Service {args.action} completed")
            return 0
        if args.command == "init":
            init_config(args.config)
            print(f"Created configuration: {args.config}")
            return 0
        if args.command == "validate":
            load_config(args.config)
            print("Configuration is valid")
            return 0
        if args.command == "recheck":
            config = load_config(args.config)
            session = str(args.session)
            with Queue(args.state) as queue:
                rows = [row for row in queue.status() if row["session"] == session]
                if any(
                    row["state"] in {"preparing", "retrying", "submitting"}
                    for row in rows
                ):
                    raise RuntimeError(
                        "This chat has an unfinished or uncertain attempt; recheck cannot reset it"
                    )
                turn = Conductor(config.conductor_db).blocked(
                    session, datetime.min.replace(tzinfo=UTC), None
                )
                if not turn:
                    print(
                        "This chat is no longer quota-blocked; the monitor will clear stale attention"
                    )
                    return 0
                if not any(
                    row["turn"] == turn.turn_id and row["state"] == "attention"
                    for row in rows
                ):
                    raise RuntimeError(
                        "The current blocked turn has no held recovery to recheck"
                    )
                queue.set(f"recheck:{session}", turn.turn_id)
                print(
                    "Recheck queued for the current turn. The running monitor will revalidate it before recovery."
                )
            return 0
        if args.command in {"status", "pause", "resume"}:
            with Queue(args.state) as queue:
                if args.command == "status":
                    print_status(queue, args.json)
                else:
                    queue.set("paused", "1" if args.command == "pause" else "0")
                    print(
                        "Recovery paused"
                        if args.command == "pause"
                        else "Recovery enabled"
                    )
            return 0
        if args.command == "doctor":
            desktop = Desktop()
            print(
                f"Conductor {detect_version()}; desktop unlocked: {desktop.unlocked()}; "
                f"native helper Accessibility trusted: {desktop.trusted()}; cswap found: {bool(args.cswap)}"
            )
            if getattr(desktop, "error", None):
                print(desktop.error)
            with Queue(args.state) as queue:
                print_background_accessibility(
                    json.loads(queue.get("monitor") or "null")
                )
            return 0
        if args.command == "test-handoff":
            config = load_config(args.config)
            if args.same_thread:
                return test_retry(config, str(args.session), args.state)
            return test_handoff(config, str(args.session))
        if args.command == "verify-codex-draft":
            from .adapters.conductor_codex import verify_draft_binding

            config = load_config(args.config)
            account = next(
                (item for item in config.accounts if item.id == args.account), None
            )
            if account is None or account.provider != "codex" or not account.enabled:
                raise ValueError(
                    "Choose an enabled Codex account from the configuration"
                )
            binding = verify_draft_binding(
                Conductor(config.conductor_db),
                str(args.workspace),
                str(args.session),
                account,
                Path(args.codex),
                args.profile,
            )
            if binding is None:
                raise RuntimeError(
                    "Could not verify the configured subscription for this Conductor draft"
                )
            print("Codex subscription verified for this Conductor draft.")
            return 0
        if not args.cswap:
            raise RuntimeError("Pass --cswap with the path to the enrolled switcher")
        config = load_config(args.config)
        if args.command == "launch-agent":
            launch_agent(args)
            return 0
        with Queue(args.state) as queue:
            return run(args, config, queue, Desktop())
    except ConfigError as exc:
        report_message(args, str(exc), error=True)
        return 2
    except (
        ImportError,
        OSError,
        RuntimeError,
        ValueError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        report_message(args, str(exc), error=True)
        return 3
    except EOFError:
        print("Setup ended before service enablement", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
