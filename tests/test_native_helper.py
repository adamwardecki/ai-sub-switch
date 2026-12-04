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


def test_missing_native_helper_never_falls_back_to_python_accessibility():
    from ai_sub_switch.errors import DesktopUnavailable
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


def test_signature_verification_uses_a_textual_requirement(monkeypatch, tmp_path):
    from ai_sub_switch.native_helper import verify_app

    commands = []
    monkeypatch.setattr(
        "ai_sub_switch.native_helper.subprocess.run",
        lambda command, **kwargs: commands.append(command),
    )
    verify_app(tmp_path / "helper.app", 'identifier "com.ai-sub-switch.helper"')
    assert commands[0][-2] == '=identifier "com.ai-sub-switch.helper"'
