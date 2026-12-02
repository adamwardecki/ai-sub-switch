"""Cross-process ownership for operations affecting recovery or credentials."""

import fcntl
import os
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from uuid import uuid4


class BusyError(RuntimeError):
    """Another operation owns the mutation gate."""


class OperationGate:
    def __init__(
        self, path: Path, has_uncertain: Callable[[], bool] | None = None
    ) -> None:
        self.path = path
        self.has_uncertain = has_uncertain
        self._lease: tuple[str, int] | None = None
        self._lease_lock = Lock()

    def _enter(self, kind: str) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(
            self.path,
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        )
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise RuntimeError("Operation lock must be an owned regular file")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BusyError(f"Another operation blocks {kind}") from None
        except BaseException:
            os.close(fd)
            raise
        return fd

    @contextmanager
    def acquire(self, kind: str) -> Iterator[None]:
        fd = self._enter(kind)
        try:
            yield
        finally:
            os.close(fd)

    def begin_maintenance(self) -> str:
        with self._lease_lock:
            fd = self._enter("maintenance")
            try:
                if self.has_uncertain is not None and self.has_uncertain():
                    raise BusyError("Recovery has an uncertain submission")
                token = uuid4().hex
                self._lease = token, fd
            except BaseException:
                os.close(fd)
                raise
            return token

    def end_maintenance(self, lease: str) -> None:
        with self._lease_lock:
            if self._lease is None or self._lease[0] != lease:
                raise ValueError("Invalid maintenance lease")
            _, fd = self._lease
            self._lease = None
            os.close(fd)
