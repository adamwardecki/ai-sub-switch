"""Constrained IPC to the independently signed Accessibility helper."""

import ctypes
import hashlib
import json
import os
import socket
import struct
import subprocess
from pathlib import Path
from time import monotonic
from uuid import UUID

from .contracts import PreparedAction
from .errors import DesktopUnavailable
from .runtime import ROOT

IDENTIFIER = "com.ai-sub-switch.helper"
EXECUTABLE = "RecoveryHelper"


def decode_response(data, *, expected_version=1):
    if len(data) > 16384:
        raise RuntimeError("Helper response exceeds limit")
    try:
        response = json.loads(data)
    except ValueError:
        raise RuntimeError("Invalid native helper response") from None
    if (
        not isinstance(response, dict)
        or type(response.get("version")) is not int
        or response["version"] != expected_version
        or type(response.get("ok")) is not bool
    ):
        raise RuntimeError("Unsupported native helper response")
    if not response["ok"]:
        raise RuntimeError(response.get("error", "Native helper refused recovery"))
    return response


def verify_app(app, requirement):
    subprocess.run(
        [
            "/usr/bin/codesign",
            "--verify",
            "--strict",
            "--deep",
            "-R",
            "=" + requirement,
            str(app),
        ],
        capture_output=True,
        check=True,
        timeout=15,
    )


class HelperClient:
    def __init__(self, *, app: Path, requirement: str):
        self.path = ROOT / "helper.sock"
        self.app = app
        self.requirement = requirement

    def _verify_peer(self, connection):
        pid = struct.unpack("i", connection.getsockopt(0, 2, 4))[0]  # LOCAL_PEERPID
        library = ctypes.CDLL("/usr/lib/libproc.dylib")
        library.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        library.proc_pidpath.restype = ctypes.c_int
        buffer = ctypes.create_string_buffer(4096)
        if library.proc_pidpath(pid, buffer, len(buffer)) <= 0:
            raise RuntimeError("Cannot identify native helper process")
        executable = Path(os.fsdecode(buffer.value))
        if executable.resolve() != (self.app / "Contents/MacOS" / EXECUTABLE).resolve():
            raise RuntimeError("Refusing a response from an unexpected helper process")
        verify_app(self.app, self.requirement)

    def request(self, **payload):
        version = payload.pop("version", 1)
        if type(version) is not int or version not in {1, 2}:
            raise RuntimeError("Unsupported native helper request")
        request = json.dumps({"version": version, **payload}).encode() + b"\n"
        if len(request) > 16385:
            raise RuntimeError("Helper request exceeds limit")
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(30 if version == 2 else 15)
                connection.connect(str(self.path))
                self._verify_peer(connection)
                connection.sendall(request)
                response = bytearray()
                while b"\n" not in response:
                    block = connection.recv(4096)
                    if not block:
                        raise RuntimeError(
                            "Helper disconnected; inspect the recovery before retrying"
                        )
                    response.extend(block)
                    if len(response) > 16385:
                        raise RuntimeError("Helper response exceeds limit")
                if response[-1:] != b"\n" or b"\n" in response[:-1]:
                    raise RuntimeError("Invalid helper response framing")
                return decode_response(response[:-1], expected_version=version)
        except OSError as exc:
            raise RuntimeError(
                "Native helper is unavailable; start recovery in the app"
            ) from exc


class NativeDesktop:
    def __init__(self, client):
        self.client = client
        self.error = None
        self._cached = {}
        self._until = 0

    def status(self, fresh=False):
        if fresh or monotonic() >= self._until:
            try:
                self._cached = self.client.request(command="status")
                self.error = None
            except (
                RuntimeError,
                OSError,
                ValueError,
                subprocess.SubprocessError,
            ) as exc:
                self._cached = {}
                self.error = str(exc)
            self._until = monotonic() + 0.5
        return self._cached

    def session_state(self):
        return self.status().get("session_state", "unknown")

    def unlocked(self):
        return self.session_state() == "unlocked"

    def trusted(self):
        return self.status().get("accessibility_trusted") is True

    def require(self):
        self.status(fresh=True)
        if self.error:
            raise DesktopUnavailable(self.error)
        if not self.unlocked():
            raise DesktopUnavailable("Waiting for an unlocked desktop")
        if not self.trusted():
            raise DesktopUnavailable(
                "Grant Accessibility to AI Subscription Switcher Helper in the app's Settings"
            )

    def front(self):
        self.require()
        if not self.status().get("front_conductor"):
            raise DesktopUnavailable("Waiting for Conductor to be the foreground app")
        return self.status()["pid"]


class NativeHandoff:
    def __init__(self, desktop):
        self.desktop = desktop

    def _retry(self, command, turn):
        return self.desktop.client.request(
            command=command,
            workspace=turn.workspace_id,
            session=turn.session_id,
            turn=turn.turn_id,
            model=turn.source.model,
            effort=turn.source.effort,
        )

    def prepare_retry(self, turn):
        self._retry("prepare-retry", turn)

    def restart_retry(self, turn):
        self._retry("restart-retry", turn)

    def submit_retry(self, turn):
        self._retry("retry", turn)

    def _continuation(self, phase, turn, intent, **fields):
        key = intent.key
        model = intent.candidate.model
        if (
            (turn.workspace_id, turn.session_id, turn.turn_id)
            != (key.workspace_id, key.session_id, key.turn_id)
            or model.provider not in {"claude", "codex"}
            or model.provider == turn.source.provider
            or intent.candidate.action != "continue_new_chat"
        ):
            raise ValueError("Invalid continuation request")
        binding = intent.candidate.binding
        reference = hashlib.sha256(
            json.dumps(
                [
                    binding.provider,
                    binding.account_id,
                    binding.scope_id,
                    str(binding.executable),
                    binding.profile,
                ]
            ).encode()
        ).hexdigest()
        return self.desktop.client.request(
            version=2,
            command="conductor.continue_new_chat",
            phase=phase,
            workspace=key.workspace_id,
            session=key.session_id,
            turn=key.turn_id,
            model=turn.source.model,
            effort=turn.source.effort,
            source_event=turn.event_id,
            source_harness=turn.source.provider,
            target_harness=model.provider,
            intent=intent.id,
            binding=reference,
            target_model=model.model,
            target_effort=model.effort,
            **fields,
        )

    def prepare_continuation(self, turn, intent):
        response = self._continuation("prepare", turn, intent)
        destination = response.get("destination")
        if (
            not isinstance(destination, str)
            or str(UUID(destination)) != destination
            or destination == turn.session_id
        ):
            raise ValueError("Missing verified destination chat")
        return PreparedAction(intent.id, destination)

    def submit_continuation(self, turn, intent, prepared, witness):
        fields = {"destination": prepared.destination_session}
        # Only a Codex destination has a bound profile to witness; Claude runs
        # on the shared login, which the adapter checks right before Send.
        if intent.candidate.model.provider == "codex":
            if witness is None:
                raise ValueError("A Codex continuation needs a witness")
            fields["witness"] = witness
        elif witness is not None:
            raise ValueError("A Claude continuation takes no witness")
        self._continuation("send", turn, intent, **fields)

    def continuation_state(self, intent):
        key = intent.key
        response = self.desktop.client.request(
            version=2,
            command="conductor.reconcile",
            intent=intent.id,
            workspace=key.workspace_id,
            session=key.session_id,
            turn=key.turn_id,
        )
        ledger = response.get("ledger")
        if not isinstance(ledger, dict) or ledger.keys() - {"phase", "destination"}:
            raise ValueError("Invalid continuation ledger")
        phase, destination = ledger.get("phase"), ledger.get("destination")
        if not isinstance(phase, str) or phase not in {
            "unstarted",
            "creating",
            "prepared",
            "submitting",
        }:
            raise RuntimeError("Invalid continuation phase")
        if phase in {"prepared", "submitting"}:
            if (
                not isinstance(destination, str)
                or str(UUID(destination)) != destination
                or destination == key.session_id
            ):
                raise RuntimeError("Invalid continuation destination")
        elif destination is not None:
            raise RuntimeError("Unexpected continuation destination")
        return phase, destination
