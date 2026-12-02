#!/usr/bin/env python3
"""Run the frozen build from a copy with no checkout, credentials or developer PATH."""

import argparse
import json
import plistlib
import re
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path


def verify_runtime(app: Path, architecture: str) -> None:
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--strict", "--deep", str(app)], check=True
    )
    checked = 0
    for binary in sorted(app.rglob("*")):
        if binary.is_symlink() or not binary.is_file():
            continue
        kind = subprocess.check_output(["/usr/bin/file", "-b", str(binary)], text=True)
        if not kind.startswith("Mach-O"):
            continue
        checked += 1
        arch = subprocess.check_output(
            ["/usr/bin/lipo", "-archs", str(binary)], text=True
        ).strip()
        assert arch == architecture, (binary, arch)
        metadata = subprocess.check_output(
            ["/usr/bin/vtool", "-show-build", str(binary)], text=True
        )
        floor = re.search(r"(?:minos|version) (\d+(?:\.\d+)*)", metadata)
        assert floor and tuple(map(int, floor[1].split("."))) <= (15, 0, 0), binary
        load_commands = subprocess.check_output(
            ["/usr/bin/otool", "-l", str(binary)], text=True
        )
        for path in re.findall(
            r"^\s*(?:name|path) (.+?) \(offset \d+\)$", load_commands, re.MULTILINE
        ):
            assert path in ("@loader_path", "@executable_path") or path.startswith(
                (
                    "@loader_path/",
                    "@executable_path/",
                    "@rpath/",
                    "/usr/lib/",
                    "/System/Library/",
                )
            ), (binary, path)
    assert checked >= 3, "Expected host, engine, helper and runtime Mach-O files"
    print(f"Verified {checked} Mach-O binaries and app signatures")


@contextmanager
def read_only_tree(app: Path):
    modes = [
        (path, path.stat().st_mode & 0o777)
        for path in (app, *app.rglob("*"))
        if not path.is_symlink()
    ]
    try:
        for path, mode in modes:
            path.chmod(mode & ~0o222)
        yield
    finally:
        for path, mode in modes:
            path.chmod(mode)


def smoke(app: Path, architecture: str) -> None:
    with tempfile.TemporaryDirectory(prefix="aisub-smoke-") as scratch:
        root = Path(scratch)
        copy = root / "Copied Switcher.app"
        subprocess.run(["/usr/bin/ditto", str(app), str(copy)], check=True)
        verify_runtime(copy, architecture)
        with (copy / "Contents/Info.plist").open("rb") as stream:
            info = plistlib.load(stream)
        assert info["LSMinimumSystemVersion"] == "15.0"
        host = copy / "Contents/MacOS" / info["CFBundleExecutable"]
        test_home = root / "Standalone User"
        test_home.mkdir()
        environment = {
            "HOME": str(test_home),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LC_ALL": "en_US.UTF-8",
        }

        def invoke(*args: str) -> str:
            return subprocess.check_output(
                [str(host), "--engine", *args],
                cwd=test_home,
                env=environment,
                text=True,
                timeout=30,
            )

        with read_only_tree(copy):
            config = str(test_home / "test config.toml")
            state = str(test_home / "test state.sqlite")
            assert "usage:" in invoke("cli", "--help")
            invoke("cli", "--config", config, "init")
            invoke("cli", "--config", config, "validate")
            assert isinstance(
                json.loads(invoke("cli", "--state", state, "status", "--json")), dict
            )
            listing = json.loads(invoke("backend", "claude", "list", "--json"))
            assert listing["schemaVersion"] == 1
            assert listing["accounts"] == []
            menu = json.loads(invoke("menu-status"))
            assert menu["version"] == 1
            assert menu["recovery"] == "unconfigured"
            assert menu["accounts"] == []
            assert menu["can_control"] is False
            assert not (
                test_home / "Library/Application Support/ai-sub-switch"
            ).exists()
            invoke("cli", "init")
            invoke("cli", "status", "--json")
            assert json.loads(invoke("menu-status"))["can_control"] is True
            assert json.loads(invoke("menu-pause"))["recovery"] == "paused"
            assert json.loads(invoke("cli", "status", "--json"))["paused"] is True
            assert json.loads(invoke("menu-resume"))["recovery"] == "stopped"
            assert json.loads(invoke("cli", "status", "--json"))["paused"] is False
            frames = [
                {"id": str(index), "version": 1, "command": command, "args": {}}
                for index, command in enumerate(("pause", "status", "resume", "status"))
            ]
            replies = subprocess.check_output(
                [str(host), "--engine", "app-server"],
                cwd=test_home,
                env=environment,
                text=True,
                input="".join(json.dumps(frame) + "\n" for frame in frames),
                timeout=30,
            )
            rows = [json.loads(line) for line in replies.splitlines()]
            assert [row["id"] for row in rows] == ["0", "1", "2", "3"]
            assert [row["data"]["recovery"] for row in rows] == [
                "paused",
                "paused",
                "stopped",
                "stopped",
            ]

            assert json.loads(invoke("probe"))["local_identity_present"] is False
            identity = {
                "email": "fixture@example.invalid",
                "organizationUuid": "fixture-org",
                "alias": "Fixture",
                "number": "1",
            }
            (test_home / ".claude.json").write_text(
                json.dumps(
                    {
                        "oauthAccount": {
                            "emailAddress": identity["email"],
                            "organizationUuid": identity["organizationUuid"],
                        }
                    }
                )
            )
            backup = test_home / ".claude-swap-backup"
            backup.mkdir(exist_ok=True)
            (backup / "sequence.json").write_text(
                json.dumps({"accounts": {"1": identity}})
            )
            assert json.loads(invoke("probe")) == {
                "backend": "1.2.0",
                "local_identity_present": True,
                "tls": True,
            }
            assert "Native engine client read two replies" in subprocess.check_output(
                [str(host), "--gui-status-probe"],
                cwd=test_home,
                env=environment,
                text=True,
                timeout=30,
            )
            helper = json.loads(
                subprocess.check_output(
                    [str(host), "--helper-probe"],
                    cwd=test_home,
                    env=environment,
                    text=True,
                    timeout=30,
                )
            )
            # The probe never prompts for TCC and runs even when permission is absent.
            assert type(helper["accessibility_trusted"]) is bool
            assert (
                Path(helper["app_path"]).resolve()
                == (
                    copy / "Contents/Helpers/AI Subscription Switcher Helper.app"
                ).resolve()
            )
            print(f"Frozen {architecture} CLI, backend, TLS and helper launch passed")
            print(
                f"Helper probe Accessibility trusted: {helper['accessibility_trusted']}"
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--arch", choices=["arm64", "x86_64"], required=True)
    arguments = parser.parse_args()
    smoke(arguments.app.resolve(strict=True), arguments.arch)
