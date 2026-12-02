"""Constrained IPC to the independently signed Accessibility helper."""

import ctypes
import hashlib
import json
import os
import plistlib
import shutil
import socket
import struct
import subprocess
import tempfile
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID

from .contracts import PreparedAction
from .errors import DesktopUnavailable
from .service import ServiceManager

ROOT = Path.home() / "Library/Application Support/ai-sub-switch"
APP = Path.home() / "Applications/AI Subscription Switcher Helper.app"
IDENTIFIER = "com.ai-sub-switch.helper"
EXECUTABLE = "RecoveryHelper"
BASE_REQUIREMENT = f'identifier "{IDENTIFIER}" and anchor apple generic'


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


def inspect_app(app):
    with (app / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if (
        info.get("CFBundleIdentifier") != IDENTIFIER
        or info.get("CFBundleExecutable") != EXECUTABLE
    ):
        raise RuntimeError("This is not the AI Subscription Switcher Helper app")
    verify_app(app, BASE_REQUIREMENT)
    result = subprocess.run(
        ["/usr/bin/codesign", "-d", "-r-", str(app)],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    requirement = next(
        (
            line.removeprefix("designated => ")
            for line in (result.stdout + "\n" + result.stderr).splitlines()
            if line.startswith("designated => ")
        ),
        None,
    )
    if not requirement:
        raise RuntimeError("Cannot determine the helper's signing identity")
    return requirement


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


def helper_manager():
    return ServiceManager([str(APP / "Contents/MacOS" / EXECUTABLE)], label=IDENTIFIER)


def installed_requirement():
    with (ROOT / "helper-install.json").open() as stream:
        data = json.load(stream)
    requirement = data.get("requirement")
    if not isinstance(requirement, str) or not requirement:
        raise RuntimeError("Helper installation has no signing identity")
    return requirement


def start_helper():
    try:
        verify_app(APP, installed_requirement())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise RuntimeError(
            "Install the signed helper with aisub helper install APP_PATH"
        ) from exc
    helper_manager().start()
    wait_for_helper()


def wait_for_helper():
    deadline = monotonic() + 30
    while True:
        try:
            return HelperClient().request(command="status")
        except (RuntimeError, OSError, subprocess.SubprocessError):
            if monotonic() >= deadline:
                raise RuntimeError(
                    "Native helper did not become ready; inspect aisub helper status"
                ) from None
            sleep(0.2)


def install_helper(source):
    source = source.expanduser().resolve()
    requirement = inspect_app(source)
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    APP.parent.mkdir(parents=True, exist_ok=True)
    if source == APP.resolve():
        raise RuntimeError("Choose the built helper app, not the installed copy")
    manager = helper_manager()
    was_loaded = manager.health()["loaded"]
    with tempfile.TemporaryDirectory(
        prefix=".aisub-helper-", dir=APP.parent
    ) as temporary:
        staged = Path(temporary) / APP.name
        shutil.copytree(source, staged, symlinks=True)
        verify_app(staged, requirement)
        if APP.exists():
            inspect_app(APP)
        manager.stop()
        backup = Path(temporary) / "previous.app"
        manifest = ROOT / "helper-install.json"
        original = manifest.read_bytes() if manifest.exists() else None
        if APP.exists():
            # Refuse to replace an unrelated application at this path.
            inspect_app(APP)
            APP.rename(backup)
        try:
            staged.rename(APP)
            fd, name = tempfile.mkstemp(prefix=".helper-install-", dir=ROOT)
            with os.fdopen(fd, "w") as stream:
                json.dump({"requirement": requirement}, stream)
            os.replace(name, manifest)
            manager.start()
            wait_for_helper()
        except Exception:
            manager.stop()
            if APP.exists():
                shutil.rmtree(APP)
            if backup.exists():
                backup.rename(APP)
            if original is not None:
                manifest.write_bytes(original)
            else:
                manifest.unlink(missing_ok=True)
            if was_loaded:
                manager.start()
            raise


class HelperClient:
    def __init__(self, *, app=None, requirement=None):
        self.path = ROOT / "helper.sock"
        self.app = app or APP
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
        verify_app(self.app, self.requirement or installed_requirement())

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
                "Native helper is unavailable; run aisub helper start and aisub helper status"
            ) from exc


class NativeDesktop:
    def __init__(self, client=None):
        self.client = client or HelperClient()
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
                "Grant Accessibility to AI Subscription Switcher Helper; run aisub helper authorize"
            )

    def front(self):
        self.require()
        if not self.status().get("front_conductor"):
            raise DesktopUnavailable("Waiting for Conductor to be the foreground app")
        return self.status()["pid"]


class NativeHandoff:
    supports_model_change = False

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
            or model.provider != "codex"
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
        self._continuation(
            "send",
            turn,
            intent,
            destination=prepared.destination_session,
            witness=witness,
        )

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

    def prepare(self, *args):
        raise RuntimeError(
            "The native helper supports same-chat Retry only; model/provider handoffs are disabled"
        )

    def submit(self, *args):
        raise RuntimeError("The native helper cannot submit arbitrary messages")
