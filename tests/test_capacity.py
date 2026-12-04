import json
from types import SimpleNamespace

import pytest

from ai_sub_switch.backends.claude import Cswap
from ai_sub_switch.domain import Account


def usage(monkeypatch, age, pct=0):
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
    account = Account("a", "A", "claude", "a@test", True)
    return Cswap("/bundled/cswap").usage((account,))["a"]


def test_cached_reading_within_five_minutes_is_trusted(monkeypatch):
    reading = usage(monkeypatch, 85)
    assert reading.state == "ready"
    assert reading.five_hour_pct == 0


def test_full_window_is_exhausted(monkeypatch):
    assert usage(monkeypatch, 30, pct=100).state == "exhausted"


@pytest.mark.parametrize("age", [301, -1, None])
def test_untrusted_capacity_is_unknown(monkeypatch, age):
    assert usage(monkeypatch, age).state == "unknown"
