# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Runs inside SkyPilot's own Python (the `uv tool` environment), never in the API process.

  skybridge.py estimate '<json resources>'   cheapest launchable plan from SkyPilot's price catalog (no credentials, no server)
  skybridge.py status <cluster>...           cluster records from the isolated API server, as JSON
  skybridge.py status-refresh <cluster>...   same, asking the cloud for the live state first

Prints one JSON document on stdout; failures print {"error": "..."} and exit 1.
"""
import json
import sys


def fail(message: str) -> None:
    print(json.dumps({"error": message}))
    raise SystemExit(1)


def estimate(spec: dict) -> dict:
    import sky

    kwargs = {k: spec[k] for k in ("infra", "cpus", "memory", "accelerators", "instance_type", "disk_size", "image_id") if spec.get(k) not in (None, "")}
    resources = sky.Resources(use_spot=bool(spec.get("use_spot")), **kwargs)
    cloud = resources.cloud
    if cloud is None:
        fail("the pool names no cloud")
    feasible = cloud.get_feasible_launchable_resources(resources, num_nodes=1)
    plans = feasible.resources_list
    if not plans:
        fail(feasible.hint or f"no {cloud} instance matches these requirements")
    best = min(plans, key=lambda r: r.get_cost(3600))
    return {"cloud": str(best.cloud), "region": best.region, "instance_type": best.instance_type, "accelerators": best.accelerators,
            "hourly_cost": round(best.get_cost(3600), 4), "vcpus": best.cpus, "memory_gb": best.memory, "use_spot": best.use_spot}


def status(names: list[str], refresh: bool) -> list[dict]:
    import sky
    from sky.client import sdk

    mode = sky.StatusRefreshMode.FORCE if refresh else sky.StatusRefreshMode.NONE
    records = sdk.get(sdk.status(cluster_names=names or None, refresh=mode))
    out = []
    for r in records:
        get = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k, None))
        st = get("status")
        out.append({"name": get("name"), "status": getattr(st, "value", str(st)), "launched_at": get("launched_at"), "autostop": get("autostop"),
                    "to_down": get("to_down"), "resources": str(get("resources_str") or ""), "cloud": get("cloud"), "region": get("region")})
    return out


def main() -> None:
    if len(sys.argv) < 2:
        fail("usage: skybridge.py estimate|status|status-refresh ...")
    cmd = sys.argv[1]
    try:
        if cmd == "estimate":
            result: object = estimate(json.loads(sys.argv[2]))
        elif cmd in ("status", "status-refresh"):
            result = status(sys.argv[2:], refresh=cmd == "status-refresh")
        else:
            fail(f"unknown command {cmd}")
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - reported to the API as text
        fail(f"{type(e).__name__}: {str(e).strip()[:600]}")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
