import json
import sqlite3

from ai_sub_switch.probe import Probe, probe_detect, probe_retry, probe_switch

SCHEMA = """
CREATE TABLE workspaces(local_id, state, workspace_path, hosting_server_url);
CREATE TABLE sessions(id, workspace_id, agent_type, status, is_hidden, closed_at,
    model, claude_effort_level, codex_thinking_level, title);
CREATE TABLE session_events(session_id, event_id, event_type, content,
    received_at, reverted_at, session_index);
"""


def database(tmp_path, schema=SCHEMA, events=()):
    path = tmp_path / "conductor.db"
    with sqlite3.connect(path) as db:
        db.executescript(schema)
        for content in events:
            db.execute(
                "INSERT INTO session_events VALUES('s','e','agent',?,'',NULL,0)",
                (content,),
            )
    return path


def test_detect_accepts_the_expected_schema_and_events(tmp_path):
    event = json.dumps({"turnId": "t", "rawPayload": {"type": "assistant"}})
    path = database(tmp_path, events=[event])
    user = json.dumps({"turnId": "t", "state": "sent", "message": "hi"})
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO session_events(event_type, content) VALUES('userMessage', ?)",
            (user,),
        )
    assert probe_detect(path) == Probe(True)


def test_detect_reports_a_missing_column(tmp_path):
    path = database(tmp_path, SCHEMA.replace(" claude_effort_level", " other"))
    result = probe_detect(path)
    assert not result.ok
    assert "sessions.claude_effort_level" in result.reason


def test_detect_reports_changed_event_payloads(tmp_path):
    result = probe_detect(database(tmp_path, events=[json.dumps({"turnId": "t"})]))
    assert not result.ok
    assert "chat events" in result.reason


def test_detect_reports_a_missing_database(tmp_path):
    assert not probe_detect(tmp_path / "missing.db").ok


def test_switch_needs_the_default_profile_and_an_enrolled_login(monkeypatch):
    accounts = ("a",)
    assert probe_switch(accounts, {"email": "a@x"}) == Probe(True)
    assert not probe_switch((), {"email": "a@x"}).ok
    assert not probe_switch(accounts, {}).ok
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/elsewhere")
    assert "default Claude profile" in probe_switch(accounts, {"email": "a@x"}).reason


def test_retry_needs_detect_signed_binaries_and_a_trusted_helper():
    ok = Probe(True)
    signed = lambda: None

    def unsigned():
        raise ValueError("bad signature")

    assert probe_retry(ok, signed, helper=(True, True)) == ok
    assert not probe_retry(Probe(False, "x"), signed, helper=(True, True)).ok
    assert "signature" in probe_retry(ok, unsigned, helper=(True, True)).reason
    assert "helper" in probe_retry(ok, signed, helper=(False, None)).reason
    assert "Accessibility" in probe_retry(ok, signed, helper=(True, False)).reason


def test_probe_set_reruns_only_when_installed_files_change(tmp_path):
    from ai_sub_switch.probe import ProbeSet

    marker = tmp_path / "Info.plist"
    marker.write_text("1")
    runs = []

    def checks():
        runs.append(1)
        return {"detect": Probe(True)}

    probes = ProbeSet(checks, watched=lambda: (marker,))
    probes.refresh()
    probes.refresh()
    assert len(runs) == 1 and probes["detect"].ok
    marker.write_text("22")
    probes.refresh()
    assert len(runs) == 2
    assert probes["missing"] == Probe(False, "Not checked yet")


def test_codex_needs_retry_a_signed_binary_drafts_and_a_known_model(tmp_path):
    from pathlib import Path

    from ai_sub_switch.probe import probe_handoff_codex

    fixture = Path(__file__).parent / "fixtures/model-catalog-cache.json"
    drafts = tmp_path / "drafts.json"
    drafts.write_text("{}")
    ok = Probe(True)
    signed = lambda: None
    args = {"verify": signed, "drafts": drafts, "catalog": fixture}
    assert probe_handoff_codex(ok, "gpt-6.2-sol", **args) == ok
    assert not probe_handoff_codex(Probe(False, "x"), "gpt-6.2-sol", **args).ok
    assert (
        "not in Conductor's picker"
        in probe_handoff_codex(ok, "gpt-6-astra", **args).reason
    )
    assert not probe_handoff_codex(ok, None, **args).ok
    drafts.write_text("{")
    assert "drafts" in probe_handoff_codex(ok, "gpt-6.2-sol", **args).reason


def test_detect_reports_changed_user_messages(tmp_path):
    path = database(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO session_events(event_type, content) VALUES('userMessage', '{\"turnId\": 1}')"
        )
    assert probe_detect(path) == Probe(
        False, "Conductor's user messages changed format"
    )


def _fixture():
    from pathlib import Path

    return Path(__file__).parent / "fixtures/model-catalog-cache.json"


def _claude(retry, targets, version="2.1.332", *, codex=True, claude=True):
    from ai_sub_switch.probe import probe_handoff_claude

    return probe_handoff_claude(
        retry,
        targets,
        codex_ready=codex,
        claude_ready=claude,
        version=version if callable(version) else (lambda: version),
        catalog=_fixture(),
    )


def test_handoff_to_claude_needs_retry_accounts_a_catalog_config_and_targets():
    ok = Probe(True)
    assert _claude(Probe(False, "x"), {"opus-5-5-1m"}) == Probe(
        False, "Handoff to Claude needs Retry in Conductor"
    )
    assert _claude(ok, set()) == Probe(False, "Handoff to Claude is not set up")
    assert _claude(ok, {"opus-5-5-1m"}, codex=False) == Probe(
        False, "Handoff to Claude needs a Codex account"
    )
    assert _claude(ok, {"opus-5-5-1m"}, claude=False) == Probe(
        False, "Handoff to Claude needs a Claude account"
    )
    assert _claude(ok, {"opus-5-5-1m"}) == ok
    assert not _claude(ok, {"opus-4-8"}).ok
    assert not _claude(ok, {"opus-5-5-1m"}, "1.0.0").ok

    def loop():
        raise RuntimeError("Symlink loop")

    assert not _claude(ok, {"opus-5-5-1m"}, loop).ok


def test_claude_probe_version_selects_the_catalog_config():
    ok = Probe(True)
    assert _claude(ok, {"opus-5-5-1m"}, "2.1.332").ok
    assert not _claude(ok, {"opus-5-5-1m"}, "2.1.1000").ok
    assert _claude(ok, {"future"}, "2.1.1000").ok


def test_claude_probe_checks_every_target_including_wildcard_rows():
    from pathlib import Path

    from ai_sub_switch.domain import Config, ModelChoice, ModelMapping
    from ai_sub_switch.setup import claude_targets

    def rule(model):
        return ModelMapping(
            "codex", "*", "claude", None, ModelChoice("claude", model, "high")
        )

    config = Config(
        (), (), (rule("opus-5-5-1m"), rule("opus-4-8")), Path("/db"), handoff=True
    )
    targets = claude_targets(config)
    assert targets == {"opus-5-5-1m", "opus-4-8"}
    ok = Probe(True)
    assert not _claude(ok, targets).ok
    assert _claude(ok, {"opus-5-5-1m", "sonnet-5-5-1m"}).ok


def test_handoff_targets_are_empty_when_handoff_is_off():
    from pathlib import Path

    from ai_sub_switch.domain import Config, ModelChoice, ModelMapping
    from ai_sub_switch.setup import claude_targets, codex_target

    mappings = (
        ModelMapping(
            "codex", "*", "claude", None, ModelChoice("claude", "opus-5-5-1m", "high")
        ),
        ModelMapping(
            "claude", "x", "codex", None, ModelChoice("codex", "gpt-5.5", "high")
        ),
    )
    on = Config((), (), mappings, Path("/db"), handoff=True)
    off = Config((), (), mappings, Path("/db"), handoff=False)
    assert claude_targets(on) == {"opus-5-5-1m"} and codex_target(on) == "gpt-5.5"
    assert claude_targets(off) == set() and codex_target(off) is None


def test_real_doctor_probes_name_both_handoffs_with_or_without_config(tmp_path):

    from ai_sub_switch import cli
    from ai_sub_switch.domain import Config

    assert {"handoff_codex", "handoff_claude"} <= set(cli.doctor_probes(None))
    config = Config((), (), (), tmp_path / "missing.db")
    probes = cli.doctor_probes(config)
    assert {"handoff_codex", "handoff_claude"} <= set(probes)
    assert not probes["handoff_claude"].ok


def test_doctor_says_handoff_is_off_when_it_is_off(tmp_path):
    from ai_sub_switch import cli
    from ai_sub_switch.domain import Config
    from ai_sub_switch.probe import Probe

    off = Probe(False, "Handoff is off")
    probes = cli.doctor_probes(Config((), (), (), tmp_path / "x.db", handoff=False))
    assert probes["handoff_codex"] == off and probes["handoff_claude"] == off
    on = cli.doctor_probes(Config((), (), (), tmp_path / "x.db", handoff=True))
    assert off not in (on["handoff_codex"], on["handoff_claude"])
    missing = cli.doctor_probes(None)
    assert off not in (missing["handoff_codex"], missing["handoff_claude"])
