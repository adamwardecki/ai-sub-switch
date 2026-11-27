import json
import plistlib
import runpy
from pathlib import Path

import pytest

VERIFY = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/verify-app.py")
)


def fake_app(tmp_path):
    app = tmp_path / "Switcher.app"
    for relative, identifier in (
        ("", "com.ai-sub-switch.app"),
        ("Contents/Helpers/Engine.app", "com.ai-sub-switch.engine"),
        (
            "Contents/Helpers/AI Subscription Switcher Helper.app",
            "com.ai-sub-switch.helper",
        ),
    ):
        contents = app / relative / "Contents"
        contents.mkdir(parents=True, exist_ok=True)
        info = {
            "CFBundleIdentifier": identifier,
            "CFBundleVersion": "1",
            "CFBundleShortVersionString": "0.1.0",
            "LSMinimumSystemVersion": "15.0",
        }
        with (contents / "Info.plist").open("wb") as stream:
            plistlib.dump(info, stream)
    resources = app / "Contents/Resources"
    resources.mkdir()
    (resources / "build.json").write_text(
        json.dumps(
            {
                "architecture": "arm64",
                "minimum_macos": "15.0",
                "version": "0.1.0",
                "build": "1",
                "mode": "development",
            }
        )
    )
    return app


def test_production_rejects_development_bundle(tmp_path):
    with pytest.raises(ValueError, match="production"):
        VERIFY["verify_metadata"](fake_app(tmp_path), "arm64", True)


def test_verifier_rejects_wrong_architecture(tmp_path):
    with pytest.raises(ValueError, match="architecture"):
        VERIFY["verify_metadata"](fake_app(tmp_path), "x86_64", False)
