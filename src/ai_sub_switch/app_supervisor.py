"""Own the bundled recovery children for the lifetime of the menu app."""

import os
import re
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event, RLock, Thread
from time import monotonic, sleep

from .config import load_config
from .migrations import migrate_state
from .native_helper import EXECUTABLE, IDENTIFIER, HelperClient, verify_app
from .operations import BusyError, OperationGate
from .recovery import Queue as LegacyQueue
from .runtime import RuntimePaths
from .service import LABEL, ServiceManager


def watch_parent_pipe() -> None:
    def wait() -> None:
        # The supervisor sends no bytes. EOF also arrives on an unexpected exit.
        while sys.stdin.buffer.read(1):
            pass
        os.kill(os.getpid(), signal.SIGTERM)

    Thread(target=wait, daemon=True).start()


def bundled_helper_client(paths: RuntimePaths) -> HelperClient:
    outer = paths.helper_app.parents[2]
    result = subprocess.run(
        ["/usr/bin/codesign", "-d", "--verbose=4", str(outer)],
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    match = re.search(r"^TeamIdentifier=([A-Z0-9]{10})$", result.stderr, re.MULTILINE)
    if not match:
        raise RuntimeError("Use a certificate-signed app to start native recovery")
    publisher = f'anchor apple generic and certificate leaf[subject.OU] = "{match[1]}"'
    verify_app(outer, f'identifier "com.ai-sub-switch.app" and {publisher}')
    requirement = f'identifier "{IDENTIFIER}" and {publisher}'
    verify_app(paths.helper_app, requirement)
    return HelperClient(app=paths.helper_app, requirement=requirement)


def has_uncertain(state: Path) -> bool:
    if (state.parent / "enrollment.pending").exists():
        return True
    if not state.exists():
        return False
    with closing(
        sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as database:
        version = database.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 2):
            raise ValueError("Unsupported recovery state version")
        query = (
            "SELECT 1 FROM recovery WHERE state IN ('preparing','retrying','submitting') LIMIT 1"
            if version == 0
            else "SELECT 1 FROM scoped_recovery WHERE state IN ('preparing','retrying','submitting') LIMIT 1"
        )
        return database.execute(query).fetchone() is not None


class RuntimeSupervisor:
    def __init__(self, paths: RuntimePaths, state: Path) -> None:
        self.paths = paths
        self.state = state
        self.helper: subprocess.Popen | None = None
        self.monitor: subprocess.Popen | None = None
        self.owner = OperationGate(state.parent / "app-recovery.lock")
        self._ownership = None
        self.maintenance = OperationGate(
            state.parent / "live.lock", lambda: has_uncertain(state)
        )
        self.maintenance_token: str | None = None
        self.helper_error: str | None = None
        # Serializes API requests with the helper watchdog thread.
        self.lock = RLock()

    @staticmethod
    def spawn(command: tuple[str, ...]) -> subprocess.Popen:
        return subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    @staticmethod
    def _stop(child: subprocess.Popen | None) -> None:
        if child is None:
            return
        if child.stdin:
            child.stdin.close()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)

    def stop(self) -> None:
        try:
            self._stop(self.monitor)
        finally:
            self.monitor = None
            try:
                self._stop(self.helper)
            finally:
                self.helper = None
                self.helper_error = None
                if self._ownership is not None:
                    self._ownership.__exit__(None, None, None)
                    self._ownership = None

    def begin_maintenance(self) -> str:
        token = self.maintenance.begin_maintenance()
        try:
            # We own live.lock, so any running helper is idle and can exit.
            self.stop()
        except BaseException:
            self.maintenance.end_maintenance(token)
            raise
        self.maintenance_token = token
        return token

    def end_maintenance(self, token: str) -> None:
        self.maintenance.end_maintenance(token)
        self.maintenance_token = None

    def close(self) -> None:
        try:
            self.stop()
        finally:
            if self.maintenance_token is not None:
                self.end_maintenance(self.maintenance_token)

    def status(self) -> dict[str, bool | str | None]:
        helper_running = self.helper is not None and self.helper.poll() is None
        monitor_running = self.monitor is not None and self.monitor.poll() is None
        return {
            "owned_helper": helper_running,
            "owned_monitor": monitor_running,
            "helper_error": self.helper_error,
        }

    def revive_helper(self) -> bool | None:
        """Restart an owned helper that exited while its Conductor monitor runs.

        Returns None when nothing needed restarting, True after a restart and
        False when the restart failed and should be retried later.
        """
        with self.lock:
            monitor_running = self.monitor is not None and self.monitor.poll() is None
            if (
                self.maintenance_token is not None
                or not monitor_running
                or self.helper is None  # standalone monitoring owns no helper
                or self.helper.poll() is None
            ):
                return None
            try:
                # The monitor holds live.lock and this supervisor still holds the
                # app-recovery lease, so neither is acquired again here.
                self._launch_helper(bundled_helper_client(self.paths))
            except (RuntimeError, OSError, subprocess.SubprocessError):
                self.helper_error = (
                    "The recovery helper stopped and could not restart. "
                    "Quit and reopen AI Subscription Switcher."
                )
                return False
            self.helper_error = None
            return True

    def watch(self, interval: float = 10.0) -> Callable[[], None]:
        """Keep the owned helper alive in the background; returns a stop function."""
        stopped = Event()

        def loop() -> None:
            delay = interval
            while not stopped.wait(delay):
                try:
                    failed = self.revive_helper() is False
                except Exception:  # noqa: BLE001 - the watchdog must outlive any failure
                    failed = True
                delay = min(delay * 2, 300.0) if failed else interval

        Thread(target=loop, name="helper-watchdog", daemon=True).start()
        return stopped.set

    def _start_helper(self) -> HelperClient:
        if not self.paths.bundled:
            raise RuntimeError("Recovery requires a signed app")
        if any(
            ServiceManager([], label=label).health()["loaded"]
            for label in (LABEL, IDENTIFIER)
        ):
            raise BusyError("A legacy service is running")
        client = bundled_helper_client(self.paths)
        if self.helper is not None and self.helper.poll() is None:
            return client
        self.stop()
        with OperationGate(self.state.parent / "live.lock").acquire("helper startup"):
            return self._spawn_helper(client)

    def _spawn_helper(self, client: HelperClient) -> HelperClient:
        lease = self.owner.acquire("app-owned recovery")
        lease.__enter__()
        self._ownership = lease
        try:
            return self._launch_helper(client)
        except BaseException:
            self.stop()
            raise

    def _launch_helper(self, client: HelperClient) -> HelperClient:
        self.helper = self.spawn(
            (str(self.paths.helper_app / "Contents/MacOS" / EXECUTABLE), "--owned")
        )
        deadline = monotonic() + 5
        while monotonic() < deadline and self.helper.poll() is None:
            try:
                client.request(command="status")
                return client
            except RuntimeError:
                sleep(0.15)
        # Leave the exited child in place so status and the watchdog see it.
        self._stop(self.helper)
        raise RuntimeError("Bundled native helper did not become ready")

    def authorize(self) -> bool:
        status = self._start_helper().request(command="request-access")
        return status.get("accessibility_trusted") is True

    @contextmanager
    def edit_policy(self, config: Path):
        # The monitor caches its policy. Stop it between ticks and keep the
        # existing helper alive so a policy edit can resume recovery in place.
        with OperationGate(self.state.parent / "operation.lock").acquire("policy edit"):
            monitor = self.monitor
            running = monitor is not None and monitor.poll() is None
            if running:
                self._stop(monitor)
                self.monitor = None
            try:
                with OperationGate(self.state.parent / "live.lock").acquire(
                    "policy edit"
                ):
                    yield
            finally:
                if running:
                    self.start(
                        config, standalone=monitor.args[1] == "app-monitor-standalone"
                    )

    def start(self, config: Path, *, standalone: bool = False) -> None:
        if not self.paths.bundled:
            raise RuntimeError("Recovery requires a signed app")
        configured = load_config(config)
        if not any(a.provider == "claude" and a.enabled for a in configured.accounts):
            raise ValueError("Configure a Claude account first")
        if self.monitor is not None and self.monitor.poll() is None:
            return
        if standalone:
            if ServiceManager([], label=LABEL).health()["loaded"]:
                raise BusyError("A legacy service is running")
            if self._ownership is None:
                lease = self.owner.acquire("standalone monitoring")
                lease.__enter__()
                self._ownership = lease
        else:
            host = self._start_helper()
            if not host.request(command="status").get("accessibility_trusted"):
                raise RuntimeError("Grant Accessibility to the bundled helper first")
        if not self.state.exists():
            with LegacyQueue(self.state):
                pass
        if not configured.adapters:
            migrate_state(config, self.state, "conductor")
        self.monitor = self.spawn(
            (
                self.paths.engine_argv[0],
                "app-monitor-standalone" if standalone else "app-monitor",
                str(config),
                str(self.state),
            )
        )
        try:
            if self.monitor.wait(timeout=0.2) is not None:
                raise RuntimeError("Bundled recovery monitor could not start")
        except subprocess.TimeoutExpired:
            return
