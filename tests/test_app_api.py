import json
from io import BytesIO


def test_app_api_replies_to_multiple_frames_and_sanitizes_errors(tmp_path):
    from ai_sub_switch.app_api import serve

    def frame(id, command, version=1):
        return (
            json.dumps(
                {"id": id, "version": version, "command": command, "args": {}}
            ).encode()
            + b"\n"
        )

    data = (
        frame("ok-1", "status")
        + frame("future", "status", 2)
        + frame("unknown", "run-shell")
        + frame("ok-2", "accounts.list")
        + frame("quota", "quota.read")
    )
    output = BytesIO()
    serve(BytesIO(data), output, tmp_path / "config", tmp_path / "state")
    status, future, unknown, accounts, quota = [
        json.loads(line) for line in output.getvalue().splitlines()
    ]
    assert status["id"] == "ok-1"
    assert status["data"]["recovery"] == "unconfigured"
    assert future["error"]["code"] == "invalid_request"
    assert unknown["error"]["code"] == "invalid_request"
    assert accounts["data"] == {"accounts": []}
    assert quota["data"] == {"accounts": []}
    assert list(tmp_path.iterdir()) == []


def test_oversize_frame_does_not_run_later_commands(tmp_path):
    from ai_sub_switch.app_api import serve

    output = BytesIO()
    serve(
        BytesIO(b"x" * (64 * 1024 + 1) + b"\n"),
        output,
        tmp_path / "config",
        tmp_path / "state",
    )
    assert json.loads(output.getvalue())["error"]["code"] == "invalid_request"
