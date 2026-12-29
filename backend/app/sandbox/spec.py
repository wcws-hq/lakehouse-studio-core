# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The contract between the code that wants to run user code (notebook kernels and job Python tasks, hosted apps, pip) and the runners that confine it.

A caller builds a `Spec` and hands it to `app.sandbox.launch`. The policy layer (`policy.py`) fills in the limits and the network rule from the admin's
settings; a runner (`systemd_runner.py` on the Linux server, `local_runner.py` when no sandbox is available and the admin allows that, a fake in tests)
starts the process and returns a `Handle`. Nothing in here touches the operating system, so every part is testable on a laptop.

`to_wire()` is the exact JSON object the privileged helper receives (deploy/sandbox/lakehouse-sandbox-helper validates it again; it trusts nothing here).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import BinaryIO, Literal, Protocol

Kind = Literal["kernel", "app", "pip"]  # job Python tasks and job notebook tasks run as kernels
Network = Literal["egress", "none"]
# egress: outbound connections allowed except the platform's loopback services, link-local and cloud metadata addresses, this host's own addresses
#         and the admin's blocked ranges. A kernel or pip never gets loopback at all (it reaches the API through the unix socket bridge, pip the
#         index through the package proxy); an app keeps loopback because it serves on it and calls the API there.
# none:   no network. A kernel and pip run in an empty network namespace; an app keeps loopback only.
WIRE_VERSION = 1


@dataclass(frozen=True)
class Limits:
    memory_mb: int = 4096  # MemoryMax of the whole unit; swap is 0
    tasks: int = 256  # TasksMax: processes plus threads
    cpu_percent: int = 200  # CPUQuota (100 = one core)
    runtime_seconds: int = 0  # RuntimeMaxSec; 0 = no limit (kernels are ended by the manager's idle and cell timeouts)
    open_files: int = 1024  # LimitNOFILE
    file_mb: int = 512  # LimitFSIZE: largest single file
    scratch_mb: int = 2048  # not enforced by systemd: the platform's watchdog stops a run whose workspace grows beyond it


@dataclass(frozen=True)
class Spec:
    kind: Kind
    name: str  # [a-z0-9-]{1,40}: a readable suffix of the unit name (notebook id, app id, run id); the helper adds a random part
    argv: list[str]  # argv[0] is an absolute path to an interpreter or executable that the helper allows (the platform Python, /usr/bin/...)
    cwd: str  # absolute, inside one of `rw` or `ro`
    env: dict[str, str]  # already scrubbed and layered by the caller; the unit starts with nothing else
    rw: list[str] = field(default_factory=list)  # directories the process may write: its own workspace only, each under <data root>/sandbox/
    ro: list[str] = field(default_factory=list)  # directories (or files) it may read in addition to the system: Python environment, package env, workspace file snapshot
    network: Network = "egress"
    limits: Limits = field(default_factory=Limits)
    listen_port: int | None = None  # apps: the one TCP port it may bind (SocketBindAllow); every other bind is denied
    block_cidrs: list[str] = field(default_factory=list)  # extra destinations to deny on top of the built-in list
    stdin: bool = True  # pipe stdin (a kernel's requests); False connects it to /dev/null
    stderr: Literal["merge", "discard"] = "merge"  # "discard": a kernel keeps its protocol on stdout only

    def to_wire(self) -> dict:
        return {"v": WIRE_VERSION, "op": "run", "spec": asdict(self)}


@dataclass(frozen=True)
class Exit:
    """How a run ended, as reported by the runner."""
    code: int | None  # exit status, None when a signal ended it
    signal: str | None = None  # "KILL", "XCPU", ...
    result: str = "success"  # success | exit-code | signal | oom-kill | timeout | resources | start-failed | killed
    message: str = ""  # a plain sentence for the admin or the user; never process output


class Handle(Protocol):
    """A started process. The streams are binary; wrap `stdout` in io.TextIOWrapper for line protocols."""
    stdin: BinaryIO | None
    stdout: BinaryIO | None  # with stderr="merge" this carries stderr too
    unit: str | None  # the systemd unit (None for the local runner)
    exit: Exit | None  # set when the process has ended

    @property
    def pid(self) -> int | None: ...
    def poll(self) -> int | None: ...  # exit code (negative = signal) once ended, else None
    def wait(self, timeout: float | None = None) -> int: ...
    def terminate(self) -> None: ...  # SIGTERM to the unit / process group
    def kill(self) -> None: ...  # SIGKILL to everything the run started
    def close(self) -> None: ...  # release descriptors and threads; kills when still running


class SandboxError(Exception):
    """A run cannot start. `str(e)` is the sentence shown to the person (and to the admin on the Settings page)."""


class SandboxRefused(SandboxError):
    """The admin setting `execution_sandbox` is `required` (or `auto` with the mechanism installed) and the sandbox cannot confine this run."""
