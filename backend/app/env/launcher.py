# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`python -m app.env.launcher`: the control-plane proxy and, through it, every configured environment instance.

    python -m app.env.launcher [--port 8000] [--host 127.0.0.1] [--instance-base-port 18000] [--reload] [--log-level info]

The proxy owns the instances: it starts the always-on environments at boot, starts the others on demand, restarts the ones that die,
and stops all of them when it receives SIGINT or SIGTERM (a SIGKILLed proxy leaves instances that notice it is gone within seconds).
`--reload` starts every instance with `uvicorn --reload --reload-dir app` for development.
"""
import argparse
import ipaddress
import os
import sys

from app.paths import control_dir


def _is_loopback(host: str) -> bool:
    if host.strip("[]").lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False  # a name other than localhost, or 0.0.0.0 / :: (every interface)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.env.launcher", description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000, help="proxy port (what the browser calls)")
    parser.add_argument("--instance-base-port", type=int, default=18000, help="instances listen on base+1, base+2, ...")
    parser.add_argument("--reload", action="store_true", help="development: run instances with uvicorn --reload --reload-dir app")
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args(argv)

    # The proxy keeps its own state and the shared sign-in data in the control directory, and never opens an environment's data.
    # These must be set before the app modules are imported: they read them at import time.
    control = control_dir()
    os.environ["LAKEHOUSE_DATA_ROOT"] = str(control)
    os.environ["LAKEHOUSE_AUTH_DIR"] = str(control)
    os.environ["LAKEHOUSE_IDENTITY_DB"] = str(control / "identity.sqlite")
    for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_PORT_OFFSET"):
        os.environ.pop(name, None)

    from app.auth import config as auth_config

    if not auth_config.enabled() and not _is_loopback(args.host):
        parser.error(f"refusing to listen on {args.host} with LAKEHOUSE_AUTH=disabled: with sign-in off every caller is the workspace owner. "
                     "Set LAKEHOUSE_AUTH=enabled, or bind 127.0.0.1.")

    import uvicorn

    from app import clientip
    from app.env.proxy import Proxy
    from app.ops import accesslog

    try:
        clientip.config()  # a typo in the trusted-proxy settings stops the platform at start, it never silently trusts the wrong peers
    except ValueError as e:
        parser.error(str(e))
    app = Proxy(port=args.port, instance_base_port=args.instance_base_port, reload=args.reload)
    # The caller's address is resolved by app.clientip (ClientIPMiddleware around the proxy), not by uvicorn's forwarded-header handling.
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level=args.log_level, lifespan="on", server_header=False, proxy_headers=False))
    accesslog.install()  # after the Config, which sets uvicorn's logging up: words typed into the AI history searches never reach the proxy's access log
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
