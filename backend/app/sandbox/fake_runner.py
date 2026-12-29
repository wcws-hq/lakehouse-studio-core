# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A runner that starts nothing, for tests (scripts/check_sandbox.py and any check that wants to see what would have been launched).

One `FakeRunner` can stand in for the helper client (`FakeRunner.helper()`: it answers `ping`, reports a unit name, records `remove`) or for the local
runner (`FakeRunner.local()`: no unit). Install it with `app.sandbox.install(helper=..., local=...)`. Every `Spec` it receives is kept in `launched`, and
each run's output and exit come from a `Script`, so a test can drive the code that reads a kernel's stdout without a process.
"""
import io
import subprocess
from dataclasses import dataclass
from typing import Callable

from app.sandbox.spec import Exit, SandboxError, Spec

ALL_CAPABILITIES = {"namespaces": True, "cgroup_limits": True, "ip_filter": True, "socket_bind_filter": True, "loopback_filter": False, "dynamic_user": True}


@dataclass
class Script:
    stdout: bytes = b""  # what the run prints; the pipe reaches end of file after it
    exit: Exit | None = None  # None: the run stays alive until `kill`, `terminate` or `close`
    code: int = 0


class FakeHandle:
    def __init__(self, spec: Spec, script: Script, unit: str | None) -> None:
        self.spec = spec
        self.unit = unit
        self.stdin = io.BytesIO() if spec.stdin else None
        self.stdout = io.BytesIO(script.stdout)
        self._script = script
        self.exit: Exit | None = script.exit
        self.killed = self.terminated = self.closed = False

    @property
    def pid(self) -> int | None:
        return None

    def poll(self) -> int | None:
        return None if self.exit is None else (-9 if self.exit.code is None else self.exit.code)

    def wait(self, timeout: float | None = None) -> int:
        code = self.poll()
        if code is None:
            raise subprocess.TimeoutExpired("fake", timeout or 0)
        return code

    def terminate(self) -> None:
        self.terminated = True
        self.exit = self.exit or Exit(None, "TERM", "signal", "Ended by SIGTERM.")

    def kill(self) -> None:
        self.killed = True
        self.exit = self.exit or Exit(None, "KILL", "killed", "Ended by SIGKILL.")

    def close(self) -> None:
        self.closed = True
        if self.exit is None:
            self.kill()


class FakeRunner:
    def __init__(self, *, unit: str | None, capabilities: dict[str, bool] | None = None, script: Script | Callable[[Spec], Script] | None = None,
                 ceilings: dict[str, int] | None = None, version: str = "fake-1") -> None:
        self._unit = unit
        self.capabilities = dict(ALL_CAPABILITIES if capabilities is None else capabilities)
        self.ceilings = ceilings
        self.version = version
        self.script = script or Script(stdout=b'{"ready": true}\n')
        self.launched: list[Spec] = []
        self.handles: list[FakeHandle] = []
        self.removed: list[str] = []
        self.pings = 0
        self.down: str | None = None  # a message makes ping and run fail like a helper that does not answer
        self.log_paths: list[str | None] = []

    @classmethod
    def helper(cls, **kw) -> "FakeRunner":
        return cls(unit="lakehouse-sbx-fake", **kw)

    @classmethod
    def local(cls, **kw) -> "FakeRunner":
        return cls(unit=None, **kw)

    def ping(self) -> dict:
        self.pings += 1
        if self.down:
            raise SandboxError(self.down)
        reply: dict = {"ok": True, "v": 1, "helper": self.version, "capabilities": dict(self.capabilities), "config_digest": "fake"}
        if self.ceilings is not None:
            reply["max"] = dict(self.ceilings)
        return reply

    def run(self, spec: Spec, log_path=None) -> FakeHandle:
        if self.down:
            raise SandboxError(self.down)
        self.launched.append(spec)
        self.log_paths.append(None if log_path is None else str(log_path))
        script = self.script(spec) if callable(self.script) else self.script
        handle = FakeHandle(spec, script, self._unit)
        self.handles.append(handle)
        return handle

    def remove(self, path: str) -> None:
        self.removed.append(path)
