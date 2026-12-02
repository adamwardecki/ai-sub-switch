import multiprocessing

import pytest


def try_enter(path, messages):
    from ai_sub_switch.operations import BusyError, OperationGate

    try:
        with OperationGate(path).acquire("activate"):
            messages.put("entered")
    except BusyError:
        messages.put("busy")


def test_two_processes_cannot_mutate_together(tmp_path):
    from ai_sub_switch.operations import OperationGate

    ctx = multiprocessing.get_context("spawn")
    messages = ctx.Queue()
    path = tmp_path / "operation.lock"
    with OperationGate(path).acquire("recovery"):
        process = ctx.Process(target=try_enter, args=(path, messages))
        process.start()
        process.join(8)
        assert process.exitcode == 0
        assert messages.get(timeout=2) == "busy"
    with OperationGate(path).acquire("activate"):
        pass


def test_maintenance_excludes_mutations_and_requires_correct_lease(tmp_path):
    from ai_sub_switch.operations import BusyError, OperationGate

    path = tmp_path / "operation.lock"
    gate = OperationGate(path)
    lease = gate.begin_maintenance()
    with pytest.raises(BusyError), OperationGate(path).acquire("activate"):
        pytest.fail("entered during maintenance")
    with pytest.raises(ValueError):
        gate.end_maintenance("wrong")
    gate.end_maintenance(lease)
    with OperationGate(path).acquire("activate"):
        pass


def test_uncertain_intent_blocks_maintenance(tmp_path):
    from ai_sub_switch.operations import BusyError, OperationGate

    gate = OperationGate(tmp_path / "operation.lock", has_uncertain=lambda: True)
    with pytest.raises(BusyError, match="uncertain"):
        gate.begin_maintenance()
    with gate.acquire("reconcile"):
        pass
