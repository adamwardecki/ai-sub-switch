#!/usr/bin/env python3
"""Prepare a notarized DMG and a signed appcast for review."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

SPARKLE_SHA256 = "1a856d2a9edb8e628de88121d7be04cf0e2167f8641650b78fca00b14244cf27"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(*args: str | Path) -> None:
    subprocess.run(args, check=True)


def notarize(path: Path, profile: str) -> str:
    result = json.loads(
        subprocess.check_output(
            [
                "/usr/bin/xcrun",
                "notarytool",
                "submit",
                path,
                "--keychain-profile",
                profile,
                "--wait",
                "--output-format",
                "json",
            ],
            text=True,
            timeout=7200,
        )
    )
    if result.get("status") != "Accepted":
        raise ValueError(f"Apple did not accept notarization {result.get('id', '')}")
    return result["id"]


def prepare(app: Path, arch: str, version: str, output: Path) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Expected a three-part release version")
    if output.exists():
        raise ValueError("Choose a new release output directory")
    archive = Path(os.environ["AISUB_SPARKLE_ARCHIVE"]).resolve(strict=True)
    if sha256(archive) != SPARKLE_SHA256:
        raise ValueError("Sparkle signing tools must come from the pinned archive")
    download = os.environ["AISUB_RELEASE_DOWNLOAD_PREFIX"]
    parsed = urlparse(download)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Provide an HTTPS artifact download prefix")
    profile = os.environ["AISUB_NOTARY_PROFILE"]
    identity = os.environ["AISUB_RELEASE_IDENTITY"]
    build = json.loads((app / "Contents/Resources/build.json").read_text())
    if build["version"] != version:
        raise ValueError("Release version does not match app bundle")
    run(
        sys.executable,
        Path(__file__).with_name("verify-app.py"),
        "--app",
        app,
        "--arch",
        arch,
        "--production",
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".aisub-release-", dir=output.parent
    ) as scratch:
        stage = Path(scratch)
        products = stage / "products"
        products.mkdir()
        disk_source = stage / "image"
        disk_source.mkdir()
        signed_app = disk_source / app.name
        run("/usr/bin/ditto", app, signed_app)
        sealed = stage / "notary.zip"
        run("/usr/bin/ditto", "-c", "-k", "--keepParent", signed_app, sealed)
        app_ticket = notarize(sealed, profile)
        run("/usr/bin/xcrun", "stapler", "staple", signed_app)
        run("/usr/bin/xcrun", "stapler", "validate", signed_app)
        image = products / f"AI-Subscription-Switcher-{version}-macos-{arch}.dmg"
        run(
            "/usr/bin/hdiutil",
            "create",
            "-srcfolder",
            disk_source,
            "-volname",
            "AI Subscription Switcher",
            "-format",
            "UDZO",
            image,
        )
        run("/usr/bin/codesign", "--sign", identity, "--timestamp", image)
        image_ticket = notarize(image, profile)
        run("/usr/bin/xcrun", "stapler", "staple", image)
        run("/usr/bin/xcrun", "stapler", "validate", image)
        run("/usr/bin/codesign", "--verify", "--strict", image)

        manifest = products / f"build-{arch}.json"
        manifest.write_text(
            json.dumps(
                {
                    **build,
                    "app_notary_id": app_ticket,
                    "dmg_notary_id": image_ticket,
                    "dependencies": json.loads(
                        (app / "Contents/Resources/build-dependencies.json").read_text()
                    ),
                },
                indent=2,
            )
            + "\n"
        )
        run(
            "/usr/bin/tar",
            "-xf",
            archive,
            "-C",
            stage,
            "./bin/generate_appcast",
            "./bin/sign_update",
        )
        feed = products / f"appcast-{arch}.xml"
        account = os.environ.get("AISUB_SPARKLE_KEYCHAIN_ACCOUNT", "ed25519")
        run(
            stage / "bin/generate_appcast",
            "--account",
            account,
            "--maximum-deltas",
            "0",
            "--download-url-prefix",
            download,
            "-o",
            feed,
            products,
        )
        run(stage / "bin/sign_update", "--account", account, "--verify", feed)
        (products / "SHA256SUMS").write_text(
            "".join(
                f"{sha256(path)}  {path.name}\n" for path in (image, manifest, feed)
            )
        )
        products.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--arch", choices=("arm64", "x86_64"), required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        prepare(
            args.app.resolve(strict=True),
            args.arch,
            args.version,
            args.output.resolve(),
        )
    except KeyError as exc:
        parser.exit(1, f"Missing release configuration: {exc}\n")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Release preparation failed: {exc}\n")
