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


def test_conductor_version_reads_the_bundle(tmp_path):
    import plistlib

    from ai_sub_switch.adapters.conductor import conductor_version

    contents = tmp_path / "Conductor.app/Contents"
    contents.mkdir(parents=True)
    with (contents / "Info.plist").open("wb") as stream:
        plistlib.dump({"CFBundleShortVersionString": "0.100.0"}, stream)
    assert conductor_version(tmp_path / "Conductor.app") == "0.100.0"


def test_state_and_config_paths_are_shared():
    from ai_sub_switch.runtime import CONFIG_PATH, ROOT, STATE_PATH

    assert STATE_PATH == ROOT / "state.sqlite3"
    assert CONFIG_PATH.name == "config.toml"
