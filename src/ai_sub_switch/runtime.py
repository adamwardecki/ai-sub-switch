"""Resolve trusted bundle components without consulting the developer PATH."""

import sys
from dataclasses import dataclass
from pathlib import Path

HELPER_NAME = "AI Subscription Switcher Helper.app"
ROOT = Path.home() / "Library/Application Support/ai-sub-switch"
STATE_PATH = ROOT / "state.sqlite3"
CONFIG_PATH = Path.home() / ".config/ai-sub-switch/config.toml"


@dataclass(frozen=True)
class RuntimePaths:
    engine_argv: tuple[str, ...]
    claude_argv: tuple[str, ...]
    helper_app: Path
    bundled: bool


def runtime_paths() -> RuntimePaths:
    engine = Path(sys.executable).absolute()
    if getattr(sys, "frozen", False):
        helpers = engine.parents[3]
        if (
            engine.parent.name != "MacOS"
            or engine.parents[1].name != "Contents"
            or engine.parents[2].name != "Engine.app"
            or helpers.name != "Helpers"
        ):
            raise RuntimeError("Unexpected frozen engine location")
        return RuntimePaths(
            (str(engine), "cli"),
            (str(engine), "backend", "claude"),
            helpers / HELPER_NAME,
            True,
        )
    from .backends.claude import resolve_cswap

    claude = resolve_cswap()
    return RuntimePaths(
        (str(engine), "-m", "ai_sub_switch.cli"),
        (claude,) if claude else (),
        Path.home() / "Applications" / HELPER_NAME,
        False,
    )
