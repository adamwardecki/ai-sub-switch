"""Bounded JSON framing for the native app's private engine pipe."""

import json
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import BinaryIO

from .adapters.conductor_codex import verify_managed_executable
from .adapters.managed import managed_binary
from .app_supervisor import RuntimeSupervisor, has_uncertain
from .backends.claude import SAVED_LOGIN_STALE, Cswap, DefaultClaudeBackend
from .backends.codex import BoundCodexBackend
from .catalog import CatalogError, load_codex_catalog
from .config import ConfigError, load_config
from .coordinator import switch_account
from .enrollment import (
    EnrollmentUncertain,
    IdentityChanged,
    LoginMismatch,
    LoginRequired,
    confirm_enrollment,
    read_default_identity,
    repair_enrollment,
)
from .menu_status import menu_status, set_menu_pause
from .operations import BusyError, OperationGate
from .runtime import runtime_paths
from .setup import (
    codex_fallback_status,
    rename_account,
    set_codex_fallback,
)

INPUT_LIMIT = 64 * 1024
OUTPUT_LIMIT = 1024 * 1024
COMMANDS = frozenset(
    {
        "status",
        "diagnostics",
        "accounts.list",
        "accounts.activate",
        "accounts.rename",
        "accounts.repair",
        "enrollment.preview",
        "enrollment.confirm",
        "quota.read",
        "pause",
        "resume",
        "config.validate",
        "codex-fallback.get",
        "codex-fallback.set",
        "recovery.status",
        "recovery.authorize",
        "recovery.start",
        "recovery.standalone",
        "recovery.stop",
        "maintenance.begin",
        "maintenance.end",
    }
)


def _claude_backend() -> DefaultClaudeBackend:
    paths = runtime_paths()
    if not paths.claude_argv:
        raise RuntimeError("Account backend unavailable")
    return DefaultClaudeBackend(
        Cswap(paths.claude_argv, bundled=paths.bundled), Path(paths.claude_argv[0])
    )


def _codex_backend(config):
    """The single configured Codex subscription, or None when not set up."""
    accounts = [a for a in config.accounts if a.enabled and a.provider == "codex"]
    profiles = {
        adapter.codex_profile
        for adapter in config.adapters
        if adapter.enabled and adapter.codex_profile is not None
    }
    if len(accounts) != 1 or accounts[0].organization_id or len(profiles) != 1:
        return None
    try:
        return BoundCodexBackend(
            managed_binary("codex"),
            profiles.pop(),
            accounts[0],
            validate_executable=verify_managed_executable,
        )
    except (OSError, ValueError):
        return None


def _dispatch(
    command: str, args: dict, config: Path, state: Path, supervisor: RuntimeSupervisor
) -> dict:
    if command == "maintenance.begin":
        return {"lease": supervisor.begin_maintenance()}
    if command == "maintenance.end":
        supervisor.end_maintenance(args["lease"])
        return {"released": True}
    if supervisor.maintenance_token and command not in {
        "status",
        "diagnostics",
        "accounts.list",
        "recovery.status",
        "codex-fallback.get",
    }:
        raise BusyError("An update check owns recovery")
    if command == "recovery.status":
        return supervisor.status()
    if command == "recovery.authorize":
        return {"accessibility": supervisor.authorize()}
    if command in {"recovery.start", "recovery.standalone"}:
        supervisor.start(config, standalone=command == "recovery.standalone")
        return supervisor.status()
    if command == "recovery.stop":
        supervisor.stop()
        return supervisor.status()
    if command == "enrollment.preview":
        identity = read_default_identity()
        return {
            "email": identity.email,
            "organization": identity.organization,
            "fingerprint": identity.fingerprint,
        }
    if command in {"accounts.activate", "accounts.repair", "enrollment.confirm"}:
        gate = OperationGate(state.parent / "live.lock", lambda: has_uncertain(state))
        if command == "accounts.repair":
            account = next(
                (
                    item
                    for item in load_config(config).accounts
                    if item.id == args["account_id"] and item.provider == "claude"
                ),
                None,
            )
            if account is None:
                raise ValueError("Unknown account")
            repair_enrollment(
                gate,
                account,
                args["fingerprint"],
                enrolled=lambda: _claude_backend().enrolled(),
            )
        elif command == "accounts.activate":
            account = next(
                (
                    item
                    for item in load_config(config).accounts
                    if item.id == args["account_id"] and item.provider == "claude"
                ),
                None,
            )
            if account is None:
                raise ValueError("Unknown account")
            backend = _claude_backend()
            switch_account(account, backend.binding(account), {"claude": backend}, gate)
            return {"activated": account.id}
        else:
            confirm_enrollment(
                config,
                gate,
                args["fingerprint"],
                args["label"],
                args["acknowledged"],
                enrolled=lambda: _claude_backend().enrolled(),
            )
        return menu_status(config, state)
    if command == "config.validate":
        load_config(config)
        return {"valid": True}
    if command == "codex-fallback.get":
        status = (
            codex_fallback_status(load_config(config))
            if config.exists()
            else {"enabled": False, "configured": False, "model": None}
        )
        try:
            catalog = load_codex_catalog()
        except CatalogError:
            return {**status, "models": [], "default_model": None}
        return {
            **status,
            "models": [
                {
                    "id": model.id,
                    "label": model.label,
                    "effort": catalog.effort_labels.get(
                        model.default_effort, model.default_effort
                    ),
                }
                for model in catalog.selectable()
            ],
            "default_model": catalog.default_model,
        }
    if command == "codex-fallback.set":
        with supervisor.edit_policy(config):
            return set_codex_fallback(config, **args)
    if command == "quota.read":
        if not config.exists():
            return {"accounts": []}
        loaded = load_config(config)
        accounts = tuple(a for a in loaded.accounts if a.provider == "claude")
        readings = _claude_backend().usage_many(accounts) if accounts else {}
        codex = _codex_backend(loaded)
        if codex is not None:
            try:
                readings[codex.account.id] = codex.usage(codex.account, codex.binding())
            except (OSError, ValueError, json.JSONDecodeError):
                pass
            accounts += (codex.account,)
        return {
            "accounts": [
                {
                    "id": account.id,
                    "label": account.label[:100],
                    "state": snapshot.state if snapshot else "unknown",
                    # Sign-in health apart from capacity: "required" needs a
                    # Claude Code /login; "stale" means Claude Code is signed
                    # in and only the saved copy needs accounts.repair.
                    "login": "required"
                    if snapshot and snapshot.state == "reauth"
                    else "stale"
                    if snapshot and snapshot.reason == SAVED_LOGIN_STALE
                    else "ok",
                    "five_hour_pct": snapshot.five_hour_pct if snapshot else None,
                    "seven_day_pct": snapshot.seven_day_pct if snapshot else None,
                    "resets_at": snapshot.resets_at.isoformat()
                    if snapshot and snapshot.resets_at
                    else None,
                }
                for account in accounts[:100]
                for snapshot in (readings.get(account.id),)
            ]
        }
    if command == "accounts.rename":
        with OperationGate(state.parent / "operation.lock").acquire("rename account"):
            rename_account(config, args["account_id"], args["label"].strip())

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


def _valid_args(command: str, args: object) -> bool:
    if not isinstance(args, dict):
        return False
    if command == "enrollment.confirm":
        return (
            args.keys() == {"fingerprint", "label", "acknowledged"}
            and isinstance(args["fingerprint"], str)
            and isinstance(args["label"], str)
            and args["acknowledged"] is True
        )
    if command == "maintenance.end":
        return args.keys() == {"lease"} and isinstance(args["lease"], str)
    if command == "codex-fallback.set":
        return type(args.get("enabled")) is bool and (
            args.keys() == {"enabled"}
            or (
                args["enabled"]
                and args.keys() == {"enabled", "model"}
                and isinstance(args["model"], str)
            )
            or (
                args["enabled"]
                and args.keys() == {"enabled", "email", "profile", "models", "model"}
                and all(
                    isinstance(args[key], str)
                    for key in ("email", "profile", "models", "model")
                )
            )
        )
    if command in {"recovery.start", "recovery.standalone"}:
        return args == {"acknowledged": True} and args["acknowledged"] is True
    if command == "accounts.activate":
        return (
            args.keys() == {"account_id", "acknowledged"}
            and isinstance(args["account_id"], str)
            and args["acknowledged"] is True
        )
    if command == "accounts.repair":
        return (
            args.keys() == {"account_id", "fingerprint"}
            and isinstance(args["account_id"], str)
            and isinstance(args["fingerprint"], str)
        )
    if command == "accounts.rename":
        return (
            args.keys() == {"account_id", "label"}
            and isinstance(args["account_id"], str)
            and isinstance(args["label"], str)
            and 0 < len(args["label"].strip()) <= 100
            and args["label"].strip().isprintable()
        )
    return not args


def _handle(
    frame: bytes, config: Path, state: Path, supervisor: RuntimeSupervisor
) -> dict:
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
        or not _valid_args(command, request["args"])
    ):
        return _response(id_, code="invalid_request")
    try:
        return _response(
            id_, _dispatch(command, request["args"], config, state, supervisor)
        )
    except BusyError:
        return _response(id_, code="busy")
    except LoginRequired:
        return _response(id_, code="login_required")
    except LoginMismatch:
        return _response(id_, code="login_mismatch")
    except IdentityChanged:
        return _response(id_, code="identity_changed")
    except EnrollmentUncertain:
        return _response(id_, code="uncertain")
    except ConfigError:
        if command == "codex-fallback.set":
            return _response(id_, code="codex_setup_invalid")
        return _response(id_, code="backend_failed")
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
    supervisor = RuntimeSupervisor(runtime_paths(), state)
    stop_watching = supervisor.watch()
    try:
        while frame := source.readline(INPUT_LIMIT + 1):
            invalid_size = len(frame) > INPUT_LIMIT or not frame.endswith(b"\n")
            with supervisor.lock:
                reply = (
                    _response("", code="invalid_request")
                    if invalid_size
                    else _handle(frame, config, state, supervisor)
                )
            payload = json.dumps(reply).encode() + b"\n"
            if len(payload) > OUTPUT_LIMIT:
                payload = (
                    json.dumps(
                        _response(reply["id"], code="response_too_large")
                    ).encode()
                    + b"\n"
                )
            destination.write(payload)
            destination.flush()
            if invalid_size:
                break
    finally:
        stop_watching()
        with supervisor.lock:
            supervisor.close()
