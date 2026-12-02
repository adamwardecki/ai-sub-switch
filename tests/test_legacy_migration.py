import plistlib

import pytest


def test_legacy_inspection_rejects_unowned_program(tmp_path):
    from ai_sub_switch.legacy_migration import LegacyMigration

    home = tmp_path / "user"
    launch_agents = home / "Library/LaunchAgents"
    launch_agents.mkdir(parents=True)
    path = launch_agents / "com.ai-sub-switch.agent.plist"
    path.write_bytes(
        plistlib.dumps(
            {
                "Label": "com.ai-sub-switch.agent",
                "ProgramArguments": ["/usr/bin/python3", "-m", "other"],
            }
        )
    )
    migration = LegacyMigration(home)
    with pytest.raises(ValueError, match="Unrecognized"):
        migration.inspect()
    assert path.exists()


def test_legacy_inspection_preserves_exact_plist_for_rollback(tmp_path):
    from ai_sub_switch.legacy_migration import LegacyMigration

    home = tmp_path / "user"
    launch_agents = home / "Library/LaunchAgents"
    launch_agents.mkdir(parents=True)
    path = launch_agents / "com.ai-sub-switch.agent.plist"
    content = plistlib.dumps(
        {
            "Label": "com.ai-sub-switch.agent",
            "ProgramArguments": [
                str(home / ".local/share/uv/tools/ai-sub-switch/bin/python"),
                "-m",
                "ai_sub_switch.cli",
                "run",
                "--live",
            ],
        }
    )
    path.write_bytes(content)
    jobs = LegacyMigration(home).inspect()
    assert len(jobs) == 1
    assert jobs[0].original == content
    assert jobs[0].path == path
