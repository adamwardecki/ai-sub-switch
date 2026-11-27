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
