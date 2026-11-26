import plistlib
import subprocess
from pathlib import Path

import pytest

from ai_sub_switch import service


class Launchctl:
    def __init__(self):
        self.loaded = False
        self.fail_start = False
        self.commands = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        verb = command[1]
        if verb == "print" and not self.loaded:
            return subprocess.CompletedProcess(
                command, 113, "", "Could not find service"
            )
        if verb == "bootstrap":
            if self.fail_start:
                return subprocess.CompletedProcess(command, 5, "", "Input/output error")
            self.loaded = True
        if verb == "bootout":
            self.loaded = False
        return subprocess.CompletedProcess(command, 0, "state = running\npid = 42", "")


def manager(tmp_path, runner):
    return service.ServiceManager(
        ["/install with spaces/bin/python", "-m", "ai_sub_switch.cli", "run", "--live"],
        tmp_path / "LaunchAgents" / "com.ai-sub-switch.agent.plist",
        runner=runner,
    )


def test_start_is_idempotent_and_preserves_argument_boundaries(tmp_path):
    runner = Launchctl()
    agent = manager(tmp_path, runner)
    agent.start()
    agent.start()
    with agent.path.open("rb") as stream:
        plist = plistlib.load(stream)
    assert plist["ProgramArguments"][0] == "/install with spaces/bin/python"
    assert "--session" not in plist["ProgramArguments"]
    assert plist["RunAtLoad"] and plist["KeepAlive"]
    assert len([c for c in runner.commands if c[1] == "bootstrap"]) == 1
    assert agent.health()["loaded"] is True


def test_uninstall_preserves_state_and_handles_stopped_service(tmp_path):
    runner = Launchctl()
    agent = manager(tmp_path, runner)
    state = tmp_path / "state.sqlite"
    state.write_text("durable state")
    agent.start()
    agent.uninstall()
    agent.uninstall()
    assert not runner.loaded
    assert not agent.path.exists()
    assert state.read_text() == "durable state"


def test_launchctl_failure_is_reported(tmp_path):
    runner = Launchctl()
    runner.fail_start = True
    with pytest.raises(RuntimeError, match="Input/output error"):
        manager(tmp_path, runner).start()


def test_service_command_uses_installed_python_and_absolute_paths(tmp_path):
    from ai_sub_switch.cli import parser, service_manager

    args = parser().parse_args(
        ["--config", str(tmp_path / "config.toml"), "service", "start"]
    )
    agent = service_manager(args)
    assert Path(agent.command[0]).is_absolute()
    assert agent.command[1:3] == ["-m", "ai_sub_switch.cli"]
    assert "--session" not in agent.command
    assert "--live" in agent.command
    assert "--log-file" in agent.command


@pytest.mark.parametrize("second_live", [False, True])
def test_live_runner_excludes_conflicting_runners(tmp_path, monkeypatch, second_live):
    from ai_sub_switch import cli

    monkeypatch.setattr(cli, "ROOT", tmp_path)
    state = tmp_path / "state.sqlite"
    first = cli.parser().parse_args(["--state", str(state), "run", "--live"])
    second = cli.parser().parse_args(
        ["--state", str(tmp_path / "other.sqlite" if second_live else state), "run"]
        + (["--live"] if second_live else [])
    )
    entered = []

    def watch(*args):
        entered.append(True)
        if len(entered) == 1:
            assert cli.run(second, None, None, None) == 4
        return 0

    monkeypatch.setattr(cli, "watch", watch)
    assert cli.run(first, None, None, None) == 0
    assert len(entered) == 1
