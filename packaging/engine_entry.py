"""Entry point for the non-extracting engine bundle."""

import json
import os
import sqlite3
import ssl
import sys
from importlib.metadata import version

import certifi
from claude_swap.cli import main as cswap_main

from ai_sub_switch.cli import DEFAULT_CONFIG, ROOT
from ai_sub_switch.cli import main as switcher_main
from ai_sub_switch.menu_status import menu_status
from ai_sub_switch.providers import Cswap


def main() -> int | None:
    os.environ["SSL_CERT_FILE"] = certifi.where()
    if sys.argv[1:2] == ["cli"]:
        del sys.argv[1]
        return switcher_main()
    if sys.argv[1:3] == ["backend", "claude"]:
        del sys.argv[1:3]
        return cswap_main()
    if sys.argv[1:] == ["menu-status"]:
        try:
            print(json.dumps(menu_status(DEFAULT_CONFIG, ROOT / "state.sqlite3")))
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
    print("Usage: engine {cli | backend claude | menu-status | probe}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
