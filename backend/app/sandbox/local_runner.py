# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The runner used when no sandbox mechanism is in play (macOS, a Linux host without the helper, or the admin chose `best_effort`).

This is what notebook kernels and hosted apps always did: a child process of the API under the platform's own OS user, in its own session so one signal
reaches everything it started, with a scrubbed environment. It sets no limits of its own (a preexec hook would also run every library's at-fork handlers
in the API process): a kernel's worker lowers its own resource limits at startup, and the memory and scratch watchdogs are the kernel manager's. It confines
nothing: the process can read what the API's user can read. `app.sandbox.launch` only picks it after logging that, and every run it starts reports
`unit is None`, which is how callers mark a run as unsandboxed.
"""
import os
import signal
import subprocess
from pathlib import Path

from app.sandbox import workspace
from app.sandbox.spec import Exit, SandboxError, Spec


class LocalHandle:
    """A process started in its own session. `kill` and `terminate` signal the whole process group."""

    unit = None

    def __init__(self, proc: subprocess.Popen) -> None:
        self._proc = proc
        self.stdin = proc.stdin
        self.stdout = proc.stdout

    @property
    def pid(self) -> int | None:
        return self._proc.pid

    @property
    def exit(self) -> Exit | None:
        rc = self._proc.poll()
        if rc is None:
            return None
        if rc == 0:
            return Exit(0)
        if rc > 0:
            return Exit(rc, result="exit-code", message=f"The process exited with status {rc}.")
        try:
            name = signal.Signals(-rc).name.removeprefix("SIG")
        except ValueError:
            name = str(-rc)
        return Exit(None, signal=name, result="signal", message=f"The process was ended by signal {name}.")

    def poll(self) -> int | None:
        return self._proc.poll()

    def wait(self, timeout: float | None = None) -> int:
        """The exit code; raises subprocess.TimeoutExpired when the process is still running after `timeout` seconds."""
        return self._proc.wait(timeout)

    def _signal(self, sig: int) -> None:
        try:
            os.killpg(self._proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    def terminate(self) -> None:
        self._signal(signal.SIGTERM)

    def kill(self) -> None:
        self._signal(signal.SIGKILL)

    def close(self) -> None:
        """Kill what is still running, reap it and close the pipes. Safe to call more than once."""
        if self._proc.poll() is None:
            self.kill()
        self._proc.wait()
        for stream in (self.stdin, self.stdout):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass


def run(spec: Spec, log_path: Path | str | None = None) -> LocalHandle:
    """Start `spec.argv` with exactly `spec.env`. With `log_path` the process writes its output straight into that file (appended, never through a
    symlink), so it can outlive the API process that started it; without it the output is a pipe on `handle.stdout`."""
    out = None
    try:
        if log_path is not None:
            out = os.fdopen(workspace.open_regular(log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT), "ab")
        proc = subprocess.Popen(
            spec.argv, cwd=spec.cwd, env=spec.env, stdin=subprocess.PIPE if spec.stdin else subprocess.DEVNULL,
            stdout=out if out is not None else subprocess.PIPE,
            stderr=subprocess.STDOUT if spec.stderr == "merge" else subprocess.DEVNULL,
            start_new_session=True, close_fds=True)
    except OSError as e:
        raise SandboxError(f"The process could not be started: {e.strerror or type(e).__name__}.") from None
    finally:
        if out is not None:
            out.close()  # the child has its own descriptor now
    return LocalHandle(proc)
