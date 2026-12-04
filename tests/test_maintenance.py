from pathlib import Path

import pytest
from test_capability_selection import NOW, TURN
from test_scoped_queue import TARGET

from ai_sub_switch.app_supervisor import RuntimeSupervisor
from ai_sub_switch.operations import BusyError, OperationGate
from ai_sub_switch.queue import Queue
from ai_sub_switch.runtime import RuntimePaths


def test_update_lease_excludes_legacy_and_app_recovery(tmp_path):
    state = tmp_path / "state"
    with Queue(state):
        pass
    supervisor = RuntimeSupervisor(RuntimePaths((), (), Path("/missing"), False), state)
    with (
        OperationGate(tmp_path / "live.lock").acquire("recovery"),
        pytest.raises(BusyError),
    ):
        supervisor.begin_maintenance()
    lease = supervisor.begin_maintenance()
    with (
        pytest.raises(BusyError),
        OperationGate(tmp_path / "live.lock").acquire("recovery"),
    ):
        pytest.fail("recovery started while updating")
    supervisor.end_maintenance(lease)
    with OperationGate(tmp_path / "live.lock").acquire("recovery"):
        pass


def test_unconfirmed_submission_prevents_update(tmp_path):
    state = tmp_path / "state"
    with Queue(state) as queue:
        queue.add(TURN)
        assert queue.record_submission(queue.create_intent(TURN, TARGET), NOW)
    supervisor = RuntimeSupervisor(RuntimePaths((), (), Path("/missing"), False), state)
    with pytest.raises(BusyError, match="uncertain"):
        supervisor.begin_maintenance()
