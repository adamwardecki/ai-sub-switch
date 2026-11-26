#!/usr/bin/env python3
"""Build a native app and sign with an explicitly selected certificate."""

import argparse
import plistlib
import shutil
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument(
    "--identity",
    required=True,
    help="Certificate fingerprint or signing identity; ad-hoc signing is rejected",
)
parser.add_argument(
    "--output", type=Path, default=Path("dist/AI Subscription Switcher Helper.app")
)
args = parser.parse_args()
if args.identity == "-":
    parser.error("Use an Apple signing certificate, not an ad-hoc signature")
root = Path(__file__).resolve().parents[1]
package = root / "native/helper"
subprocess.run(
    [
        "/usr/bin/xcrun",
        "swift",
        "build",
        "--package-path",
        str(package),
        "-c",
        "release",
    ],
    check=True,
)
result = subprocess.run(
    [
        "/usr/bin/xcrun",
        "swift",
        "build",
        "--package-path",
        str(package),
        "-c",
        "release",
        "--show-bin-path",
    ],
    check=True,
    text=True,
    capture_output=True,
)
app = args.output.absolute()
if app.exists():
    raise SystemExit(f"Output already exists: {app}; choose a fresh output path")
(app / "Contents/MacOS").mkdir(parents=True)
shutil.copy2(
    Path(result.stdout.strip()) / "RecoveryHelper",
    app / "Contents/MacOS/RecoveryHelper",
)
with (app / "Contents/Info.plist").open("wb") as stream:
    plistlib.dump(
        {
            "CFBundleIdentifier": "com.ai-sub-switch.helper",
            "CFBundleName": "AI Subscription Switcher Helper",
            "CFBundleDisplayName": "AI Subscription Switcher Helper",
            "CFBundleExecutable": "RecoveryHelper",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "0.1.0",
            "CFBundleVersion": "1",
            "LSMinimumSystemVersion": "13.0",
            "LSUIElement": True,
            "NSAccessibilityUsageDescription": "Retry verified quota-blocked Claude chats in Conductor. No arbitrary UI scripting.",
        },
        stream,
    )
subprocess.run(
    [
        "/usr/bin/codesign",
        "--force",
        "--options",
        "runtime",
        "--sign",
        args.identity,
        str(app),
    ],
    check=True,
)
subprocess.run(
    [
        "/usr/bin/codesign",
        "--verify",
        "--strict",
        "--deep",
        "-R",
        '=identifier "com.ai-sub-switch.helper" and anchor apple generic',
        str(app),
    ],
    check=True,
)
print(app)
