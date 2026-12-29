# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The local serverless worker: one detached process per local cluster. Standard library only.

Usage: local_worker.py --dir <cluster dir> --python <venv python> --idle-seconds <n>

The API and the worker talk through the cluster directory, so the worker survives an API restart or reload:

  worker.json        pid, state (up | stopped | down), heartbeat, idle clock, exit reason. Written by the worker only.
  inbox/<run id>     a trigger file the API drops once jobs/<run id>/ (spec.json and project) is complete.
  jobs/<run id>/     output.log (the task log, written while it runs), started, exit (the exit code).
                     A file named `cancel` in it stops the task.
  control/stop       stop after cancelling any running task: state becomes `stopped`, the disk is kept.
  control/down       same, state `down`: the API then deletes the cluster directory.

The worker owns the idle clock: with nothing running it exits `stopped` (or `down`) once it has been idle for the
configured time. That is the scale-to-zero behaviour; the API only observes it.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

RUNNER = Path(__file__).resolve().parent / "runner.py"


def now() -> float:
    return time.time()


class Worker:
    def __init__(self, root: Path, python: str, idle_seconds: float, idle_action: str):
        self.root, self.python, self.idle, self.idle_action = root, python, idle_seconds, idle_action
        self.state_file = root / "worker.json"
        self.started = now()
        self.last_activity = now()
        self.busy: str | None = None
        self.jobs_done = 0
        self.exit_reason: str | None = None
        self.state = "up"
        (root / "inbox").mkdir(exist_ok=True)
        (root / "jobs").mkdir(exist_ok=True)
        (root / "control").mkdir(exist_ok=True)

    def write(self) -> None:
        data = {"pid": os.getpid(), "state": self.state, "started_at": self.started, "heartbeat": now(), "last_activity": self.last_activity,
                "busy": self.busy, "jobs_done": self.jobs_done, "exit_reason": self.exit_reason, "idle_seconds": self.idle, "idle_action": self.idle_action}
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(self.state_file)

    def control(self) -> str | None:
        for name in ("down", "stop"):
            if (self.root / "control" / name).exists():
                return name
        return None

    def next_job(self) -> str | None:
        names = sorted((p.name for p in (self.root / "inbox").iterdir()), key=lambda n: (len(n), n))
        return names[0] if names else None

    def run_job(self, run_id: str) -> None:
        job = self.root / "jobs" / run_id
        (self.root / "inbox" / run_id).unlink(missing_ok=True)
        if not job.is_dir():
            return
        self.busy = run_id
        self.last_activity = now()
        (job / "started").write_text(str(now()))
        out = open(job / "output.log", "ab", buffering=0)
        code = 1
        try:
            env = dict(os.environ)
            env["LAKEHOUSE_WORKER_DB"] = str(self.root / "warehouse.duckdb")
            env["PYTHONUNBUFFERED"] = "1"
            proc = subprocess.Popen([self.python, str(RUNNER), str(job)], stdout=out, stderr=subprocess.STDOUT, env=env, start_new_session=True)
            cancelled = False
            while proc.poll() is None:
                self.write()
                if not cancelled and ((job / "cancel").exists() or self.control()):
                    cancelled = True
                    self.kill(proc)
                time.sleep(0.2)
            code = 130 if cancelled else proc.returncode
        except Exception as e:  # noqa: BLE001 - reported in the task log, the worker keeps serving
            out.write(f"Error: worker could not run the task: {e}\n".encode())
        finally:
            out.close()
            (job / "exit").write_text(str(code))
            self.busy = None
            self.jobs_done += 1
            self.last_activity = now()
            self.write()

    @staticmethod
    def kill(proc: subprocess.Popen) -> None:
        for sig, wait in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 2.0)):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                return
            deadline = now() + wait
            while now() < deadline:
                if proc.poll() is not None:
                    return
                time.sleep(0.05)

    def serve(self) -> int:
        signal.signal(signal.SIGTERM, lambda *_: self._finish("terminated", "stopped"))
        self.write()
        while True:
            ctl = self.control()
            if ctl:
                return self._finish(f"requested {ctl}", "down" if ctl == "down" else "stopped")
            job = self.next_job()
            if job:
                self.run_job(job)
                continue
            if now() - self.last_activity >= self.idle:
                self.state = "stopping"
                self.write()
                if self.next_job() is None:
                    return self._finish(f"idle for {self.idle:g}s", "down" if self.idle_action == "down" else "stopped")
                self.state = "up"
            self.write()
            time.sleep(0.25)

    def _finish(self, reason: str, state: str) -> int:
        self.exit_reason = reason
        self.state = state
        self.write()
        raise SystemExit(0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--python", required=True)
    ap.add_argument("--idle-seconds", type=float, required=True)
    ap.add_argument("--idle-action", choices=("stop", "down"), default="stop")
    a = ap.parse_args()
    return Worker(Path(a.dir), a.python, a.idle_seconds, a.idle_action).serve()


if __name__ == "__main__":
    sys.exit(main())
