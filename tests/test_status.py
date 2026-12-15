import json
from datetime import UTC, datetime

from test_capability_selection import NOW, TURN
from test_scoped_queue import TARGET

from ai_sub_switch import cli
from ai_sub_switch.queue import Queue


def heartbeat(queue, trusted):
    queue.set(
        "monitor",
        json.dumps(
            {
                "heartbeat": datetime.now(UTC).isoformat(),
                "live": True,
                "accessibility_trusted": trusted,
                "reports": {"conductor": "Waiting for capacity"},
            }
        ),
    )


def test_status_reports_monitor_and_unfinished_rows(tmp_path, capsys):
    path = tmp_path / "state"
    with Queue(path) as queue:
        heartbeat(queue, False)
        queue.add(TURN)
        intent = queue.create_intent(TURN, TARGET)
        assert queue.record_submission(intent, NOW)
    assert cli.main(["--state", str(path), "status"]) == 0
    output = capsys.readouterr().out
    assert "Native helper Accessibility: denied" in output
    assert "conductor: Waiting for capacity" in output
    assert f"{TURN.session_id}: submitting" in output


def test_status_reports_a_stopped_helper_instead_of_denied_permission(tmp_path, capsys):
    path = tmp_path / "state"
    with Queue(path) as queue:
        queue.set(
            "monitor",
            json.dumps(
                {
                    "heartbeat": datetime.now(UTC).isoformat(),
                    "live": True,
                    "accessibility_trusted": None,
                    "helper_available": False,
                    "reports": {},
                }
            ),
        )
        cli.print_status(queue, False)
    output = capsys.readouterr().out
    assert "Native helper: stopped" in output
    assert "denied" not in output


def test_status_json_is_machine_readable(tmp_path, capsys):
    path = tmp_path / "state"
    with Queue(path) as queue:
        heartbeat(queue, True)
    assert cli.main(["--state", str(path), "status", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["paused"] is False
    assert report["heartbeat_fresh"] is True
    assert report["recoveries"] == []


def test_status_without_state_does_not_create_it(tmp_path, capsys):
    path = tmp_path / "state"
    assert cli.main(["--state", str(path), "status"]) == 0
    assert "No recovery state yet" in capsys.readouterr().out
    assert not path.exists()


def test_pause_and_resume_write_the_shared_flag(tmp_path):
    path = tmp_path / "state"
    assert cli.main(["--state", str(path), "pause"]) == 0
    with Queue(path) as queue:
        assert queue.get("paused") == "1"
    assert cli.main(["--state", str(path), "resume"]) == 0
    with Queue(path) as queue:
        assert queue.get("paused") == "0"


def test_doctor_reports_conductor_config_and_monitor(tmp_path, monkeypatch, capsys):
    path = tmp_path / "state"
    with Queue(path) as queue:
        heartbeat(queue, False)
    monkeypatch.setattr(cli, "conductor_version", lambda: "0.100.0")
    monkeypatch.setattr(cli, "doctor_probes", lambda config: {})
    assert (
        cli.main(
            ["--config", str(tmp_path / "missing.toml"), "--state", str(path), "doctor"]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "Conductor: 0.100.0" in output
    assert "Configuration: missing" in output
    assert "Native helper Accessibility: denied" in output


def test_doctor_prints_probe_results(tmp_path, monkeypatch, capsys):
    from ai_sub_switch.probe import Probe

    monkeypatch.setattr(cli, "conductor_version", lambda: "0.103.0")
    monkeypatch.setattr(
        cli, "doctor_probes", lambda config: {"detect": Probe(False, "changed")}
    )
    cli.main(
        ["--config", str(tmp_path / "c.toml"), "--state", str(tmp_path / "s"), "doctor"]
    )
    assert "Chat detection: off (changed)" in capsys.readouterr().out


def test_doctor_names_both_handoff_directions(capsys, monkeypatch, tmp_path):
    from ai_sub_switch import cli
    from ai_sub_switch.probe import Probe

    monkeypatch.setattr(
        cli,
        "doctor_probes",
        lambda config: {
            "handoff_codex": Probe(True),
            "handoff_claude": Probe(False, "Handoff to Claude is not set up"),
        },
    )
    cli.doctor(tmp_path / "missing.toml", tmp_path / "missing.db")
    out = capsys.readouterr().out
    assert "Handoff to Codex: on" in out
    assert "Handoff to Claude: off (Handoff to Claude is not set up)" in out
