from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_sub_switch.contracts import Binding, Candidate, RecoveryIntent
from ai_sub_switch.domain import Account, BlockedTurn, ModelChoice, RecoveryKey
from ai_sub_switch.native_helper import NativeHandoff, decode_response
from ai_sub_switch.probe import Probe

PROBES = {
    "detect": Probe(True),
    "retry": Probe(True),
    "handoff_codex": Probe(True),
    "handoff_claude": Probe(True),
}

NOW = datetime.now(UTC)
WORKSPACE = "11111111-1111-4111-8111-111111111111"
SOURCE = "22222222-2222-4222-8222-222222222222"
TURN = "33333333-3333-4333-8333-333333333333"
DESTINATION = "44444444-4444-4444-8444-444444444444"
BLOCKED = BlockedTurn(
    WORKSPACE,
    SOURCE,
    TURN,
    "failure",
    "claude",
    ModelChoice("claude", "sonnet", "high"),
    NOW,
    None,
)
TARGET = Candidate(
    Account("codex", "Codex", "codex", "fixture@example.invalid", True),
    ModelChoice("codex", "gpt-6.2-sol", "high"),
    Binding("codex", "codex", "scope", Path("/codex"), "/profile", NOW),
    "continue_new_chat",
)
KEY = RecoveryKey("conductor", WORKSPACE, SOURCE, TURN)
INTENT = RecoveryIntent("a" * 32, KEY, KEY, TARGET)


def test_native_protocol_v2_binds_prepare_and_send_without_transcript_or_identity():
    def request(**params):
        sent.append(params)
        return {"destination": DESTINATION}

    sent = []
    handoff = NativeHandoff(SimpleNamespace(client=SimpleNamespace(request=request)))
    prepared = handoff.prepare_continuation(BLOCKED, INTENT)
    assert prepared.destination_session == DESTINATION
    witness = {
        "conductor": 11,
        "codex": 12,
        "started": 13,
        "expires": 14,
        "profile": "/profile",
        "files": [],
    }
    handoff.submit_continuation(BLOCKED, INTENT, prepared, witness)
    assert [item["phase"] for item in sent] == ["prepare", "send"]
    assert all(item["version"] == 2 and item["intent"] == INTENT.id for item in sent)
    assert sent[0]["binding"] == sent[1]["binding"]
    assert sent[1]["destination"] == DESTINATION
    assert sent[1]["witness"] == witness
    for payload in sent:
        assert "prompt" not in payload
        assert TARGET.account.backend_ref not in str(payload)


def test_native_protocol_refuses_old_or_invalid_reply():
    assert decode_response(b'{"version":2,"ok":true}', expected_version=2)["ok"]
    with pytest.raises(RuntimeError, match="Unsupported"):
        decode_response(b'{"version":1,"ok":true}', expected_version=2)


def test_conductor_never_dispatches_send_when_draft_binding_changes(
    tmp_path, monkeypatch
):
    from ai_sub_switch.adapters import conductor_retry
    from ai_sub_switch.contracts import PreparedAction

    adapter = conductor_retry.ConductorRetryAdapter(
        "conductor", tmp_path / "conductor", SimpleNamespace(), None, None, PROBES
    )
    monkeypatch.setattr(adapter, "_source", lambda _: BLOCKED)
    monkeypatch.setattr(
        conductor_retry,
        "verify_draft",
        lambda *args: SimpleNamespace(
            binding=replace(TARGET.binding, profile="/wrong")
        ),
    )
    sends = []
    adapter.handoff = SimpleNamespace(
        submit_continuation=lambda *args: sends.append(args)
    )
    prep = PreparedAction(INTENT.id, DESTINATION)
    with pytest.raises(RuntimeError, match="subscription"):
        adapter.submit(replace(INTENT, destination_session=DESTINATION), prep)
    assert not sends


def test_app_requires_saved_consent_and_an_explicit_codex_profile(
    tmp_path, monkeypatch
):
    from ai_sub_switch import app_monitor
    from ai_sub_switch.config import load_config

    exe = tmp_path / "codex"
    exe.touch()
    monkeypatch.setattr(app_monitor, "managed_binary", lambda name: exe)
    profile = tmp_path / "profile"
    profile.mkdir()
    config_path = tmp_path / "config.toml"
    config_path.write_text(f"""
schema_version = 1
handoff = true
order = ["codex"]

[[adapters]]
id = "conductor"
kind = "conductor"
database = "{tmp_path / "conductor.db"}"
codex_profile = "{profile}"

[[accounts]]
id = "codex"
provider = "codex"
backend_ref = "fixture@example.invalid"
""")
    config = load_config(config_path)
    backend = app_monitor.configured_codex(config)
    assert backend is not None and backend.profile == profile.resolve()
    assert app_monitor.configured_codex(replace(config, handoff=False)) is None
    without_profile = replace(
        config, adapters=(replace(config.adapters[0], codex_profile=None),)
    )
    assert app_monitor.configured_codex(without_profile) is None
    # Quota reading needs the Codex backend whether or not handoff is on.
    assert app_monitor.codex_backend(replace(config, handoff=False)) is not None
    assert app_monitor.codex_backend(without_profile) is None


def test_codex_probe_refuses_unsigned_executable_before_launch(tmp_path):
    from ai_sub_switch.backends.codex import BoundCodexBackend

    program = tmp_path / "codex"
    program.touch()
    queried = []

    def check(executable):
        queried.append(executable)
        raise RuntimeError("Unsigned Codex runtime")

    backend = BoundCodexBackend(
        program, tmp_path, TARGET.account, validate_executable=check
    )
    with pytest.raises(RuntimeError, match="Unsigned"):
        backend.active(backend.binding().scope_id)
    assert queried == [program.resolve()]


def test_reconcile_retains_created_draft_for_attention_without_restarting(tmp_path):
    from ai_sub_switch.adapters.conductor_retry import ConductorRetryAdapter
    from ai_sub_switch.queue import Queue

    with Queue(tmp_path / "state") as queue:
        queue.add(BLOCKED)
        intent = queue.create_intent(BLOCKED, TARGET)
        adapter = ConductorRetryAdapter(
            "conductor",
            tmp_path / "local.sqlite",
            SimpleNamespace(),
            None,
            queue,
            PROBES,
        )
        adapter.handoff = SimpleNamespace(
            continuation_state=lambda _: ("prepared", DESTINATION)
        )
        assert adapter.reconcile(intent) is None
        assert not queue.has_uncertain()
        assert not queue.pending()
        state, destination, detail = queue.db.execute(
            "SELECT state,prepared_destination,detail FROM recovery"
        ).fetchone()
        assert (state, destination) == ("attention", DESTINATION)
        assert detail == "Inspect the prepared draft. The helper did not authorize Send"


CLAUDE_TURN_SOURCE = BlockedTurn(
    WORKSPACE,
    SOURCE,
    TURN,
    "fail",
    "codex",
    ModelChoice("codex", "gpt-6.2-sol", "high"),
    NOW,
    None,
)
CLAUDE_TARGET = Candidate(
    Account("c1", "Mine", "claude", "me@example.invalid", True),
    ModelChoice("claude", "opus-5-5-1m", "high"),
    Binding("claude", "c1", "claude:default", Path("/claude"), "default", NOW),
    "continue_new_chat",
)


def recording_handoff():
    sent = []

    def request(**fields):
        sent.append(fields)
        return {"destination": DESTINATION}

    return NativeHandoff(SimpleNamespace(client=SimpleNamespace(request=request))), sent


def test_claude_destination_sends_harnesses_and_no_witness(tmp_path):
    from ai_sub_switch.queue import Queue

    with Queue(tmp_path / "q.db") as queue:
        queue.add(CLAUDE_TURN_SOURCE)
        intent = queue.create_intent(CLAUDE_TURN_SOURCE, CLAUDE_TARGET)
    handoff, sent = recording_handoff()
    prepared = handoff.prepare_continuation(CLAUDE_TURN_SOURCE, intent)
    handoff.submit_continuation(CLAUDE_TURN_SOURCE, intent, prepared, None)
    assert sent[0]["source_harness"] == "codex"
    assert sent[0]["target_harness"] == "claude"
    assert sent[1]["source_harness"] == "codex"
    assert sent[1]["target_harness"] == "claude"
    assert sent[1]["destination"] == DESTINATION
    assert "witness" not in sent[1]


def test_codex_destination_sends_harnesses_and_requires_a_witness():
    handoff, sent = recording_handoff()
    prepared = handoff.prepare_continuation(BLOCKED, INTENT)
    assert sent[0]["source_harness"] == "claude"
    assert sent[0]["target_harness"] == "codex"
    with pytest.raises(ValueError, match="witness"):
        handoff.submit_continuation(BLOCKED, INTENT, prepared, None)
    assert len(sent) == 1


def test_claude_destination_refuses_a_witness():
    intent = replace(INTENT, candidate=CLAUDE_TARGET)
    handoff, sent = recording_handoff()
    prepared = handoff.prepare_continuation(CLAUDE_TURN_SOURCE, intent)
    with pytest.raises(ValueError, match="witness"):
        handoff.submit_continuation(CLAUDE_TURN_SOURCE, intent, prepared, {"x": 1})
    assert len(sent) == 1


def test_continuation_refuses_a_same_provider_target():
    handoff, sent = recording_handoff()
    intent = replace(INTENT, candidate=CLAUDE_TARGET)
    with pytest.raises(ValueError, match="Invalid continuation"):
        handoff.prepare_continuation(BLOCKED, intent)
    gemini = replace(
        INTENT,
        candidate=replace(TARGET, model=ModelChoice("gemini", "g", "high")),
    )
    with pytest.raises(ValueError, match="Invalid continuation"):
        handoff.prepare_continuation(BLOCKED, gemini)
    assert not sent
