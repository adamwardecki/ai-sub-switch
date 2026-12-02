"""Entry point for the non-extracting engine bundle."""

import json
import os
import sqlite3
import ssl
import sys
from importlib.metadata import version
from pathlib import Path

import certifi
from claude_swap.cli import main as cswap_main

from ai_sub_switch.app_api import serve
from ai_sub_switch.app_monitor import monitor
from ai_sub_switch.app_supervisor import watch_parent_pipe
from ai_sub_switch.cli import DEFAULT_CONFIG, ROOT
from ai_sub_switch.cli import main as switcher_main
from ai_sub_switch.menu_status import menu_status, set_menu_pause
from ai_sub_switch.providers import Cswap


def main() -> int | None:
    os.environ["SSL_CERT_FILE"] = certifi.where()
    if sys.argv[1:2] == ["cli"]:
        del sys.argv[1]
        return switcher_main()
    if sys.argv[1:3] == ["backend", "claude"]:
        del sys.argv[1:3]
        return cswap_main()
    args = sys.argv[1:]
    if len(args) == 3 and args[0] in {"app-monitor", "app-monitor-standalone"}:
        watch_parent_pipe()
        return monitor(
            Path(args[1]), Path(args[2]), standalone=args[0].endswith("-standalone")
        )
    if args == ["app-server"]:
        serve(
            sys.stdin.buffer, sys.stdout.buffer, DEFAULT_CONFIG, ROOT / "state.sqlite3"
        )
        return 0
    if args in (["menu-status"], ["menu-pause"], ["menu-resume"]):
        state_path = ROOT / "state.sqlite3"
        try:
            if args != ["menu-status"]:
                if not menu_status(DEFAULT_CONFIG, state_path)["can_control"]:
                    return 1
                set_menu_pause(state_path, args == ["menu-pause"])
            print(json.dumps(menu_status(DEFAULT_CONFIG, state_path)))
        except (OSError, ValueError, TypeError, sqlite3.Error):
            print("Could not read local switcher status.", file=sys.stderr)
            return 1
        return 0
    if sys.argv[1:] == ["probe"]:
        if not ssl.create_default_context().get_ca_certs():
            raise RuntimeError("Frozen TLS trust store is empty")
        print(
            json.dumps(
                {
                    "backend": version("claude-swap"),
                    "local_identity_present": bool(Cswap._local_identity()),
                    "tls": True,
                }
            )
        )
        return 0
    print(
        "Usage: engine {cli | backend claude | app-server | menu-status | menu-pause | menu-resume | probe}",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
