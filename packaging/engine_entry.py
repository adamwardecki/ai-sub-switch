"""Entry point for the non-extracting engine bundle."""

import json
import os
import ssl
import sys
from importlib.metadata import version

import certifi
from claude_swap.cli import main as cswap_main

from ai_sub_switch.cli import main as switcher_main
from ai_sub_switch.providers import Cswap


def main() -> int | None:
    os.environ["SSL_CERT_FILE"] = certifi.where()
    if sys.argv[1:2] == ["cli"]:
        del sys.argv[1]
        return switcher_main()
    if sys.argv[1:3] == ["backend", "claude"]:
        del sys.argv[1:3]
        return cswap_main()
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
    print("Usage: engine {cli | backend claude | probe}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
