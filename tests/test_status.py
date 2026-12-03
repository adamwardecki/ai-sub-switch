import json
from datetime import UTC, datetime
from types import SimpleNamespace

from ai_sub_switch import cli
from ai_sub_switch.recovery import Queue


def test_status_reports_background_accessibility_failure(tmp_path, capsys):
    with Queue(tmp_path / "state") as queue:
        queue.set(
            "monitor",
            json.dumps(
                {
                    "heartbeat": datetime.now(UTC).isoformat(),
                    "live": True,
                    "accessibility_trusted": False,
                    "observed_chats": 2,
                    "reports": {},
                }
            ),
        )
        cli.print_status(queue, False)
    assert "Native helper Accessibility: denied" in capsys.readouterr().out


def test_doctor_distinguishes_terminal_from_background_permission(
    tmp_path, monkeypatch, capsys
):
    path = tmp_path / "state"
    with Queue(path) as queue:
        queue.set(
            "monitor",
            json.dumps(
                {
                    "heartbeat": datetime.now(UTC).isoformat(),
                    "live": True,
                    "accessibility_trusted": False,
                }
            ),
        )
    monkeypatch.setattr(
        cli,
        "Desktop",
        lambda: SimpleNamespace(
            unlocked=lambda: True,
            trusted=lambda: True,
            ax=SimpleNamespace(AXIsProcessTrusted=lambda: True),
        ),
    )
    monkeypatch.setattr(cli, "detect_version", lambda: "0.100.0")
    assert cli.main(["--state", str(path), "doctor"]) == 0
    output = capsys.readouterr().out
    assert "Native helper Accessibility: denied" in output


def test_status_reports_a_stopped_helper_instead_of_denied_permission(tmp_path, capsys):
    with Queue(tmp_path / "state") as queue:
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
    assert "denied" not in output and "authorize" not in output
