import sys


def test_frozen_runtime_uses_only_its_embedded_engine(tmp_path, monkeypatch):
    from ai_sub_switch.runtime import runtime_paths

    engine = (
        tmp_path / "Switcher App" / "Contents/Helpers/Engine.app/Contents/MacOS/engine"
    )
    monkeypatch.setattr(sys, "executable", str(engine))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("PATH", "")
    paths = runtime_paths()
    assert paths.bundled
    assert paths.engine_argv == (str(engine), "cli")
    assert paths.claude_argv == (str(engine), "backend", "claude")
    assert paths.helper_app.name == "AI Subscription Switcher Helper.app"
