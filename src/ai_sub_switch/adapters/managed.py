"""Conductor's install locations and its managed agent binaries."""

import subprocess
from pathlib import Path

APP = Path("/Applications/Conductor.app")
DATA = Path.home() / "Library/Application Support/com.conductor.app"
SIGNERS = {
    "claude": ("com.anthropic.claude-code", "Q6L2SF6YDW"),
    "codex": ("codex", "2DC432GLL2"),
}


def verify_signature(path: Path, identifier: str, team: str) -> None:
    requirement = (
        f'=identifier "{identifier}" and anchor apple generic '
        f'and certificate leaf[subject.OU] = "{team}"'
    )
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--strict", "-R", requirement, str(path)],
        check=True,
        capture_output=True,
        timeout=8,
    )


def managed_binary(name: str, *, data: Path = DATA) -> Path:
    """Resolve Conductor's `bin/<name>` symlink to its versioned binary.

    Any version is accepted; the binary must live at
    `agent-binaries/<name>/<version>/<name>` under Conductor's data folder.
    """
    executable = (data / "bin" / name).resolve(strict=True)
    root = (data / "agent-binaries" / name).resolve()
    if executable.name != name or executable.parents[1] != root:
        raise ValueError(f"Unsupported managed {name} executable")
    return executable


def managed_version(name: str, *, data: Path = DATA) -> str:
    """Version folder of the managed binary, e.g. agent-binaries/claude/2.1.332/claude."""
    return managed_binary(name, data=data).parent.name


def verify_managed(name: str, *, data: Path = DATA) -> Path:
    executable = managed_binary(name, data=data)
    verify_signature(executable, *SIGNERS[name])
    return executable
