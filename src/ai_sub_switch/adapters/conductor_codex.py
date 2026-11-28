"""Verify the subscription of a specific, empty local Conductor Codex draft."""

import ctypes
import os
import plistlib
import sqlite3
import stat
import struct
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..backends.codex import BoundCodexBackend
from ..contracts import Binding
from ..domain import Account
from .conductor import Conductor

APP = Path("/Applications/Conductor.app")
DATA = Path.home() / "Library/Application Support/com.conductor.app"
MANAGED_CODEX = DATA / "agent-binaries/codex/0.169.0/codex"
LAUNCH_ANCESTORS = (
    DATA / "bin/.internal/conductor-runtime",
    APP / "Contents/Resources/conductor-native-server",
    APP / "Contents/MacOS/Conductor",
)
ALLOWED_OVERRIDE_KEYS = {
    "hooks",
    "mcp_servers.conductor.url",
    "mcp_servers.conductor.bearer_token_env_var",
    "mcp_servers.conductor.tool_timeout_sec",
}
ALLOWED_CODEX_ENV = {
    "CODEX_HOME",
    "CODEX_WORKING_DIR",
    "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
}


@dataclass(frozen=True)
class DraftLaunch:
    pid: int
    started_ns: int
    executable: Path
    profile: Path
    workspace_directory: Path
    conductor_pid: int = 0


@dataclass(frozen=True)
class VerifiedDraft:
    binding: Binding
    launch: DraftLaunch
    files: tuple

    def witness(self) -> dict:
        return {
            "conductor": self.launch.conductor_pid,
            "codex": self.launch.pid,
            "started": self.launch.started_ns // 10**9,
            "expires": int(self.binding.verified_at.timestamp()) + 15,
            "profile": str(self.launch.profile),
            "files": [
                [str(value) for value in entry] if entry is not None else None
                for entry in self.files
            ],
        }


def _process_table() -> dict[int, tuple[int, str, Path]]:
    output = subprocess.check_output(
        ["/bin/ps", "-axo", "pid=,ppid=,lstart=,comm="],
        text=True,
        env={**os.environ, "LC_ALL": "C"},
        timeout=3,
    )
    table = {}
    for line in output.splitlines():
        fields = line.split(maxsplit=7)
        if len(fields) == 8:
            pid, parent, *started, command = fields
            table[int(pid)] = int(parent), " ".join(started), Path(command)
    return table


def _launch_arguments(pid: int) -> tuple[list[str], dict[str, str]]:
    # macOS KERN_PROCARGS2 gives the actual exec arguments and environment.
    # The environment may contain credentials. It stays in memory and is
    # never passed to a new process, serialized or included in a diagnostic.
    library = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, pid)
    buffer = ctypes.create_string_buffer(2**20)
    size = ctypes.c_size_t(len(buffer))
    if library.sysctl(mib, len(mib), buffer, ctypes.byref(size), None, 0):
        raise OSError("Could not read Codex launch metadata")
    argc = struct.unpack_from("i", buffer.raw)[0]
    data = buffer.raw[4 : size.value]
    entries = data[data.index(b"\0") :].lstrip(b"\0").split(b"\0")
    args = [os.fsdecode(value) for value in entries[:argc]]
    environment = {}
    for entry in entries[argc:]:
        if b"=" in entry:
            name, value = entry.split(b"=", 1)
            key = os.fsdecode(name)
            if key in environment:
                raise ValueError("Ambiguous launch environment")
            environment[key] = os.fsdecode(value)
    return args, environment


def _matches_supported_launch(args: list[str], env: dict[str, str]) -> bool:
    if len(args) < 4 or args[-3:] != ["app-server", "--listen", "stdio://"]:
        return False
    overrides = args[1:-3]
    if len(overrides) % 2 or any(
        flag not in {"-c", "--config"}
        or setting.partition("=")[0] not in ALLOWED_OVERRIDE_KEYS
        for flag, setting in zip(overrides[::2], overrides[1::2], strict=True)
    ):
        return False
    return not any(
        key.startswith(("OPENAI_", "AI_GATEWAY_", "CHATGPT_", "XDG_"))
        or (key.startswith("CODEX_") and key not in ALLOWED_CODEX_ENV)
        or key == "ACCESS_TOKEN"
        for key in env
    )


def _verify_signature(path: Path, identifier: str, team: str) -> None:
    requirement = (
        f'=identifier "{identifier}" and anchor apple generic '
        f'and certificate leaf[subject.OU] = "{team}"'
    )
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--strict", "-R", requirement, str(path)],
        check=True,
        capture_output=True,
        timeout=8,
    )


def verify_managed_executable(path: Path) -> None:
    if path != MANAGED_CODEX or path.resolve(strict=True) != path:
        raise ValueError("Unsupported managed Codex executable")
    _verify_signature(path, "codex", "2DC432GLL2")


def _uses_root_directory(pid: int) -> bool:
    result = subprocess.run(
        ["/usr/sbin/lsof", "-n", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
        check=False,
        text=True,
        capture_output=True,
        timeout=3,
    )
    return result.returncode == 0 and [
        line for line in result.stdout.splitlines() if line.startswith("n")
    ] == ["n/"]


def locate_draft(workspace: str, session: str) -> DraftLaunch | None:
    if sys.platform != "darwin":
        return None
    with (APP / "Contents/Info.plist").open("rb") as stream:
        if plistlib.load(stream).get("CFBundleShortVersionString") != "0.100.0":
            return None
    table = _process_table()
    candidates = []
    for pid, (parent, started, executable) in table.items():
        if executable != MANAGED_CODEX:
            continue
        for ancestor in LAUNCH_ANCESTORS:
            if parent not in table or table[parent][2] != ancestor:
                break
            ancestor_pid = parent
            parent = table[parent][0]
        else:
            args, env = _launch_arguments(pid)
            if (
                env.get("CONDUCTOR_WORKSPACE_ID") != workspace
                or env.get("CONDUCTOR_SESSION_ID") != session
            ):
                continue
            if not _matches_supported_launch(args, env) or env.get("HOME") != str(
                Path.home()
            ):
                return None
            profile = Path(env.get("CODEX_HOME", str(Path.home() / ".codex")))
            workdir = Path(env.get("CODEX_WORKING_DIR", ""))
            if not profile.is_absolute() or not workdir.is_absolute():
                return None
            started_ns = (
                int(time.mktime(time.strptime(started, "%a %b %d %H:%M:%S %Y"))) * 10**9
            )
            candidates.append(
                DraftLaunch(
                    pid,
                    started_ns,
                    executable.resolve(strict=True),
                    profile.resolve(strict=True),
                    workdir.resolve(strict=True),
                    ancestor_pid,
                )
            )
    if len(candidates) != 1 or not _uses_root_directory(candidates[0].pid):
        return None
    _verify_signature(APP, "com.conductor.app", "27XN666UJ7")
    verify_managed_executable(candidates[0].executable)
    return candidates[0]


def _profile_snapshot(launch: DraftLaunch) -> tuple | None:
    profile = launch.profile
    config_path = profile / "config.toml"
    for directory in (launch.workspace_directory, *launch.workspace_directory.parents):
        workspace_config = directory / ".codex/config.toml"
        if workspace_config.exists() and workspace_config.resolve() != config_path:
            return None
    if any(
        path.exists()
        for path in (
            Path("/etc/codex/config.toml"),
            Path("/Library/Application Support/OpenAI/Codex/config.toml"),
        )
    ):
        return None
    snapshot = []
    for path in (profile / "auth.json", config_path):
        if path == config_path and not path.exists() and not path.is_symlink():
            snapshot.append(None)
            continue
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or max(info.st_ctime_ns, info.st_mtime_ns) >= launch.started_ns
        ):
            return None
        snapshot.append((info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns))
    if snapshot[1] is not None:
        with config_path.open("rb") as stream:
            data = stream.read(1_048_577)
        if len(data) > 1_048_576:
            return None
        config = tomllib.loads(data.decode())
        if (
            config.get("model_provider", "openai") != "openai"
            or config.get("cli_auth_credentials_store", "file") != "file"
            or any(
                config.get(key)
                for key in (
                    "model_providers",
                    "profile",
                    "profiles",
                    "chatgpt_base_url",
                    "openai_base_url",
                    "forced_chatgpt_workspace_id",
                    "forced_login_method",
                )
            )
        ):
            return None
    return tuple(snapshot)


def verify_draft(
    observer: Conductor,
    workspace: str,
    session: str,
    account: Account,
    executable: Path,
    profile: Path,
) -> VerifiedDraft | None:
    """Resolve the exact idle draft, read its configured profile and recheck it."""
    if not account.enabled or account.provider != "codex" or account.organization_id:
        return None
    try:
        workdir = observer.codex_draft_workspace(workspace, session)
        if workdir is None:
            return None
        launch = locate_draft(workspace, session)
        if (
            launch is None
            or launch.workspace_directory != workdir
            or not executable.is_absolute()
            or not profile.is_absolute()
            or launch.executable != executable.resolve(strict=True)
            or launch.profile != profile.resolve(strict=True)
        ):
            return None
        snapshot = _profile_snapshot(launch)
        if snapshot is None:
            return None
        backend = BoundCodexBackend(
            launch.executable,
            launch.profile,
            account,
            workspace_directory=workdir,
        )
        binding = backend.binding()
        if (
            backend.active(binding.scope_id) != account.id
            or observer.codex_draft_workspace(workspace, session) != workdir
            or locate_draft(workspace, session) != launch
            or _profile_snapshot(launch) != snapshot
        ):
            return None
        return VerifiedDraft(backend.binding(), launch, snapshot)
    except (
        OSError,
        ValueError,
        RuntimeError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ):
        return None


def verify_draft_binding(
    observer: Conductor,
    workspace: str,
    session: str,
    account: Account,
    executable: Path,
    profile: Path,
) -> Binding | None:
    draft = verify_draft(observer, workspace, session, account, executable, profile)
    return draft.binding if draft is not None else None
