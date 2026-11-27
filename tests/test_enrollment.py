import pytest

from ai_sub_switch.domain import Account
from ai_sub_switch.operations import OperationGate


def test_enrollment_refuses_identity_changed_since_preview(tmp_path):
    from ai_sub_switch.enrollment import Identity, IdentityChanged, confirm_enrollment

    old = Identity("first@example.invalid", "org", "one")
    current = Identity("second@example.invalid", "org", "two")
    with pytest.raises(IdentityChanged):
        confirm_enrollment(
            tmp_path / "config.toml",
            OperationGate(tmp_path / "live.lock"),
            old.fingerprint,
            "Work",
            True,
            read_identity=lambda: current,
            capture=lambda *_: pytest.fail("capture called after identity changed"),
            enrolled=lambda: (),
        )
    assert not (tmp_path / "config.toml").exists()


def test_enrollment_confirms_current_identity_and_imports_only_that_account(tmp_path):
    from ai_sub_switch.config import load_config
    from ai_sub_switch.enrollment import Identity, confirm_enrollment

    identity = Identity("first@example.invalid", "org", "one")
    account = Account("first", "Work", "claude", identity.email, True, "org")
    unrelated = Account(
        "second", "Personal", "claude", "other@example.invalid", True, "org"
    )
    calls = []
    path = tmp_path / "config.toml"
    confirm_enrollment(
        path,
        OperationGate(tmp_path / "live.lock"),
        identity.fingerprint,
        "Work",
        True,
        read_identity=lambda: identity,
        capture=lambda who, label: calls.append((who, label)),
        enrolled=lambda: (account, unrelated),
    )
    assert calls == [(identity, "Work")]
    assert load_config(path).accounts == (account,)
    assert not (tmp_path / "enrollment.pending").exists()


def test_failed_credential_capture_leaves_durable_attention(tmp_path):
    from ai_sub_switch.enrollment import (
        EnrollmentUncertain,
        Identity,
        confirm_enrollment,
    )

    identity = Identity("first@example.invalid", "org", "one")
    gate = OperationGate(tmp_path / "live.lock")

    def fail(*_):
        raise OSError("private backend failure")

    with pytest.raises(EnrollmentUncertain):
        confirm_enrollment(
            tmp_path / "config.toml",
            gate,
            identity.fingerprint,
            "Work",
            True,
            read_identity=lambda: identity,
            capture=fail,
            enrolled=lambda: (),
        )
    assert (tmp_path / "enrollment.pending").exists()
    with pytest.raises(EnrollmentUncertain):
        confirm_enrollment(
            tmp_path / "config.toml",
            gate,
            identity.fingerprint,
            "Work",
            True,
            read_identity=lambda: identity,
            capture=lambda *_: pytest.fail("replayed"),
            enrolled=lambda: (),
        )
