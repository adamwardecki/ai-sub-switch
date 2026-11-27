# -*- mode: python ; coding: utf-8 -*-
import os
from pathlib import Path

from PyInstaller.utils.hooks import copy_metadata

root = Path(SPECPATH).parent
identity = os.environ.get("AISUB_BUILD_IDENTITY")
analysis = Analysis(
    [str(root / "packaging/engine_entry.py")],
    pathex=[str(root / "src")],
    datas=[
        (str(root / "examples/config.toml"), "ai_sub_switch"),
        *copy_metadata("claude-swap"),
    ],
    hiddenimports=["claude_swap.paths"],
)
# Give the examples template the same resource name as the source wheel.
analysis.datas = [
    ("ai_sub_switch/default-config.toml" if name == "ai_sub_switch/config.toml" else name, source, kind)
    for name, source, kind in analysis.datas
]
archive = PYZ(analysis.pure)
engine = EXE(
    archive, analysis.scripts, [],
    name="engine",
    exclude_binaries=True,
    console=True,
    strip=False,
    upx=False,
    target_arch=os.environ["AISUB_BUILD_ARCH"],
    codesign_identity=identity,
)
runtime = COLLECT(
    engine, analysis.binaries, analysis.datas,
    strip=False, upx=False, name="engine",
)
application = BUNDLE(
    runtime,
    name="Engine.app",
    bundle_identifier="com.ai-sub-switch.engine",
    info_plist={"LSMinimumSystemVersion": "15.0", "LSUIElement": True},
    version=os.environ["AISUB_BUILD_VERSION"],
)
