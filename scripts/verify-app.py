#!/usr/bin/env python3
"""Verify version, publisher and native runtime of a release candidate."""

import argparse
import json
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse


def verify_metadata(app: Path, architecture: str, production: bool) -> dict:
    contents = app / "Contents"
    resources = contents / "Resources"
    manifest = json.loads((resources / "build.json").read_text())
    if manifest["architecture"] != architecture or manifest["minimum_macos"] != "15.0":
        raise ValueError("App architecture or deployment floor is incompatible")
    components = (
        ("", "com.ai-sub-switch.app"),
        ("Contents/Helpers/Engine.app", "com.ai-sub-switch.engine"),
        (
            "Contents/Helpers/AI Subscription Switcher Helper.app",
            "com.ai-sub-switch.helper",
        ),
    )
    for relative, identifier in components:
        with (app / relative / "Contents/Info.plist").open("rb") as stream:
            info = plistlib.load(stream)
        if (
            info["CFBundleIdentifier"] != identifier
            or info["CFBundleVersion"] != manifest["build"]
            or info["CFBundleShortVersionString"] != manifest["version"]
            or info["LSMinimumSystemVersion"] != "15.0"
        ):
            raise ValueError("Mixed bundle identifiers, versions or deployment floors")
    if production:
        with (contents / "Info.plist").open("rb") as stream:
            info = plistlib.load(stream)
        feed = urlparse(info.get("SUFeedURL", ""))
        if (
            manifest["mode"] != "certificate"
            or not manifest.get("sparkle")
            or feed.scheme != "https"
            or not feed.hostname
            or Path(feed.path).name != f"appcast-{architecture}.xml"
            or info.get("SURequireSignedFeed") is not True
            or info.get("SUVerifyUpdateBeforeExtraction") is not True
            or not (resources / "Licenses/Sparkle.txt").is_file()
            or not (resources / "Licenses/AI Subscription Switcher.txt").is_file()
            or not (resources / "build-dependencies.json").is_file()
        ):
            raise ValueError(
                "Missing production signing, license or update configuration"
            )
    return manifest


def verify(app: Path, architecture: str, production: bool) -> None:
    verify_metadata(app, architecture, production)
    if production:
        team = os.environ.get("AISUB_RELEASE_TEAM", "")
        if not re.fullmatch(r"[A-Z0-9]{10}", team):
            raise ValueError("Specify the expected Developer ID Team ID")
        match = f'anchor apple generic and certificate leaf[subject.OU] = "{team}" and certificate leaf[field.1.2.840.113635.100.6.1.13] exists'
        for name in (
            "",
            "Contents/Helpers/Engine.app",
            "Contents/Helpers/AI Subscription Switcher Helper.app",
            "Contents/Frameworks/Sparkle.framework",
        ):
            subprocess.run(
                [
                    "/usr/bin/codesign",
                    "--verify",
                    "--deep",
                    "--strict",
                    "-R",
                    "=" + match,
                    app / name,
                ],
                check=True,
            )
    subprocess.run(
        [
            sys.executable,
            Path(__file__).with_name("smoke-app.py"),
            "--app",
            app,
            "--arch",
            architecture,
        ],
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--arch", choices=("arm64", "x86_64"), required=True)
    parser.add_argument("--production", action="store_true")
    args = parser.parse_args()
    try:
        verify(args.app.resolve(strict=True), args.arch, args.production)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Verification failed: {exc}\n")
