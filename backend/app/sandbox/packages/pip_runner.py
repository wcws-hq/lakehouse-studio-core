# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Runs pip inside the sandbox. Standard library only: this file is copied into the run's `bin/` and started with the platform's Python, so it cannot import `app`.

    pip_runner.py [--sock SOCKET] [--pip-wheel WHEEL] -- <pip arguments>

The sandbox has no network. With `--sock` a relay listens on 127.0.0.1 (a random port, inside the private network namespace) and forwards every connection to the unix
socket the platform's package proxy serves; pip is pointed at the relay with --proxy. Without it no proxy is configured and pip can only read local files (offline mode).
pip is run in this process (`runpy`), either the one installed in the Python environment or, when `--pip-wheel` names one, the copy bundled with Python itself (ensurepip),
which Python can import straight from the wheel file. Lines pip writes to stderr are marked with a leading RS character (0x1e) so the platform can show them as errors;
everything else is plain output.
"""
import io
import os
import runpy
import socket
import sys
import threading

STDERR_MARK = "\x1e"
GENERAL = ["--disable-pip-version-check", "--no-input", "--no-color", "--no-cache-dir", "--isolated", "--retries", "2", "--timeout", "30"]


class _Marked(io.TextIOBase):
    """stderr that tags every line, written whole under a lock so lines of the two streams never interleave."""

    def __init__(self, out) -> None:  # noqa: ANN001
        self._out = out
        self._lock = threading.Lock()
        self._buf = ""

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        with self._lock:
            self._buf += text
            *lines, self._buf = self._buf.split("\n")
            for line in lines:
                self._out.write(STDERR_MARK + line + "\n")
            if lines:
                self._out.flush()
        return len(text)

    def flush(self) -> None:
        with self._lock:
            if self._buf:
                self._out.write(STDERR_MARK + self._buf + "\n")
                self._buf = ""
            self._out.flush()


def _shuttle(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _serve(listener: socket.socket, sock_path: str) -> None:
    while True:
        try:
            conn, _ = listener.accept()
        except OSError:
            return
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.connect(sock_path)
        except OSError:
            conn.close()
            upstream.close()
            continue
        threading.Thread(target=_shuttle, args=(conn, upstream), daemon=True).start()
        threading.Thread(target=_shuttle, args=(upstream, conn), daemon=True).start()


def relay(sock_path: str) -> int:
    """Start the relay and return the port it listens on."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    threading.Thread(target=_serve, args=(listener, sock_path), daemon=True).start()
    return listener.getsockname()[1]


def main(argv: list[str]) -> int:
    sock = wheel = ""
    i = 0
    while i < len(argv) and argv[i] != "--":
        if argv[i] == "--sock" and i + 1 < len(argv):
            sock, i = argv[i + 1], i + 2
        elif argv[i] == "--pip-wheel" and i + 1 < len(argv):
            wheel, i = argv[i + 1], i + 2
        else:
            print(f"pip_runner: unknown argument {argv[i]}", file=sys.stderr)
            return 2
    pip_args = argv[i + 1:]
    if not pip_args:
        print("pip_runner: no pip arguments", file=sys.stderr)
        return 2
    if wheel:
        sys.path.insert(0, wheel)
    command, rest = pip_args[0], pip_args[1:]
    extra = list(GENERAL)
    if sock:
        port = relay(sock)
        extra += ["--proxy", f"http://127.0.0.1:{port}"]
    sys.argv = ["pip", command, *extra, *rest]
    real_out = sys.stdout
    sys.stderr = _Marked(real_out)
    try:
        runpy.run_module("pip", run_name="__main__", alter_sys=True)
        code = 0
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except ModuleNotFoundError:
        print("pip is not available in this Python installation.", file=sys.stderr)
        code = 3
    sys.stderr.flush()
    real_out.flush()
    return code


if __name__ == "__main__":
    os._exit(main(sys.argv[1:]))
