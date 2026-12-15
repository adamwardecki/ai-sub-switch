from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from conductor_db import add_chat, add_user_turn, make_db

from ai_sub_switch.adapters.conductor_retry import ConductorRetryAdapter
from ai_sub_switch.contracts import Binding, Candidate, PreparedAction, RecoveryIntent
from ai_sub_switch.domain import Account, BlockedTurn, ModelChoice, RecoveryKey
from ai_sub_switch.probe import Probe

NOW = datetime(2026, 12, 15, tzinfo=UTC)
CLAUDE = Account("c1", "Mine", "claude", "me@example.invalid", True)
CODEX_TURN = BlockedTurn(
    "ws",
    "cx",
    "t1",
    "fail",
    "codex",
    ModelChoice("codex", "gpt-6.2-sol", "high"),
    NOW,
    None,
)
PROBES = {
    "detect": Probe(True),
    "retry": Probe(True),
    "handoff_codex": Probe(True),
    "handoff_claude": Probe(True),
}
MODEL = ModelChoice("claude", "opus-5-5-1m", "high")
BINDING = Binding("claude", "c1", "claude:default", Path("/claude"), "default", NOW)
CANDIDATE = Candidate(CLAUDE, MODEL, BINDING, "continue_new_chat")
KEY = RecoveryKey("conductor", "ws", "cx", "t1")
INTENT = RecoveryIntent("b" * 32, KEY, KEY, CANDIDATE, None, "dest")


class Desktop:
    def status(self):
        return {"continuation_protocol": 2}


def adapter(tmp_path, probes=PROBES):
    path = tmp_path / "conductor.db"
    if not path.exists():
        make_db(path)
    host = ConductorRetryAdapter("conductor", path, Desktop(), None, None, dict(probes))
    host.observer.path = (tmp_path / "conductor.db").resolve()
    return host, path


def test_codex_source_can_hand_off_when_the_claude_side_is_on(tmp_path, monkeypatch):
    from ai_sub_switch.adapters import conductor_retry

    monkeypatch.setattr(conductor_retry, "DATA", tmp_path)
    host, _ = adapter(tmp_path)
    assert host.capabilities(CODEX_TURN).transcript_handoff is True
    assert host.capabilities(CODEX_TURN).same_chat_retry is False
    off = {**PROBES, "handoff_claude": Probe(False, "off")}
    host, _ = adapter(tmp_path, off)
    assert host.capabilities(CODEX_TURN).transcript_handoff is False


def test_a_missing_handoff_probe_turns_handoff_off(tmp_path, monkeypatch):
    from ai_sub_switch.adapters import conductor_retry

    monkeypatch.setattr(conductor_retry, "DATA", tmp_path)
    host, _ = adapter(tmp_path, {"detect": Probe(True), "retry": Probe(True)})
    assert host.capabilities(CODEX_TURN).transcript_handoff is False


def test_supports_only_selectable_claude_models_at_default_effort(
    monkeypatch, tmp_path
):
    from ai_sub_switch.adapters import conductor_retry

    monkeypatch.setattr(conductor_retry, "managed_version", lambda name: "2.1.332")
    host, _ = adapter(tmp_path)
    good = CANDIDATE
    assert host.supports(CODEX_TURN, good)
    low = ModelChoice("claude", "opus-5-5-1m", "low")
    assert not host.supports(CODEX_TURN, replace(good, model=low))
    old = ModelChoice("claude", "opus-4-8", "high")
    assert not host.supports(CODEX_TURN, replace(good, model=old))
    same = ModelChoice("codex", "gpt-6.2-sol", "high")
    assert not host.supports(CODEX_TURN, replace(good, model=same))
    other = ModelChoice("gemini", "opus-5-5-1m", "high")
    assert not host.supports(CODEX_TURN, replace(good, model=other))


@pytest.mark.parametrize("error", [OSError, ValueError, RuntimeError])
def test_supports_refuses_when_the_claude_version_is_unknown(
    error, monkeypatch, tmp_path
):
    from ai_sub_switch.adapters import conductor_retry

    def broken(name):
        raise error("no managed claude")

    monkeypatch.setattr(conductor_retry, "managed_version", broken)
    host, _ = adapter(tmp_path)
    assert not host.supports(CODEX_TURN, CANDIDATE)


def test_claude_draft_must_be_empty_local_and_on_the_mapped_model(tmp_path):
    host, path = adapter(tmp_path)
    add_chat(
        path,
        "dest",
        agent="claude",
        model="opus-5-5-1m",
        claude_effort="high",
        codex_effort="low",
    )
    assert host.observer.claude_draft("ws", "dest", MODEL)
    assert not host.observer.claude_draft(
        "ws", "dest", ModelChoice("claude", "opus-5-5-1m", "low")
    )
    assert not host.observer.claude_draft(
        "ws", "dest", ModelChoice("claude", "sonnet", "high")
    )
    assert not host.observer.claude_draft("other", "dest", MODEL)
    add_user_turn(path, "dest", "t9")
    assert not host.observer.claude_draft("ws", "dest", MODEL)


def test_claude_draft_refuses_a_codex_chat(tmp_path):
    host, path = adapter(tmp_path)
    add_chat(path, "dest", agent="codex", model="opus-5-5-1m", claude_effort="high")
    assert not host.observer.claude_draft("ws", "dest", MODEL)


def submit_host(tmp_path, monkeypatch, *, active="c1", binding=BINDING, login=None):
    from ai_sub_switch.adapters import conductor_retry

    host, path = adapter(tmp_path)
    add_chat(
        path,
        "dest",
        agent="claude",
        model="opus-5-5-1m",
        claude_effort="high",
        codex_effort="low",
    )
    host.backend = SimpleNamespace(
        scope="claude:default",
        active=lambda scope: active if scope == "claude:default" else None,
        binding=lambda account: binding,
    )
    host.queue = SimpleNamespace(get=lambda key: None)
    checked = []

    def verify(account):
        checked.append(account)
        if login is not None:
            raise login

    monkeypatch.setattr(conductor_retry, "verify_default_claude_login", verify)
    monkeypatch.setattr(host, "_source", lambda _: CODEX_TURN)
    sends = []
    host.handoff = SimpleNamespace(submit_continuation=lambda *args: sends.append(args))
    return host, path, sends, checked


def test_submit_to_claude_sends_without_a_witness_after_every_check(
    tmp_path, monkeypatch
):
    host, _, sends, checked = submit_host(tmp_path, monkeypatch)
    prepared = PreparedAction(INTENT.id, "dest")
    host.submit(INTENT, prepared)
    assert checked == [CLAUDE]
    assert sends == [(CODEX_TURN, INTENT, prepared, None)]


def test_submit_to_claude_refuses_a_draft_that_is_no_longer_empty(
    tmp_path, monkeypatch
):
    host, path, sends, _ = submit_host(tmp_path, monkeypatch)
    add_user_turn(path, "dest", "t9")
    with pytest.raises(RuntimeError, match="subscription"):
        host.submit(INTENT, PreparedAction(INTENT.id, "dest"))
    assert not sends


def test_submit_to_claude_refuses_a_draft_on_another_effort(tmp_path, monkeypatch):
    host, _, sends, _ = submit_host(tmp_path, monkeypatch)
    model = ModelChoice("claude", "opus-5-5-1m", "low")
    intent = replace(INTENT, candidate=replace(CANDIDATE, model=model))
    with pytest.raises(RuntimeError, match="subscription"):
        host.submit(intent, PreparedAction(INTENT.id, "dest"))
    assert not sends


def test_submit_to_claude_refuses_when_another_login_is_active(tmp_path, monkeypatch):
    host, _, sends, checked = submit_host(tmp_path, monkeypatch, active="c2")
    with pytest.raises(RuntimeError, match="subscription"):
        host.submit(INTENT, PreparedAction(INTENT.id, "dest"))
    assert not sends and not checked


def test_submit_to_claude_refuses_a_changed_binding(tmp_path, monkeypatch):
    changed = replace(BINDING, profile="/elsewhere")
    host, _, sends, checked = submit_host(tmp_path, monkeypatch, binding=changed)
    with pytest.raises(RuntimeError, match="subscription"):
        host.submit(INTENT, PreparedAction(INTENT.id, "dest"))
    assert not sends and not checked


def test_submit_to_claude_refuses_when_claude_does_not_confirm_the_login(
    tmp_path, monkeypatch
):
    host, _, sends, _ = submit_host(
        tmp_path, monkeypatch, login=ValueError("Claude did not confirm")
    )
    with pytest.raises(ValueError, match="confirm"):
        host.submit(INTENT, PreparedAction(INTENT.id, "dest"))
    assert not sends


def test_submit_refuses_an_unknown_destination_provider(tmp_path, monkeypatch):
    host, _, sends, _ = submit_host(tmp_path, monkeypatch)
    model = ModelChoice("gemini", "opus-5-5-1m", "high")
    intent = replace(INTENT, candidate=replace(CANDIDATE, model=model))
    with pytest.raises(RuntimeError):
        host.submit(intent, PreparedAction(INTENT.id, "dest"))
    assert not sends
