#!/usr/bin/env python3
"""Build a native helper with an explicit signing mode."""

import argparse
import plistlib
import re
import shutil
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument(
    "--output", type=Path, default=Path("dist/AI Subscription Switcher Helper.app")
)
parser.add_argument("--arch", choices=("arm64", "x86_64"))
parser.add_argument("--version", default="0.1.0")
parser.add_argument("--build", default="1")
mode = parser.add_mutually_exclusive_group(required=True)
mode.add_argument("--identity", help="Certificate fingerprint or signing identity")
mode.add_argument("--development", action="store_true", help="Ad-hoc bundle smoke only")
args = parser.parse_args()
if args.identity == "-":
    parser.error("Use an Apple signing certificate, not an ad-hoc signature")
root = Path(__file__).resolve().parents[1]
package = root / "native/helper"
swift_build = [
    "/usr/bin/xcrun",
    "swift",
    "build",
    "--package-path",
    str(package),
    "-c",
    "release",
]
if args.arch:
    swift_build.extend(("--arch", args.arch))
subprocess.run(swift_build, check=True)
result = subprocess.run(
    [*swift_build, "--show-bin-path"], check=True, text=True, capture_output=True
)
app = args.output.absolute()
if app.exists():
    raise SystemExit(f"Output already exists: {app}; choose a fresh output path")
(app / "Contents/MacOS").mkdir(parents=True)
binary = app / "Contents/MacOS/RecoveryHelper"
shutil.copy2(Path(result.stdout.strip()) / "RecoveryHelper", binary)
# SwiftPM explicitly adds a build-machine runtime search path on some
# toolchains. Drop only the selected toolchain path before signing.
swiftc = Path(
    subprocess.check_output(["/usr/bin/xcrun", "--find", "swiftc"], text=True).strip()
)
runtime = swiftc.parent.parent / "lib"
commands = subprocess.check_output(["/usr/bin/otool", "-l", binary], text=True)
for path in re.findall(r"^\s*path (.+?) \(offset \d+\)$", commands, re.MULTILINE):
    if Path(path).is_relative_to(runtime):
        subprocess.run(
            ["/usr/bin/install_name_tool", "-delete_rpath", path, binary], check=True
        )
with (app / "Contents/Info.plist").open("wb") as stream:
    plistlib.dump(
        {
            "CFBundleIdentifier": "com.ai-sub-switch.helper",
            "CFBundleName": "AI Subscription Switcher Helper",
            "CFBundleDisplayName": "AI Subscription Switcher Helper",
            "CFBundleExecutable": "RecoveryHelper",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": args.version,
            "CFBundleVersion": args.build,
            "LSMinimumSystemVersion": "15.0",
            "LSUIElement": True,
            "NSAccessibilityUsageDescription": "Retry verified quota-blocked Claude chats in Conductor. No arbitrary UI scripting.",
        },
        stream,
    )
sign = ["/usr/bin/codesign", "--force"]
if args.identity:
    sign.extend(("--options", "runtime"))
else:
    sign.append("--timestamp=none")
subprocess.run([*sign, "--sign", args.identity or "-", str(app)], check=True)
verify = ["/usr/bin/codesign", "--verify", "--strict", "--deep"]
if args.identity:
    verify.extend(
        ("-R", '=identifier "com.ai-sub-switch.helper" and anchor apple generic')
    )
subprocess.run([*verify, str(app)], check=True)
print(app)
