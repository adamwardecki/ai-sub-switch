from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from conductor_db import add_agent_event, add_chat, add_user_turn, make_db
from test_capability_selection import ALTERNATE, SOURCE
from test_capability_selection import DESTINATION as CODEX_ACCOUNT
from test_capability_selection import NOW as TICK
from test_capability_selection import config as selection_config

from ai_sub_switch.adapters.conductor import continuation_prompt
from ai_sub_switch.adapters.conductor_retry import ConductorRetryAdapter
from ai_sub_switch.contracts import (
    Binding,
    Candidate,
    HostWaiting,
    PreparedAction,
    RecoveryIntent,
)
from ai_sub_switch.coordinator import tick_hosts
from ai_sub_switch.domain import (
    Account,
    Availability,
    BlockedTurn,
    ModelChoice,
    ModelMapping,
    RecoveryKey,
)
from ai_sub_switch.operations import OperationGate
from ai_sub_switch.probe import Probe
from ai_sub_switch.queue import Queue, decode_candidate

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
CODEX_LIMIT = {
    "event": {
        "type": "turn.failed",
        "error": {
            "message": "You've hit your usage limit.",
            "codexErrorInfo": "usageLimitExceeded",
        },
    }
}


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


def test_submit_to_claude_waits_when_paused_after_the_checks(tmp_path, monkeypatch):
    host, _, sends, checked = submit_host(tmp_path, monkeypatch)
    host.queue = SimpleNamespace(get=lambda key: "1" if key == "paused" else None)
    with pytest.raises(HostWaiting, match="paused"):
        host.submit(INTENT, PreparedAction(INTENT.id, "dest"))
    assert checked == [CLAUDE]
    assert not sends


class ClaudeLogin:
    """The shared Claude login: SOURCE is active and exhausted, ALTERNATE ready."""

    scope = "claude:default"

    def __init__(self, steps):
        self.steps = steps
        self.current = SOURCE.id

    def active(self, scope):
        return self.current if scope == self.scope else None

    def can_activate(self, account):
        return account.provider == "claude"

    def activate(self, account, binding):
        self.steps.append(("activate", account.id))
        self.current = account.id

    def binding(self, account):
        return Binding(
            "claude", account.id, self.scope, Path("/claude"), "default", TICK
        )

    def usage(self, account, binding):
        state = "exhausted" if account.id == SOURCE.id else "ready"
        return Availability(account.id, state, None, TICK, "")

    def fresh_for(self, account):
        return timedelta(minutes=5)


class CodexLogin:
    def usage(self, account, binding):
        return Availability(account.id, "exhausted", None, TICK, "")


class FrontDesktop(Desktop):
    def front(self):
        return 1


class Helper:
    """The signed helper: creates the Claude draft, then sends the transcript."""

    def __init__(self, path, steps, login):
        self.path, self.steps, self.login = path, steps, login

    def prepare_continuation(self, turn, intent):
        self.steps.append(("prepare", self.login.current))
        add_chat(
            self.path,
            "dest",
            agent="claude",
            model="opus-5-5-1m",
            claude_effort="high",
            codex_effort="low",
        )
        return PreparedAction(intent.id, "dest")

    def submit_continuation(self, turn, intent, prepared, witness):
        self.steps.append(("send", witness))
        message = (
            "@⟦Transcript⟧(.context%2Fattachments%2Ff1xtur%2F"
            f"session-transcript-{turn.session_id}.md) "
            + continuation_prompt(intent.id)
        )
        add_user_turn(self.path, "dest", "dest-turn", message=message)


def codex_handoff(tmp_path, monkeypatch):
    from ai_sub_switch.adapters import conductor_retry

    monkeypatch.setattr(conductor_retry, "DATA", tmp_path)
    monkeypatch.setattr(conductor_retry, "managed_version", lambda name: "2.1.332")
    steps = []
    monkeypatch.setattr(
        conductor_retry,
        "verify_default_claude_login",
        lambda account: steps.append(("login", account.id)),
    )
    stamp = TICK.isoformat()
    path = make_db(tmp_path / "conductor.db")
    add_chat(path, "cx", agent="codex", model="gpt-6.2-sol", codex_effort="high")
    add_user_turn(path, "cx", "t1", received_at=stamp)
    add_agent_event(path, "cx", "t1", CODEX_LIMIT, event_id="limit", received_at=stamp)
    login = ClaudeLogin(steps)
    host = ConductorRetryAdapter(
        "conductor", path, FrontDesktop(), login, None, dict(PROBES)
    )
    host.codex = SimpleNamespace(account=CODEX_ACCOUNT)  # the Codex source login
    host.handoff = Helper(path, steps, login)
    to_claude = ModelMapping("codex", "*", "claude", None, MODEL)
    cfg = replace(selection_config(), mappings=(to_claude,), handoff=True)

    def tick():
        with Queue(tmp_path / "state") as queue:
            host.queue = queue  # the adapter shares the coordinator's queue
            gate = OperationGate(tmp_path / "lock", queue.has_uncertain)
            providers = {"claude": login, "codex": CodexLogin()}
            return tick_hosts([host], providers, cfg, queue, gate, TICK)

    return path, steps, tick


def test_coordinator_hands_a_codex_chat_to_an_inactive_claude_account(
    tmp_path, monkeypatch
):
    """tick_hosts end to end with the real adapter and Conductor database:
    busy gate, prepare, switch login, record it, binding check, record the
    submission, Send without a witness, then the receipt."""
    _, steps, tick = codex_handoff(tmp_path, monkeypatch)
    assert tick() == {"conductor": "Recovery recorded by host"}
    assert steps == [
        ("prepare", SOURCE.id),
        ("activate", ALTERNATE.id),
        ("login", ALTERNATE.id),
        ("send", None),
    ]
    with Queue(tmp_path / "state") as queue:
        assert queue.get("active") == ALTERNATE.id
        assert queue.get("account_since") == TICK.isoformat()
        assert not queue.has_uncertain()
        state, destination, submitted, candidate = queue.db.execute(
            "SELECT state, prepared_destination, submitted_at, candidate FROM recovery"
        ).fetchone()
        assert (state, destination, submitted) == ("verified", "dest", TICK.isoformat())
        assert decode_candidate(candidate).account == ALTERNATE


def test_coordinator_waits_while_a_claude_chat_is_working(tmp_path, monkeypatch):
    path, steps, tick = codex_handoff(tmp_path, monkeypatch)
    add_chat(path, "busy", agent="claude", status="working")
    assert tick() == {"conductor": "Waiting for shared login to be idle"}
    assert steps == []
    with Queue(tmp_path / "state") as queue:
        assert queue.db.execute("SELECT state FROM recovery").fetchone() == ("pending",)
