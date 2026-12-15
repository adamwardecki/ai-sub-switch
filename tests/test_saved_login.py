"""A spent saved login is told apart from a Claude Code login that needs /login."""

import json
import time
from types import SimpleNamespace

import pytest
from claude_swap import oauth
from claude_swap.usage_store import UsageEntry

from ai_sub_switch.backends.claude import SAVED_LOGIN_STALE, Cswap
from ai_sub_switch.domain import Account
from ai_sub_switch.enrollment import (
    Identity,
    LoginMismatch,
    LoginRequired,
    repair_enrollment,
)
from ai_sub_switch.operations import OperationGate

EMAIL, ORG = "a@test", "org-a"
ACCOUNT = Account("a", "A", "claude", EMAIL, True, ORG)


def credential(refresh, lapses_in=86400):
    return json.dumps(
        {
            "claudeAiOauth": {
                "accessToken": "access",
                "refreshToken": refresh,
                "expiresAt": int((time.time() + 3600) * 1000),
                "refreshTokenExpiresAt": int((time.time() + lapses_in) * 1000),
            }
        }
    )


def quarantined_row(active=True):
    return {
        "number": 2,
        "email": EMAIL,
        "organizationUuid": ORG,
        "active": active,
        "usageStatus": "relogin_required",
    }


def fake_switcher(monkeypatch, live, struck, identity=(EMAIL, ORG, "uuid")):
    entry = UsageEntry(
        auth_dead_strikes=1, struck_fingerprint=oauth.credential_fingerprint(struck)
    )

    class Switcher:
        def __init__(self, **_):
            self._usage_store = SimpleNamespace(
                entries=lambda identities: {
                    slot: entry
                    for slot, who in identities.items()
                    if who == (EMAIL, ORG)
                }
            )

        def _get_current_identity_triple(self):
            return identity

        def _read_credentials(self):
            return live

        def _get_sequence_data(self):
            return {"accounts": {"2": {"email": EMAIL, "organizationUuid": ORG}}}

        _find_account_slot = staticmethod(
            lambda data, email, org: next(
                (
                    n
                    for n, a in data["accounts"].items()
                    if (a["email"], a["organizationUuid"]) == (email, org)
                ),
                None,
            )
        )

    monkeypatch.setattr("claude_swap.switcher.ClaudeAccountSwitcher", Switcher)


def read(monkeypatch, row):
    monkeypatch.setattr(
        Cswap,
        "_command",
        lambda self, *_: {"schemaVersion": 1, "accounts": [row]},
    )
    return Cswap("/bundled/cswap", bundled=True).usage((ACCOUNT,))["a"]


def test_active_login_newer_than_the_strike_is_only_a_stale_saved_copy(monkeypatch):
    fake_switcher(monkeypatch, live=credential("rotated"), struck=credential("spent"))
    reading = read(monkeypatch, quarantined_row())
    assert (reading.state, reading.reason) == ("unknown", SAVED_LOGIN_STALE)
    assert reading.five_hour_pct is None


@pytest.mark.parametrize(
    "case",
    [
        "same generation",
        "inactive slot",
        "other login",
        "login lapsed",
        "unbundled",
        "unreadable",
    ],
)
def test_any_doubt_keeps_sign_in_required(monkeypatch, case):
    live = credential("lapsed", -60) if case == "login lapsed" else credential("new")
    struck = credential("new") if case == "same generation" else credential("spent")
    identity = ("b@test", ORG, "uuid") if case == "other login" else (EMAIL, ORG, "u")
    fake_switcher(monkeypatch, live, struck, identity)
    if case == "unreadable":
        monkeypatch.setattr(
            "claude_swap.switcher.ClaudeAccountSwitcher",
            lambda **_: (_ for _ in ()).throw(OSError("keychain")),
        )
    monkeypatch.setattr(
        Cswap,
        "_command",
        lambda self, *_: {
            "schemaVersion": 1,
            "accounts": [quarantined_row(active=case != "inactive slot")],
        },
    )
    backend = Cswap("/elsewhere/cswap", bundled=case != "unbundled")
    reading = backend.usage((ACCOUNT,))["a"]
    assert (reading.state, reading.reason) == ("reauth", "relogin_required")


def repair(tmp_path, identity, enrolled=(ACCOUNT,), verdict="outlived"):
    calls = []
    repair_enrollment(
        OperationGate(tmp_path / "live.lock"),
        ACCOUNT,
        identity.fingerprint,
        read_identity=lambda: identity,
        capture=lambda who, label: calls.append((who, label)),
        enrolled=lambda: enrolled,
        verdict=lambda *_: verdict,
    )
    return calls


def test_repair_resaves_the_current_login_and_keeps_the_alias(tmp_path):
    identity = Identity(EMAIL, ORG, "uuid")
    assert repair(tmp_path, identity) == [(identity, None)]
    assert not (tmp_path / "enrollment.pending").exists()


@pytest.mark.parametrize("verdict", ["healthy", "unknown"])
def test_repair_of_an_unstruck_slot_is_a_plain_resave(tmp_path, verdict):
    identity = Identity(EMAIL, ORG, "uuid")
    assert repair(tmp_path, identity, verdict=verdict) == [(identity, None)]


def test_repair_refuses_to_lift_the_quarantine_on_a_dead_login(tmp_path):
    with pytest.raises(LoginRequired):
        repair(tmp_path, Identity(EMAIL, ORG, "uuid"), verdict="dead")
    assert not (tmp_path / "enrollment.pending").exists()


def test_repair_refuses_a_different_claude_code_login(tmp_path):
    with pytest.raises(LoginMismatch):
        repair(tmp_path, Identity("b@test", ORG, "uuid"))
    with pytest.raises(LoginMismatch):
        repair(tmp_path, Identity(EMAIL, "org-b", "uuid"))


def test_repair_refuses_a_login_that_was_never_enrolled(tmp_path):
    with pytest.raises(ValueError, match="not enrolled"):
        repair(tmp_path, Identity(EMAIL, ORG, "uuid"), enrolled=())


def test_quota_read_reports_login_health(tmp_path, monkeypatch):
    from io import BytesIO

    from ai_sub_switch import app_api
    from ai_sub_switch.domain import Availability

    config = tmp_path / "config"
    config.write_text("""
schema_version = 1
order = ["a", "b", "c"]
[[accounts]]
id = "a"
label = "A"
provider = "claude"
backend_ref = "a@test"
[[accounts]]
id = "b"
label = "B"
provider = "claude"
backend_ref = "b@test"
[[accounts]]
id = "c"
label = "C"
provider = "claude"
backend_ref = "c@test"
""")
    readings = {
        "a": Availability("a", "unknown", None, None, SAVED_LOGIN_STALE),
        "b": Availability("b", "reauth", None, None, "relogin_required"),
        "c": Availability("c", "ready", None, None, "ok", 1, 2),
    }
    monkeypatch.setattr(
        app_api,
        "_claude_backend",
        lambda: SimpleNamespace(usage_many=lambda _: dict(readings)),
    )
    frame = json.dumps(
        {"id": "q", "version": 1, "command": "quota.read", "args": {}}
    ).encode()
    output = BytesIO()
    app_api.serve(BytesIO(frame + b"\n"), output, config, tmp_path / "state")
    rows = json.loads(output.getvalue())["data"]["accounts"]
    assert [(r["id"], r["state"], r["login"]) for r in rows] == [
        ("a", "unknown", "stale"),
        ("b", "reauth", "required"),
        ("c", "ready", "ok"),
    ]


def test_repair_command_maps_a_mismatched_login(tmp_path, monkeypatch):
    from io import BytesIO

    from ai_sub_switch import app_api

    config = tmp_path / "config"
    config.write_text("""
schema_version = 1
order = ["a"]
[[accounts]]
id = "a"
label = "A"
provider = "claude"
backend_ref = "a@test"
organization_id = "org-a"
""")
    other = Identity("b@test", ORG, "uuid")
    monkeypatch.setattr(
        app_api,
        "repair_enrollment",
        lambda *a, **kw: repair_enrollment(*a, **kw, read_identity=lambda: other),
    )
    frame = json.dumps(
        {
            "id": "r",
            "version": 1,
            "command": "accounts.repair",
            "args": {"account_id": "a", "fingerprint": other.fingerprint},
        }
    ).encode()
    output = BytesIO()
    app_api.serve(BytesIO(frame + b"\n"), output, config, tmp_path / "state")
    assert json.loads(output.getvalue())["error"]["code"] == "login_mismatch"
