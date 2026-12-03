import sys
from pathlib import Path

from ai_sub_switch.runtime import RuntimePaths


def test_supervisor_stops_monitor_before_helper(tmp_path):
    from ai_sub_switch.app_supervisor import RuntimeSupervisor

    supervisor = RuntimeSupervisor(
        RuntimePaths((), (), Path("/missing"), False), tmp_path / "state"
    )
    audit = tmp_path / "order"

    def child(name):
        return supervisor.spawn(
            (
                sys.executable,
                "-c",
                "import sys; sys.stdin.buffer.read(); open(sys.argv[1], 'a').write(sys.argv[2])",
                str(audit),
                name,
            )
        )

    supervisor.helper = child("helper")
    supervisor.monitor = child("monitor")
    supervisor.stop()
    assert audit.read_text() == "monitorhelper"
    assert supervisor.helper is None and supervisor.monitor is None


def test_supervisor_does_not_start_unbundled_recovery(tmp_path):
    import pytest

    from ai_sub_switch.app_supervisor import RuntimeSupervisor

    supervisor = RuntimeSupervisor(
        RuntimePaths((), (), Path("/missing"), False), tmp_path / "state"
    )
    with pytest.raises(RuntimeError, match="signed app"):
        supervisor.start(tmp_path / "config")


def test_policy_edit_waits_for_recovery_and_restarts_owned_monitor(
    tmp_path, monkeypatch
):
    import pytest

    from ai_sub_switch.app_supervisor import RuntimeSupervisor
    from ai_sub_switch.operations import BusyError, OperationGate

    supervisor = RuntimeSupervisor(
        RuntimePaths((), (), Path("/missing"), False), tmp_path / "state"
    )
    config = tmp_path / "config"
    monitor = supervisor.spawn(
        (sys.executable, "-c", "import sys; sys.stdin.buffer.read()")
    )
    supervisor.monitor = monitor
    restarted = []
    monkeypatch.setattr(
        supervisor,
        "start",
        lambda path, *, standalone: restarted.append((path.read_text(), standalone)),
    )
    try:
        with OperationGate(tmp_path / "operation.lock").acquire("recovery"):
            with pytest.raises(BusyError), supervisor.edit_policy(config):
                pytest.fail("Policy edit overlapped a recovery operation")
            assert monitor.poll() is None
        with supervisor.edit_policy(config):
            assert monitor.poll() == 0
            config.write_text("new policy")
        assert restarted == [("new policy", False)]
    finally:
        supervisor.stop()


def _sleeper(supervisor):
    return supervisor.spawn(
        (sys.executable, "-c", "import sys; sys.stdin.buffer.read()")
    )


def _exited(supervisor):
    child = supervisor.spawn((sys.executable, "-c", "pass"))
    child.wait(timeout=5)
    return child


class _ReadyClient:
    def request(self, **payload):
        return {"accessibility_trusted": True}


def test_dead_helper_is_restarted_while_the_monitor_owns_recovery(
    tmp_path, monkeypatch
):
    from ai_sub_switch import app_supervisor
    from ai_sub_switch.app_supervisor import RuntimeSupervisor
    from ai_sub_switch.operations import OperationGate

    supervisor = RuntimeSupervisor(
        RuntimePaths((), (), tmp_path / "Helper.app", True), tmp_path / "state"
    )
    monkeypatch.setattr(
        app_supervisor, "bundled_helper_client", lambda _: _ReadyClient()
    )
    spawned = []
    real_spawn = supervisor.spawn

    def spawn(command):
        spawned.append(command)
        return real_spawn((sys.executable, "-c", "import sys; sys.stdin.buffer.read()"))

    supervisor.monitor = _sleeper(supervisor)
    supervisor.helper = _exited(supervisor)
    monkeypatch.setattr(supervisor, "spawn", spawn)
    try:
        # The running monitor holds live.lock for its whole lifetime.
        with OperationGate(tmp_path / "live.lock").acquire("app monitor"):
            assert supervisor.revive_helper() is True
        assert spawned == [
            (str(tmp_path / "Helper.app/Contents/MacOS/RecoveryHelper"), "--owned")
        ]
        assert supervisor.status() == {
            "owned_helper": True,
            "owned_monitor": True,
            "helper_error": None,
        }
        assert supervisor.revive_helper() is None
    finally:
        supervisor.stop()


def test_helper_is_not_restarted_without_an_owned_conductor_monitor(tmp_path):
    from ai_sub_switch.app_supervisor import RuntimeSupervisor

    supervisor = RuntimeSupervisor(
        RuntimePaths((), (), tmp_path / "Helper.app", True), tmp_path / "state"
    )
    supervisor.helper = _exited(supervisor)
    assert supervisor.revive_helper() is None
    supervisor.helper = None
    supervisor.monitor = _sleeper(supervisor)  # standalone monitoring has no helper
    try:
        assert supervisor.revive_helper() is None
    finally:
        supervisor.stop()


def test_failed_helper_restart_is_reported_and_retried(tmp_path, monkeypatch):
    from ai_sub_switch import app_supervisor
    from ai_sub_switch.app_supervisor import RuntimeSupervisor

    supervisor = RuntimeSupervisor(
        RuntimePaths((), (), tmp_path / "Helper.app", True), tmp_path / "state"
    )

    def missing(_):
        raise RuntimeError("bundle removed")

    monkeypatch.setattr(app_supervisor, "bundled_helper_client", missing)
    monitor = supervisor.monitor = _sleeper(supervisor)
    supervisor.helper = _exited(supervisor)
    try:
        assert supervisor.revive_helper() is False
        status = supervisor.status()
        assert status["owned_monitor"] is True and status["owned_helper"] is False
        assert "Quit and reopen" in status["helper_error"]
        assert monitor.poll() is None
        monkeypatch.setattr(
            app_supervisor, "bundled_helper_client", lambda _: _ReadyClient()
        )
        sleeper = _sleeper(supervisor)
        monkeypatch.setattr(supervisor, "spawn", lambda _: sleeper)
        assert supervisor.revive_helper() is True
        assert supervisor.status()["helper_error"] is None
    finally:
        supervisor.stop()


def test_watchdog_survives_unexpected_errors(tmp_path, monkeypatch):
    from threading import Event

    from ai_sub_switch.app_supervisor import RuntimeSupervisor

    supervisor = RuntimeSupervisor(
        RuntimePaths((), (), tmp_path / "Helper.app", True), tmp_path / "state"
    )
    calls = []
    recovered = Event()

    def revive():
        calls.append(None)
        if len(calls) == 1:
            raise ValueError("unexpected helper response")
        recovered.set()
        return True

    monkeypatch.setattr(supervisor, "revive_helper", revive)
    stop = supervisor.watch(interval=0.01)
    try:
        assert recovered.wait(timeout=5)
    finally:
        stop()
