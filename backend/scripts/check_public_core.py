#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run the built site and the real control plane on loopback, with a fresh home and every page populated.

Run `make build` then `make check-core`. For interactive checks, build with the matching API port
and pass CORE_ARGS="--api-port 8000 --web-port 3000 --serve". No existing server is used.
"""
import argparse
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from multiprocessing import get_context
from pathlib import Path

import smoke

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend"
HOST = "127.0.0.1"


def seed(instance_base: int) -> dict[str, list[str]]:
    sys.path.insert(0, str(BACKEND))
    from app.stores import environments

    environments.bootstrap_dev(instance_base)
    from page_samples import account, docintel, models, workspace

    return account.seed() | workspace.seed() | docintel.seed() | models.seed()


@contextmanager
def server(cwd: Path, command: list[str], port: int):
    # Web access logs include one-time account URLs. Do not save them or forward them to CI.
    with subprocess.Popen(command, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True) as proc:
        try:
            deadline = time.monotonic() + 60
            while True:
                if proc.poll() is not None:
                    raise RuntimeError(f"{cwd.name} exited during startup with status {proc.returncode}")
                try:
                    with socket.create_connection((HOST, port), timeout=1):
                        break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"{cwd.name} did not start on port {port}") from None
                    time.sleep(0.2)
            yield
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)


def check(api_port: int, web_port: int, samples: dict[str, list[str]]) -> int:
    api = smoke.Api(f"http://{HOST}:{api_port}", "dev", 40)
    web = f"http://{HOST}:{web_port}"
    failures = []
    for name, run in smoke.CHECKS.items():
        if name in smoke.WRITE_CHECKS:
            continue
        problems = smoke.check_pages(api, web, samples) if name == "pages" else run(api, web)
        print(f"{'FAIL' if problems else 'PASS'} {name}", flush=True)
        failures.extend(problems)
    for problem in failures:
        print(problem, file=sys.stderr)
    return int(bool(failures))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-port", type=int, default=8000)
    parser.add_argument("--web-port", type=int, default=3000)
    parser.add_argument("--instance-port", type=int, default=18001)
    parser.add_argument("--serve", action="store_true", help="keep the disposable stack open after checks until interrupted")
    args = parser.parse_args()
    if not (FRONTEND / ".next/BUILD_ID").is_file():
        parser.error("Run make build first")
    ports = {args.api_port, args.web_port, args.instance_port}
    if len(ports) != 3 or not all(1024 <= port <= 65535 for port in ports):
        parser.error("Use three distinct unprivileged ports")
    for port in ports:
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((HOST, port))
    with tempfile.TemporaryDirectory(prefix="studio-preflight-") as home:
        for name in list(os.environ):
            if name.startswith(("LAKEHOUSE_", "SMOKE_", "MLFLOW_", "OTEL_", "NEXT_PUBLIC_")):
                del os.environ[name]
        control = Path(home) / "control"
        control.mkdir()
        os.environ.update(USER="sample", LOGNAME="sample", LAKEHOUSE_HOME=home, LAKEHOUSE_ENV="dev", LAKEHOUSE_AUTH="disabled",
                          LAKEHOUSE_CONTROL_DIR=str(control), LAKEHOUSE_AUTH_DIR=str(control), LAKEHOUSE_IDENTITY_DB=str(control / "identity.sqlite"),
                          LAKEHOUSE_ORIGINS=f"http://{HOST}:{args.web_port},http://localhost:{args.web_port}",
                          NEXT_TELEMETRY_DISABLED="1", MLFLOW_DISABLE_TELEMETRY="true")
        base = args.instance_port - 1
        # The seeder must release the warehouse file before the live API opens it.
        with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
            samples = pool.submit(seed, base).result()
        api = [sys.executable, "-m", "app.env.launcher", "--host", HOST, "--port", str(args.api_port),
               "--instance-base-port", str(base), "--log-level", "warning"]
        web = [str(FRONTEND / "node_modules/.bin/next"), "start", "-H", HOST, "-p", str(args.web_port)]
        with server(BACKEND, api, args.api_port), server(FRONTEND, web, args.web_port):
            result = check(args.api_port, args.web_port, samples)
            if args.serve:
                print(f"Disposable site ready: http://{HOST}:{args.web_port} (Ctrl-C stops both services)", flush=True)
                signal.pause()
            return result


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
