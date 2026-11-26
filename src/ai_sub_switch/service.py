"""Per-user launchd lifecycle. State and credentials belong to the runner."""

import os
import plistlib
import re
import subprocess
import tempfile
from pathlib import Path

LABEL = "com.ai-sub-switch.agent"


class ServiceManager:
    def __init__(self, command, path=None, runner=subprocess.run, label=LABEL):
        self.command = command
        self.label = label
        self.path = path or Path.home() / "Library/LaunchAgents" / f"{label}.plist"
        self.runner = runner
        self.domain = f"gui/{os.getuid()}"
        self.target = f"{self.domain}/{label}"

    def _run(self, *arguments):
        return self.runner(
            ["/bin/launchctl", *arguments],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    def health(self):
        result = self._run("print", self.target)
        if result.returncode:
            if "Could not find service" in result.stderr:
                return {"installed": self.path.exists(), "loaded": False, "pid": None}
            raise RuntimeError(f"Cannot inspect service: {result.stderr.strip()}")
        pid = re.search(r"\bpid = (\d+)", result.stdout)
        return {
            "installed": self.path.exists(),
            "loaded": True,
            "pid": int(pid[1]) if pid else None,
        }

    def _require(self, *arguments):
        result = self._run(*arguments)
        if result.returncode:
            raise RuntimeError(
                f"launchctl {arguments[0]} failed: {result.stderr.strip()}"
            )

    def install(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = plistlib.dumps(
            {
                "Label": self.label,
                "ProgramArguments": self.command,
                "RunAtLoad": True,
                "KeepAlive": True,
                "ThrottleInterval": 30,
                "LimitLoadToSessionType": "Aqua",
                "ProcessType": "Background",
            }
        )
        fd, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".aisub-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def start(self):
        if self.health()["loaded"]:
            return
        self.install()
        self._require("bootstrap", self.domain, str(self.path))

    def stop(self):
        if self.health()["loaded"]:
            self._require("bootout", self.target)

    def restart(self):
        self.stop()
        self.start()

    def uninstall(self):
        self.stop()
        self.path.unlink(missing_ok=True)
