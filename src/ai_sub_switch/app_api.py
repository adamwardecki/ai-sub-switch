"""Bounded JSON framing for the native app's private engine pipe."""

import json
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import BinaryIO

from .backends.claude import DefaultClaudeBackend
from .config import load_config
from .menu_status import menu_status, set_menu_pause
from .providers import Cswap
from .runtime import runtime_paths

INPUT_LIMIT = 64 * 1024
OUTPUT_LIMIT = 1024 * 1024
COMMANDS = frozenset(
    {
        "status",
        "diagnostics",
        "accounts.list",
        "quota.read",
        "pause",
        "resume",
        "config.validate",
    }
)


def _dispatch(command: str, config: Path, state: Path) -> dict:
    if command == "config.validate":
        load_config(config)
        return {"valid": True}
    if command == "quota.read":
        if not config.exists():
            return {"accounts": []}
        paths = runtime_paths()
        if not paths.claude_argv:
            raise RuntimeError("Account backend unavailable")
        accounts = tuple(
            a for a in load_config(config).accounts if a.provider == "claude"
        )
        backend = DefaultClaudeBackend(
            Cswap(paths.claude_argv, bundled=paths.bundled), Path(paths.claude_argv[0])
        )
        readings = backend.usage_many(accounts)
        return {
            "accounts": [
                {
                    "label": account.label[:100],
                    "state": snapshot.state if snapshot else "unknown",
                    "resets_at": snapshot.resets_at.isoformat()
                    if snapshot and snapshot.resets_at
                    else None,
                }
                for account in accounts[:100]
                for snapshot in (readings.get(account.id),)
            ]
        }

    status = menu_status(config, state)
    if command in {"pause", "resume"}:
        if not status["can_control"]:
            raise RuntimeError("Recovery control unavailable")
        set_menu_pause(state, command == "pause")
        return menu_status(config, state)
    if command == "accounts.list":
        return {"accounts": status["accounts"]}
    if command == "diagnostics":
        return {key: value for key, value in status.items() if key != "accounts"}
    return status


def _response(id_: str, data: dict | None = None, code: str | None = None) -> dict:
    return {
        "version": 1,
        "id": id_,
        "ok": code is None,
        "data": data,
        "error": {
            "code": code,
            "message": "The engine could not complete this request.",
        }
        if code
        else None,
    }


def _handle(frame: bytes, config: Path, state: Path) -> dict:
    try:
        request = json.loads(frame.decode("utf-8"))
    except (ValueError, RecursionError):
        return _response("", code="invalid_request")
    if not isinstance(request, dict):
        return _response("", code="invalid_request")
    id_ = request.get("id")
    if not isinstance(id_, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", id_):
        return _response("", code="invalid_request")
    command = request.get("command")
    if (
        request.keys() != {"id", "version", "command", "args"}
        or type(request["version"]) is not int
        or request["version"] != 1
        or not isinstance(command, str)
        or command not in COMMANDS
        or request["args"] != {}
    ):
        return _response(id_, code="invalid_request")
    try:
        return _response(id_, _dispatch(command, config, state))
    except (
        OSError,
        ValueError,
        TypeError,
        RuntimeError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ):
        return _response(id_, code="backend_failed")


def serve(source: BinaryIO, destination: BinaryIO, config: Path, state: Path) -> None:
    while frame := source.readline(INPUT_LIMIT + 1):
        invalid_size = len(frame) > INPUT_LIMIT or not frame.endswith(b"\n")
        reply = (
            _response("", code="invalid_request")
            if invalid_size
            else _handle(frame, config, state)
        )
        payload = json.dumps(reply).encode() + b"\n"
        if len(payload) > OUTPUT_LIMIT:
            payload = (
                json.dumps(_response(reply["id"], code="response_too_large")).encode()
                + b"\n"
            )
        destination.write(payload)
        destination.flush()
        if invalid_size:
            break
