#!/usr/bin/env python3
"""Build the macOS menu bar app with its embedded runtime."""

import argparse
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE = "Contents/Helpers/Engine.app"
HELPER = "Contents/Helpers/AI Subscription Switcher Helper.app"
HOST = "Contents/MacOS/SwitcherApp"


def run(*args: str, **kwargs) -> None:
    subprocess.run(args, check=True, **kwargs)


def build(args: argparse.Namespace) -> None:
    output = args.output.resolve()
    if output.suffix != ".app" or output.exists():
        raise ValueError("Choose an unused .app output path")
    if platform.system() != "Darwin" or platform.machine() != args.arch:
        raise ValueError(f"Build with native macOS {args.arch} Python")
    if args.identity == "-":
        raise ValueError("Use --development for ad-hoc signing")
    if not re.fullmatch(r"\d+\.\d+\.\d+", args.version) or not re.fullmatch(
        r"[1-9]\d*", args.build
    ):
        raise ValueError("Use a three-part version and a positive integer build number")
    output.parent.mkdir(parents=True, exist_ok=True)
    environment = os.environ | {
        "MACOSX_DEPLOYMENT_TARGET": "15.0",
        "AISUB_BUILD_ARCH": args.arch,
        "AISUB_BUILD_VERSION": args.version,
    }
    environment.pop("AISUB_BUILD_IDENTITY", None)
    if args.identity:
        environment["AISUB_BUILD_IDENTITY"] = args.identity

    # Stage on the same volume so a failed build never leaves an output app.
    with tempfile.TemporaryDirectory(prefix=".aisub-build-", dir=output.parent) as work:
        scratch = Path(work)
        app = scratch / output.name
        (app / HOST).parent.mkdir(parents=True)
        (app / ENGINE).parent.mkdir()
        run(
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--distpath",
            str(scratch / "dist"),
            "--workpath",
            str(scratch / "obj"),
            str(ROOT / "packaging/engine.spec"),
            cwd=ROOT,
            env=environment,
        )
        shutil.move(scratch / "dist/Engine.app", app / ENGINE)
        engine_plist = app / ENGINE / "Contents/Info.plist"
        with engine_plist.open("rb") as stream:
            engine_info = plistlib.load(stream)
        engine_info["CFBundleVersion"] = args.build
        with engine_plist.open("wb") as stream:
            plistlib.dump(engine_info, stream)

        mode = ("--identity", args.identity) if args.identity else ("--development",)
        run(
            sys.executable,
            str(ROOT / "scripts/build-helper.py"),
            *mode,
            "--output",
            str(app / HELPER),
            "--arch",
            args.arch,
            "--version",
            args.version,
            "--build",
            args.build,
        )
        run(
            "/usr/bin/xcrun",
            "swiftc",
            "-O",
            "-parse-as-library",
            "-target",
            f"{args.arch}-apple-macosx15.0",
            str(ROOT / "native/app/Sources/SwitcherApp.swift"),
            "-o",
            str(app / HOST),
        )
        with (app / "Contents/Info.plist").open("wb") as stream:
            plistlib.dump(
                {
                    "CFBundleIdentifier": "com.ai-sub-switch.app",
                    "CFBundleName": "AI Subscription Switcher",
                    "CFBundleExecutable": "SwitcherApp",
                    "CFBundlePackageType": "APPL",
                    "CFBundleShortVersionString": args.version,
                    "CFBundleVersion": args.build,
                    "LSMinimumSystemVersion": "15.0",
                    "LSUIElement": True,
                },
                stream,
            )
        resources = app / "Contents/Resources"
        resources.mkdir()
        manifest = {
            "architecture": args.arch,
            "minimum_macos": "15.0",
            "version": args.version,
            "build": args.build,
            "python": platform.python_version(),
            "pyinstaller": version("pyinstaller"),
            "claude_swap": version("claude-swap"),
            "engine": ENGINE,
            "helper": HELPER,
            "mode": "development" if args.development else "certificate",
        }
        (resources / "build.json").write_text(json.dumps(manifest, indent=2) + "\n")
        options = (
            ("--options", "runtime", "--timestamp")
            if args.identity
            else ("--timestamp=none",)
        )
        for bundle in (app / ENGINE, app):
            run(
                "/usr/bin/codesign",
                "--force",
                *options,
                "--sign",
                args.identity or "-",
                str(bundle),
            )
        for bundle in (app / ENGINE, app / HELPER, app):
            run("/usr/bin/codesign", "--verify", "--strict", "--deep", str(bundle))
        app.rename(output)
    print(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", choices=["arm64", "x86_64"], required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--build", required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--development", action="store_true")
    mode.add_argument("--identity")
    arguments = parser.parse_args()
    try:
        build(arguments)
    except ValueError as exc:
        parser.error(str(exc))
