"""Entry point for the non-extracting engine bundle."""

import json
import os
import ssl
import sys
from importlib.metadata import version
from pathlib import Path

import certifi
from claude_swap.cli import main as cswap_main

from ai_sub_switch.app_api import serve
from ai_sub_switch.app_monitor import monitor
from ai_sub_switch.app_supervisor import watch_parent_pipe
from ai_sub_switch.backends.claude import Cswap
from ai_sub_switch.cli import main as switcher_main
from ai_sub_switch.runtime import CONFIG_PATH, STATE_PATH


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
        serve(sys.stdin.buffer, sys.stdout.buffer, CONFIG_PATH, STATE_PATH)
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
        "Usage: engine {cli | backend claude | app-server | app-monitor | app-monitor-standalone | probe}",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
