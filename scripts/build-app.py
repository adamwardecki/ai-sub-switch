#!/usr/bin/env python3
"""Build the macOS menu bar app with its embedded runtime."""

import argparse
import base64
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import distributions, version
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
ENGINE = "Contents/Helpers/Engine.app"
HELPER = "Contents/Helpers/AI Subscription Switcher Helper.app"
HOST = "Contents/MacOS/SwitcherApp"
SPARKLE_SHA256 = "1a856d2a9edb8e628de88121d7be04cf0e2167f8641650b78fca00b14244cf27"


def run(*args: str, **kwargs) -> None:
    subprocess.run(args, check=True, **kwargs)


def install_sparkle(args, scratch: Path, app: Path) -> tuple[list[str], dict]:
    archive = os.environ.get("AISUB_SPARKLE_ARCHIVE")
    if not archive:
        return [], {}
    feed = os.environ.get(f"AISUB_SPARKLE_FEED_{args.arch.upper()}", "")
    key = os.environ.get("AISUB_SPARKLE_PUBLIC_KEY", "")
    parsed = urlparse(feed)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or Path(parsed.path).name != f"appcast-{args.arch}.xml"
        or len(base64.b64decode(key, validate=True)) != 32
    ):
        raise ValueError(
            "Provide an HTTPS feed for this architecture and a public EdDSA key"
        )
    tarball = Path(archive).resolve(strict=True)
    with tarball.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SPARKLE_SHA256:
            raise ValueError("Sparkle archive does not match the pinned release")
    extract = scratch / "sparkle"
    extract.mkdir()
    run(
        "/usr/bin/tar",
        "-xf",
        str(tarball),
        "-C",
        str(extract),
        "./Sparkle.framework",
        "./LICENSE",
    )
    frameworks = app / "Contents/Frameworks"
    frameworks.mkdir()
    framework = frameworks / "Sparkle.framework"
    shutil.move(extract / "Sparkle.framework", framework)
    version_dir = framework / "Versions/B"
    signables = [version_dir / "Autoupdate", version_dir / "Updater.app"]
    signables.extend(sorted((version_dir / "XPCServices").glob("*.xpc")))
    for path in sorted(version_dir.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        kind = subprocess.check_output(["/usr/bin/file", "-b", path], text=True)
        if not kind.startswith("Mach-O"):
            continue
        arch = subprocess.check_output(
            ["/usr/bin/lipo", "-archs", path], text=True
        ).strip()
        if arch != args.arch:
            thin = scratch / "sparkle-thin"
            run("/usr/bin/lipo", str(path), "-thin", args.arch, "-output", str(thin))
            thin.chmod(path.stat().st_mode & 0o777)
            thin.replace(path)
    options = (
        ("--options", "runtime", "--timestamp")
        if args.identity
        else ("--timestamp=none",)
    )
    for artifact in (*signables, framework):
        run(
            "/usr/bin/codesign",
            "--force",
            *options,
            "--sign",
            args.identity or "-",
            str(artifact),
        )
    return [
        "-F",
        str(frameworks),
        "-framework",
        "Sparkle",
        "-D",
        "AISUB_SPARKLE",
        "-Xlinker",
        "-rpath",
        "-Xlinker",
        "@executable_path/../Frameworks",
    ], {
        "SUFeedURL": feed,
        "SUPublicEDKey": key,
        "SUEnableAutomaticChecks": False,
        "SUAllowsAutomaticUpdates": False,
        "SUVerifyUpdateBeforeExtraction": True,
        "SURequireSignedFeed": True,
        "SUSignedFeedFailureExpirationInterval": 0,
    }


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
        sparkle_flags, sparkle_info = install_sparkle(args, scratch, app)
        run(
            "/usr/bin/xcrun",
            "swiftc",
            "-O",
            "-parse-as-library",
            *sparkle_flags,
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
                    **sparkle_info,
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
            "sparkle": "2.10.1" if sparkle_info else None,
        }
        (resources / "build.json").write_text(json.dumps(manifest, indent=2) + "\n")
        licenses = resources / "Licenses"
        licenses.mkdir()
        shutil.copy2(ROOT / "LICENSE", licenses / "AI Subscription Switcher.txt")
        if sparkle_info:
            shutil.copy2(scratch / "sparkle/LICENSE", licenses / "Sparkle.txt")
        packages = {}
        for distribution in distributions():
            name = distribution.metadata["Name"]
            if not name or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
                continue
            packages[name] = distribution.version
            for entry in distribution.files or ():
                if entry.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
                    file = distribution.locate_file(entry)
                    if file.is_file():
                        target = licenses / name / entry.name
                        target.parent.mkdir(exist_ok=True)
                        shutil.copy2(file, target)
        (resources / "build-dependencies.json").write_text(
            json.dumps(packages, indent=2, sort_keys=True) + "\n"
        )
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
