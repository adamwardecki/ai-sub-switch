import pytest

from ai_sub_switch.adapters.managed import managed_binary


def install(data, name, version):
    target = data / "agent-binaries" / name / version / name
    target.parent.mkdir(parents=True)
    target.touch()
    (data / "bin").mkdir(exist_ok=True)
    (data / "bin" / name).symlink_to(target)
    return target


def test_any_managed_version_resolves_through_bin(tmp_path):
    target = install(tmp_path, "claude", "9.9.9")
    assert managed_binary("claude", data=tmp_path) == target.resolve()


def test_binary_outside_agent_binaries_is_refused(tmp_path):
    elsewhere = tmp_path / "elsewhere/claude"
    elsewhere.parent.mkdir()
    elsewhere.touch()
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/claude").symlink_to(elsewhere)
    with pytest.raises(ValueError, match="Unsupported managed claude"):
        managed_binary("claude", data=tmp_path)


def test_missing_binary_is_refused(tmp_path):
    with pytest.raises(OSError):
        managed_binary("codex", data=tmp_path)


def test_managed_version_is_the_version_folder(tmp_path):
    from ai_sub_switch.adapters.managed import managed_version

    install(tmp_path, "claude", "2.1.332")
    assert managed_version("claude", data=tmp_path) == "2.1.332"
