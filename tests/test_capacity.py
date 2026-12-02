import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_sub_switch.domain import Account, BlockedTurn, Config, ModelChoice
from ai_sub_switch.providers import Cswap
from ai_sub_switch.rules import select_target


def capacity(monkeypatch, age, pct=0):
    row = {
        "email": "a@test",
        "usageStatus": "ok",
        "usageAgeSeconds": age,
        "usage": {"fiveHour": {"pct": pct}, "sevenDay": {"pct": 44}},
    }
    monkeypatch.setattr(
        "ai_sub_switch.backends.claude.subprocess.run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0, stdout=json.dumps({"schemaVersion": 1, "accounts": [row]})
        ),
    )
    a = Account("a", "A", "claude", "a@test", True)
    b = Account("b", "B", "claude", "b@test", True)
    return (a, b), Cswap("/bundled/cswap").usage((a, b))


def turn(account):
    return BlockedTurn(
        "w",
        "s",
        "t",
        "e",
        account,
        ModelChoice("claude", "sonnet", "high"),
        datetime.now(UTC),
        None,
    )


def test_backend_cached_alternate_is_available_for_rotation(monkeypatch):
    accounts, usage = capacity(monkeypatch, 85)
    selection = select_target(
        turn("b"),
        Config(accounts, ("a", "b"), (), Path("unused")),
        usage,
        datetime.now(UTC),
    )
    assert usage["a"].state == "ready"
    assert selection.account_id == "a"


def test_cached_reading_does_not_erase_a_newer_quota_failure(monkeypatch):
    failed = turn("a")
    accounts, usage = capacity(monkeypatch, 30)
    assert usage["a"].observed_at < failed.observed_at - timedelta(seconds=29)
    selection = select_target(
        failed,
        Config(accounts, ("a", "b"), (), Path("unused")),
        usage,
        datetime.now(UTC),
    )
    assert selection.kind == "wait"
    assert selection.account_id is None


@pytest.mark.parametrize("age", [301, -1, None])
def test_untrusted_capacity_is_not_used(monkeypatch, age):
    accounts, usage = capacity(monkeypatch, age)
    selection = select_target(
        turn("b"),
        Config(accounts, ("a", "b"), (), Path("unused")),
        usage,
        datetime.now(UTC),
    )
    assert usage["a"].state == "unknown"
    assert selection.kind == "wait"


def test_stale_reading_keeps_last_percentages_but_cannot_drive_recovery(monkeypatch):
    accounts, usage = capacity(monkeypatch, 420, pct=44)
    assert (usage["a"].state, usage["a"].five_hour_pct, usage["a"].seven_day_pct) == (
        "unknown",
        44,
        44,
    )
    selection = select_target(
        turn("b"),
        Config(accounts, ("a", "b"), (), Path("unused")),
        usage,
        datetime.now(UTC),
    )
    assert selection.account_id != "a"
