"""Retire only the recognized legacy LaunchAgents, retaining their exact plists."""

import os
import plistlib
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from .native_helper import EXECUTABLE, IDENTIFIER
from .operations import OperationGate
from .runtime import HELPER_NAME
from .service import LABEL, ServiceManager


@dataclass(frozen=True)
class OwnedJob:
    label: str
    path: Path
    original: bytes


class LegacyMigration:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.agents = home / "Library/LaunchAgents"

    def _matches(self, label: str, args: object) -> bool:
        if (
            not isinstance(args, list)
            or not args
            or not all(isinstance(a, str) for a in args)
        ):
            return False
        if label == IDENTIFIER:
            return args == [
                str(
                    self.home
                    / "Applications"
                    / HELPER_NAME
                    / "Contents/MacOS"
                    / EXECUTABLE
                )
            ]
        interpreter = self.home / ".local/share/uv/tools/ai-sub-switch/bin/python"
        return args[:3] == [str(interpreter), "-m", "ai_sub_switch.cli"] and args[
            -2:
        ] == ["run", "--live"]

    def inspect(self) -> tuple[OwnedJob, ...]:
        jobs = []
        for label in (LABEL, IDENTIFIER):
            path = self.agents / f"{label}.plist"
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_size > 64 * 1024
            ):
                raise ValueError("Unrecognized legacy LaunchAgent plist")
            original = path.read_bytes()
            data = plistlib.loads(original)
            if (
                not isinstance(data, dict)
                or data.get("Label") != label
                or "Program" in data
                or "EnvironmentVariables" in data
                or not self._matches(label, data.get("ProgramArguments"))
            ):
                raise ValueError("Unrecognized legacy LaunchAgent command")
            jobs.append(OwnedJob(label, path, original))
        return tuple(jobs)

    @staticmethod
    def _loaded_owned(job: OwnedJob, manager: ServiceManager) -> bool:
        if not manager.health()["loaded"]:
            return False
        result = manager._run("print", manager.target)
        actual = re.search(r"^\s*path = (.+)$", result.stdout, re.MULTILINE)
        if result.returncode or actual is None or Path(actual[1]) != job.path:
            raise ValueError("Unrecognized loaded LaunchAgent path")
        return True

    def migrate(self, directory: Path) -> tuple[str, ...]:
        lock = OperationGate(directory / "app-recovery.lock")
        with lock.acquire("legacy service migration"):
            jobs = self.inspect()
            if not jobs:
                return ()
            managers = {
                job.label: ServiceManager([], path=job.path, label=job.label)
                for job in jobs
            }
            loaded = {
                job.label
                for job in jobs
                if self._loaded_owned(job, managers[job.label])
            }
            backup = directory / "legacy-service-backup"
            backup.mkdir(mode=0o700)
            for job in jobs:
                target = backup / job.path.name
                fd = os.open(
                    target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
                )
                with os.fdopen(fd, "wb") as stream:
                    stream.write(job.original)
                    stream.flush()
                    os.fsync(stream.fileno())
            (backup / "loaded.txt").write_text(
                "\n".join(sorted(loaded)), encoding="utf-8"
            )
            stopped: list[OwnedJob] = []
            removed: list[OwnedJob] = []
            try:
                for job in jobs:
                    if job.path.read_bytes() != job.original:
                        raise ValueError("Legacy LaunchAgent changed during migration")
                    manager = managers[job.label]
                    if self._loaded_owned(job, manager):
                        manager.stop()
                        stopped.append(job)
                    if manager.health()["loaded"]:
                        raise RuntimeError("Legacy service is still running")
                for job in jobs:
                    retired = backup / (job.path.name + ".retired")
                    job.path.rename(retired)
                    removed.append(job)
            except BaseException:
                for job in reversed(removed):
                    (backup / (job.path.name + ".retired")).rename(job.path)
                for job in reversed(stopped):
                    manager = managers[job.label]
                    manager._require("bootstrap", manager.domain, str(job.path))
                raise
            return tuple(job.label for job in jobs)
