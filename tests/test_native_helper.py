from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from ai_sub_switch.domain import BlockedTurn, ModelChoice


def test_native_handoff_sends_identifiers_without_text_or_ui_targets():
    from ai_sub_switch.native_helper import NativeHandoff

    sent = []
    desktop = SimpleNamespace(
        client=SimpleNamespace(request=lambda **kw: sent.append(kw))
    )
    turn = BlockedTurn(
        "w",
        "s",
        "t",
        "e",
        "a",
        ModelChoice("claude", "sonnet", "high"),
        datetime.now(UTC),
        None,
    )
    handoff = NativeHandoff(desktop)
    handoff.prepare_retry(turn)
    handoff.submit_retry(turn)
    assert sent == [
        {
            "command": command,
            "workspace": "w",
            "session": "s",
            "turn": "t",
            "model": "sonnet",
            "effort": "high",
        }
        for command in ("prepare-retry", "retry")
    ]
    assert handoff.supports_model_change is False


def test_missing_native_helper_never_falls_back_to_python_accessibility():
    from ai_sub_switch.desktop import DesktopUnavailable
    from ai_sub_switch.native_helper import NativeDesktop

    def absent(**kwargs):
        raise RuntimeError("Native helper is not running")

    desktop = NativeDesktop(client=SimpleNamespace(request=absent))
    assert not desktop.trusted()
    with pytest.raises(DesktopUnavailable, match="not running"):
        desktop.require()


def test_helper_reply_and_size_are_validated():
    from ai_sub_switch.native_helper import decode_response

    assert decode_response(b'{"version":1,"ok":true}')["ok"]
    with pytest.raises(RuntimeError, match="permission"):
        decode_response(b'{"version":1,"ok":false,"error":"permission denied"}')
    for value in (b"{}", b"[]", b"x" * 16385, b'{"version":true,"ok":true}'):
        with pytest.raises(RuntimeError):
            decode_response(value)


def test_model_handoff_is_refused_before_account_activation(tmp_path):
    from test_background import Environment

    from ai_sub_switch.domain import ModelMapping
    from ai_sub_switch.recovery import Queue

    env = Environment()
    env.handoff.supports_model_change = False
    env.config = replace(
        env.config,
        mappings=(
            ModelMapping(
                "claude",
                "sonnet-5-5-1m",
                "claude",
                "b",
                ModelChoice("claude", "opus", "high"),
            ),
        ),
    )
    with Queue(tmp_path / "state") as queue:
        result = env.cycle(queue)
        assert env.switches == env.sent == []
        assert "native helper" in result["reports"]["one"].lower()


def test_signature_verification_uses_a_textual_requirement(monkeypatch, tmp_path):
    from ai_sub_switch.native_helper import verify_app

    commands = []
    monkeypatch.setattr(
        "ai_sub_switch.native_helper.subprocess.run",
        lambda command, **kwargs: commands.append(command),
    )
    verify_app(tmp_path / "helper.app", 'identifier "com.ai-sub-switch.helper"')
    assert commands[0][-2] == '=identifier "com.ai-sub-switch.helper"'


def test_helper_has_its_own_launch_agent(monkeypatch, tmp_path):
    from ai_sub_switch import native_helper

    monkeypatch.setattr(native_helper, "APP", tmp_path / "Helper.app")
    manager = native_helper.helper_manager()
    assert manager.label == "com.ai-sub-switch.helper"
    assert manager.command == [
        str(tmp_path / "Helper.app/Contents/MacOS/RecoveryHelper")
    ]
    assert all("python" not in arg for arg in manager.command)


def test_helper_startup_allows_launch_services_delay(monkeypatch):
    from ai_sub_switch import native_helper

    readings = iter([0, 10, 20])
    calls = []

    def request(**kwargs):
        calls.append(kwargs)
        if len(calls) < 3:
            raise RuntimeError("LaunchServices still starting")
        return {"ok": True}

    monkeypatch.setattr(native_helper, "monotonic", lambda: next(readings))
    monkeypatch.setattr(native_helper, "sleep", lambda _: None)
    monkeypatch.setattr(
        native_helper, "HelperClient", lambda: SimpleNamespace(request=request)
    )
    assert native_helper.wait_for_helper() == {"ok": True}
