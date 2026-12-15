from types import SimpleNamespace


class _Desktop:
    def __init__(self, states):
        self.states = list(states)
        self.state = self.states.pop(0)  # the heartbeat already read this
        self.error = None

    def status(self, fresh=False):
        if fresh and self.states:
            self.state = self.states.pop(0)
        return self.state

    def unlocked(self):
        return self.state.get("session_state") == "unlocked"


def _clock():
    now = [0.0]
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    return (lambda: now[0]), sleep, slept


def _queue(pending, paused="0"):
    return SimpleNamespace(
        pending=lambda: ["turn"] * pending,
        get=lambda key: paused if key == "paused" else None,
    )


BACKGROUND = {"session_state": "unlocked", "front_conductor": False}
FRONT = {"session_state": "unlocked", "front_conductor": True}


def test_pending_recovery_wakes_as_soon_as_conductor_is_focused():
    from ai_sub_switch.app_monitor import pause_between_ticks

    clock, sleep, slept = _clock()
    desktop = _Desktop([BACKGROUND, BACKGROUND, FRONT])
    pause_between_ticks(desktop, _queue(pending=3), sleep=sleep, clock=clock)
    assert slept == [2, 2]


def test_pending_recovery_still_ticks_at_the_normal_interval():
    from ai_sub_switch.app_monitor import pause_between_ticks

    clock, sleep, slept = _clock()
    desktop = _Desktop([BACKGROUND] * 100)
    pause_between_ticks(desktop, _queue(pending=1), sleep=sleep, clock=clock)
    assert sum(slept) == 30 and set(slept) == {2}


def test_conductor_already_in_front_does_not_cause_a_hot_loop():
    from ai_sub_switch.app_monitor import pause_between_ticks

    # A turn that stays pending while Conductor is focused (no capacity, or
    # backing off) must not re-run the whole tick every two seconds.
    clock, sleep, slept = _clock()
    pause_between_ticks(
        _Desktop([FRONT] * 100), _queue(pending=1), sleep=sleep, clock=clock
    )
    assert sum(slept) == 30


def test_idle_or_paused_monitor_keeps_its_slow_cadence():
    from ai_sub_switch.app_monitor import pause_between_ticks

    for queue, state, expected in (
        (_queue(pending=0), FRONT, [30]),
        (_queue(pending=2, paused="1"), FRONT, [30]),
        (_queue(pending=0), {"session_state": "locked"}, [10]),
    ):
        clock, sleep, slept = _clock()
        pause_between_ticks(_Desktop([state]), queue, sleep=sleep, clock=clock)
        assert slept == expected
    clock, sleep, slept = _clock()
    pause_between_ticks(None, _queue(pending=2), sleep=sleep, clock=clock)
    assert slept == [30]


def test_adapter_reports_detect_probe_and_gates_retry_on_it(tmp_path):
    from ai_sub_switch.adapters.conductor_retry import ConductorRetryAdapter
    from ai_sub_switch.probe import Probe

    probes = {"detect": Probe(False, "changed"), "retry": Probe(True)}
    adapter = ConductorRetryAdapter(
        "conductor", tmp_path / "db", None, None, None, probes
    )
    status = adapter.detect()
    assert status.compatible is False and status.reason == "changed"
    turn = SimpleNamespace(source=SimpleNamespace(provider="claude"))
    probes["handoff_codex"] = Probe(False, "off")
    probes["handoff_claude"] = Probe(False, "off")
    assert adapter.capabilities(turn).same_chat_retry is True
    probes["retry"] = Probe(False, "Retry off")
    assert adapter.capabilities(turn).same_chat_retry is False


def test_live_checks_turn_retry_off_without_a_trusted_helper():
    from ai_sub_switch.app_monitor import live_checks
    from ai_sub_switch.probe import Probe, ProbeSet

    ok = Probe(True)
    probes = ProbeSet(
        lambda: {"detect": ok, "switch": ok, "retry": ok}, watched=lambda: ()
    )
    probes.refresh()
    desktop = _Desktop([BACKGROUND])
    desktop.trusted = lambda: False
    live, running, trusted = live_checks(probes, desktop)
    assert running is True and trusted is False
    assert "Accessibility" in live["retry"].reason
    assert not live["handoff_codex"].ok and not live["handoff_claude"].ok
    desktop.trusted = lambda: True
    live, _, _ = live_checks(probes, desktop)
    assert live["retry"].ok and live["switch"].ok
    assert live["handoff_codex"].reason == "Handoff to Codex is not set up"
    assert live["handoff_claude"].reason == "Handoff to Claude is not set up"
    live, running, trusted = live_checks(probes, None)
    assert running is None and live["retry"].ok


def test_watched_files_include_the_catalog(monkeypatch, tmp_path):
    from ai_sub_switch import app_monitor, catalog

    monkeypatch.setattr(catalog, "CATALOG", tmp_path / "catalog.json")
    assert tmp_path / "catalog.json" in app_monitor.watched_files()


def test_live_checks_keep_a_failing_static_handoff_off():
    from ai_sub_switch.app_monitor import live_checks
    from ai_sub_switch.probe import Probe, ProbeSet

    ok = Probe(True)
    bad = Probe(False, "Handoff to Claude needs a Codex account")
    probes = ProbeSet(
        lambda: {
            "detect": ok,
            "switch": ok,
            "retry": ok,
            "handoff_codex": ok,
            "handoff_claude": bad,
        },
        watched=lambda: (),
    )
    probes.refresh()
    live, _, _ = live_checks(probes, None)
    assert live["handoff_claude"] == bad and live["handoff_codex"].ok


def test_static_and_live_checks_say_handoff_is_off_when_it_is_off(tmp_path):
    from ai_sub_switch.app_monitor import live_checks, static_checks
    from ai_sub_switch.domain import Config
    from ai_sub_switch.probe import Probe, ProbeSet

    backend = SimpleNamespace(switcher=SimpleNamespace(_local_identity=lambda: None))
    off = Probe(False, "Handoff is off")
    config = Config((), (), (), tmp_path / "x.db", handoff=False)
    checks = static_checks(config, backend)
    assert checks["handoff_codex"] == off and checks["handoff_claude"] == off
    on = static_checks(Config((), (), (), tmp_path / "x.db", handoff=True), backend)
    assert off not in (on["handoff_codex"], on["handoff_claude"])
    # An untrusted helper turns Retry off; handoff still reads as off.
    ok = Probe(True)
    probes = ProbeSet(
        lambda: {
            "detect": ok,
            "switch": ok,
            "retry": ok,
            "handoff_codex": off,
            "handoff_claude": off,
        },
        watched=lambda: (),
    )
    probes.refresh()
    desktop = _Desktop([BACKGROUND])
    desktop.trusted = lambda: False
    live, _, _ = live_checks(probes, desktop)
    assert not live["retry"].ok
    assert live["handoff_codex"] == off and live["handoff_claude"] == off
