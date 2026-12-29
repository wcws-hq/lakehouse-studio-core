# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request-shape verification for the Linode and Vultr providers. Makes NO real vendor calls.

Run: .venv/bin/python -m app.cloud.verify.rest_linode_vultr

`_rest.client` is replaced with an httpx client on a MockTransport that records every request and answers with canned,
vendor-shaped responses (field names and error bodies copied from the Linode OpenAPI reference and the Vultr API reference).
What this proves: the method, URL, query, Authorization header and JSON body the providers send, how they parse the
documented response shapes, state mapping, tag round trips, error mapping and that the generated root password never leaks.
What it cannot prove: that the real services accept these requests (no account is used) or that real responses match
the canned ones in every field.
"""
import contextlib
import io
import json
import logging
import re
import secrets
import sys
from typing import Any, Callable

import httpx

from app.cloud.providers import _rest, linode, vultr
from app.cloud.providers.base import LaunchSpec, ProviderError

TOKEN = "test-" + secrets.token_hex(12)
RESULTS: list[bool] = []


def check(name: str, ok: bool, detail: Any = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      {detail}"))


class Recorder:
    """Canned vendor: `on(method, target, response)` where target is path plus query exactly as it must be sent and
    response is (status, json_body | None), a list of those (consumed in order, the last repeats), an httpx exception
    to raise, or a callable(request) -> response."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Any] = {}
        self.calls: list[dict[str, Any]] = []
        self.unexpected: list[str] = []

    def on(self, method: str, target: str, response: Any) -> "Recorder":
        self.routes[(method, target)] = response
        return self

    def handler(self, request: httpx.Request) -> httpx.Response:
        target = request.url.raw_path.decode()
        body = json.loads(request.content) if request.content else None
        self.calls.append({"method": request.method, "target": target, "auth": request.headers.get("authorization"),
                           "accept": request.headers.get("accept"), "body": body})
        key = (request.method, target)
        if key not in self.routes:
            self.unexpected.append(f"{request.method} {target}")
            return httpx.Response(599, json={"errors": [{"reason": f"unexpected request {request.method} {target}"}], "error": "unexpected request"})
        res = self.routes[key]
        if isinstance(res, list):
            res = res.pop(0) if len(res) > 1 else res[0]
        if callable(res) and not isinstance(res, tuple):
            res = res(request)
        if isinstance(res, Exception):
            raise res
        status, payload = res
        return httpx.Response(status, json=payload) if payload is not None else httpx.Response(status)

    @contextlib.contextmanager
    def install(self):
        original = _rest.client

        def fake(base_url: str, headers: dict[str, str]) -> httpx.Client:
            return httpx.Client(base_url=base_url, headers={"Accept": "application/json", **headers},
                                transport=httpx.MockTransport(self.handler), timeout=_rest.TIMEOUT)

        _rest.client = fake
        try:
            yield self
        finally:
            _rest.client = original

    def sequence(self) -> list[str]:
        return [f"{c['method']} {c['target']}" for c in self.calls]

    def body(self, method: str, target: str) -> Any:
        return next(c["body"] for c in self.calls if c["method"] == method and c["target"] == target)


@contextlib.contextmanager
def capture():
    """Everything written to logging, stdout and stderr while a provider runs."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    old = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            yield buf
    finally:
        root.removeHandler(handler)
        root.setLevel(old)


def run(rec: Recorder, fn: Callable[[], Any]) -> tuple[Any, ProviderError | None]:
    with rec.install():
        try:
            return fn(), None
        except ProviderError as e:
            return None, e


def sequence_ok(name: str, rec: Recorder, expected: list[str]) -> None:
    check(f"{name}: request sequence", rec.sequence() == expected, f"expected {expected}\n      got      {rec.sequence()}")
    check(f"{name}: every request carries Authorization: Bearer <token> and Accept json",
          bool(rec.calls) and all(c["auth"] == f"Bearer {TOKEN}" and c["accept"] == "application/json" for c in rec.calls), rec.calls)
    check(f"{name}: no unexpected requests", not rec.unexpected, rec.unexpected)


SPEC = LaunchSpec(name="lh-demo", region="us-east", machine_type="g6-standard-2", image=None, disk_gb=30,
                  ssh_public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyMaterial0123456789abc lakehouse",
                  allowed_cidr="203.0.113.7/32", extra_ports=[8080, 5432])


# ====================================================================================================== Linode

def lin_instance(**over: Any) -> dict[str, Any]:
    """Shape of the Linode instance object (https://techdocs.akamai.com/linode-api/reference/get-linode-instance)."""
    base = {"id": 123, "label": "lh-demo", "group": "", "status": "running", "created": "2025-03-01T10:15:30", "updated": "2025-03-01T10:20:00",
            "type": "g6-standard-2", "ipv4": ["203.0.113.50", "192.168.133.20"], "ipv6": "2600:3c03::f03c:91ff:fe24:3a2f/128",
            "image": "linode/ubuntu24.04", "region": "us-east",
            "specs": {"disk": 81920, "memory": 4096, "vcpus": 2, "gpus": 0, "transfer": 4000},
            "alerts": {"cpu": 90, "io": 10000, "network_in": 10, "network_out": 10, "transfer_quota": 80},
            "backups": {"enabled": False, "available": False, "schedule": {"day": None, "window": None}, "last_successful": None},
            "hypervisor": "kvm", "watchdog_enabled": True, "tags": ["owner:lakehouse", "team:data"], "host_uuid": "abc123",
            "has_user_data": False, "disk_encryption": "enabled", "lke_cluster_id": None, "capabilities": [], "placement_group": None}
    return {**base, **over}


LIN_TYPES = {"data": [
    {"id": "g6-nanode-1", "label": "Nanode 1GB", "class": "nanode", "disk": 25600, "memory": 1024, "vcpus": 1, "gpus": 0, "network_out": 1000,
     "transfer": 1000, "price": {"hourly": 0.0075, "monthly": 5.0}, "region_prices": [], "successor": None,
     "addons": {"backups": {"price": {"hourly": 0.003, "monthly": 2.0}, "region_prices": []}}},
    {"id": "g6-standard-2", "label": "Linode 4GB", "class": "standard", "disk": 81920, "memory": 4096, "vcpus": 2, "gpus": 0, "network_out": 4000,
     "transfer": 4000, "price": {"hourly": 0.036, "monthly": 24.0},
     "region_prices": [{"id": "id-cgk", "hourly": 0.0432, "monthly": 28.8}, {"id": "br-gru", "hourly": 0.0504, "monthly": 33.6}],
     "successor": None, "addons": {"backups": {"price": {"hourly": 0.008, "monthly": 5.0}, "region_prices": []}}},
], "page": 1, "pages": 1, "results": 2}
LIN_FW = {"id": 4401, "label": "lakehouse-lh-demo", "created": "2025-03-01T10:15:20", "updated": "2025-03-01T10:15:20", "status": "enabled",
          "tags": ["owner:lakehouse"], "entities": [], "rules": {"inbound": [], "inbound_policy": "DROP", "outbound": [], "outbound_policy": "ACCEPT",
                                                                  "version": 1, "fingerprint": "abcd1234"}}
LIN_ERRORS = {  # status: (body, expected ProviderError.code, vendor text that must reach the user)
    401: ({"errors": [{"reason": "Invalid OAuth Token"}]}, "auth", "Invalid OAuth Token"),
    403: ({"errors": [{"reason": "Your OAuth token is not authorized to use this endpoint."}]}, "permission", "not authorized to use this endpoint"),
    404: ({"errors": [{"reason": "Not found"}]}, "not_found", "Not found"),
    422: ({"errors": [{"field": "label", "reason": "Label must be unique"}, {"field": "type", "reason": "Invalid type"}]}, "invalid",
          "label: Label must be unique; type: Invalid type"),
    429: ({"errors": [{"reason": "Too many requests. Please try again later."}]}, "quota", "Too many requests"),
}


def linode_tests() -> None:
    P = lambda: linode.LinodeProvider({"token": TOKEN})  # noqa: E731
    FW = "/v4/networking/firewalls"

    # --- info
    i = linode.PROVIDER.info
    check("linode: info (single secret token field, custom_disk False, Region label)",
          i.id == "linode" and [(f.key, f.type, f.secret, f.required) for f in i.fields] == [("token", "password", True, True)]
          and i.custom_disk is False and i.location_label == "Region" and "linodes:read_write" in i.permissions
          and "firewall:read_write" in i.permissions and linode.PROVIDER(  # constructing must not touch the network
              {"token": TOKEN}).ssh_user(None) == "root")

    # --- validate
    rec = Recorder().on("GET", "/v4/profile", (200, {"username": "alice", "email": "alice@example.com", "uid": 1234, "restricted": False,
                                                       "timezone": "UTC", "email_notifications": True, "ip_whitelist_enabled": False,
                                                       "two_factor_auth": True, "authentication_type": "password"}))
    v, err = run(rec, P().validate)
    check("linode validate: ok, identity username (email)", v and v.ok and v.identity == "alice (alice@example.com)" and not v.warnings, (v, err))
    sequence_ok("linode validate", rec, ["GET /v4/profile"])
    rec = Recorder().on("GET", "/v4/profile", (200, {"username": "bob", "email": "bob@example.com", "restricted": True}))
    v, _ = run(rec, P().validate)
    check("linode validate: restricted user produces a warning", v.ok and len(v.warnings) == 1, v)
    rec = Recorder().on("GET", "/v4/profile", (401, LIN_ERRORS[401][0]))
    v, err = run(rec, P().validate)
    check("linode validate: bad token returns ok=False with the vendor reason, no exception",
          err is None and not v.ok and "Invalid OAuth Token" in v.detail and "401" in v.detail and TOKEN not in v.detail, v)
    v, err = run(Recorder().on("GET", "/v4/profile", httpx.ConnectError("name resolution failed")), P().validate)
    check("linode validate: transport error returns ok=False", err is None and not v.ok and "cannot reach api.linode.com" in v.detail, (v, err))
    _, err = run(Recorder(), linode.LinodeProvider({"token": " "}).regions)
    check("linode: empty token rejected before any request", err is not None and err.code == "invalid", err)

    # --- regions (pagination, status ok only)
    p1 = {"data": [{"id": "us-east", "label": "Newark, NJ", "country": "us", "status": "ok", "capabilities": ["Linodes"], "site_type": "core",
                    "resolvers": {"ipv4": "1.1.1.1", "ipv6": ""}},
                   {"id": "xx-down", "label": "Broken, XX", "country": "xx", "status": "outage", "capabilities": []}], "page": 1, "pages": 2, "results": 3}
    p2 = {"data": [{"id": "de-fra", "label": "Frankfurt, DE", "country": "de", "status": "ok", "capabilities": []}], "page": 2, "pages": 2, "results": 3}
    rec = Recorder().on("GET", "/v4/regions?page=1&page_size=500", (200, p1)).on("GET", "/v4/regions?page=2&page_size=500", (200, p2))
    rs, err = run(rec, P().regions)
    check("linode regions: paginated, status ok only, Region(id, label, COUNTRY)",
          [(r.id, r.name, r.location) for r in rs] == [("us-east", "Newark, NJ", "US"), ("de-fra", "Frankfurt, DE", "DE")], (rs, err))
    sequence_ok("linode regions", rec, ["GET /v4/regions?page=1&page_size=500", "GET /v4/regions?page=2&page_size=500"])

    # --- machine types (MB -> GB, price, region price override)
    for region, want in (("us-east", 0.036), ("id-cgk", 0.0432)):
        rec = Recorder().on("GET", "/v4/linode/types?page=1&page_size=500", (200, LIN_TYPES))
        ts, err = run(rec, lambda: P().machine_types(region))
        t = {x.id: x for x in ts}["g6-standard-2"]
        check(f"linode machine_types({region}): vcpus, GB conversion, hourly {want}, disk_gb",
              (t.vcpus, t.memory_gb, t.disk_gb, t.price_hourly, t.name, t.arch) == (2, 4.0, 80, want, "Linode 4GB", "x86_64")
              and {x.id: x.disk_gb for x in ts}["g6-nanode-1"] == 25 and {x.id: x.memory_gb for x in ts}["g6-nanode-1"] == 1.0, (ts, err))
    sequence_ok("linode machine_types", rec, ["GET /v4/linode/types?page=1&page_size=500"])
    rec = Recorder().on("GET", "/v4/linode/types/g6-standard-2", (200, LIN_TYPES["data"][1]))
    price, _ = run(rec, lambda: P().price_hourly("br-gru", "g6-standard-2"))
    check("linode price_hourly: single type GET with region override", price == 0.0504, price)
    sequence_ok("linode price_hourly", rec, ["GET /v4/linode/types/g6-standard-2"])

    # --- images
    imgs = {"data": [
        {"id": "linode/debian12", "label": "Debian 12", "vendor": "Debian", "size": 2500, "type": "manual", "is_public": True, "deprecated": False,
         "regions": [{"region": "us-east", "status": "available"}], "status": "available"},
        {"id": "linode/ubuntu22.04", "label": "Ubuntu 22.04 LTS", "vendor": "Ubuntu", "size": 2500, "is_public": True, "deprecated": False,
         "description": "Ubuntu 22.04 LTS", "regions": [{"region": "us-east", "status": "available"}, {"region": "de-fra", "status": "available"}]},
        {"id": "linode/ubuntu24.04", "label": "Ubuntu 24.04 LTS", "vendor": "Ubuntu", "size": 3072, "is_public": True, "deprecated": False,
         "description": "Ubuntu 24.04 LTS", "regions": [{"region": "us-east", "status": "available"}, {"region": "de-fra", "status": "creating"}]},
    ], "page": 1, "pages": 1, "results": 3}
    rec = Recorder().on("GET", "/v4/images?page=1&page_size=500", (200, imgs))
    out, err = run(rec, lambda: P().images("us-east"))
    check("linode images(us-east): ubuntu24.04 default then 22.04, others ignored",
          [(x.id, x.default, x.version, x.os, x.min_disk_gb) for x in out] == [("linode/ubuntu24.04", True, "24.04", "ubuntu", 3), ("linode/ubuntu22.04", False, "22.04", "ubuntu", 3)], (out, err))
    sequence_ok("linode images", rec, ["GET /v4/images?page=1&page_size=500"])
    rec = Recorder().on("GET", "/v4/images?page=1&page_size=500", (200, imgs))
    out, _ = run(rec, lambda: P().images("de-fra"))
    check("linode images(de-fra): image not yet available in the region is dropped and 22.04 becomes the default",
          [(x.id, x.default) for x in out] == [("linode/ubuntu22.04", True)], out)

    # --- list instances, states, tags
    statuses = {"running": "running", "provisioning": "pending", "booting": "pending", "rebooting": "pending", "rebuilding": "pending",
                "migrating": "pending", "cloning": "pending", "restoring": "pending", "shutting_down": "stopping", "offline": "stopped",
                "stopped": "stopped", "deleting": "terminating", "busy": "unknown", "billing_suspension": "unknown", "something_new": "unknown"}
    data = [lin_instance(id=100 + n, label=f"vm-{s}", status=s) for n, s in enumerate(statuses)]
    data.append(lin_instance(id=900, label="other-region", region="de-fra", tags=[]))
    data.append(lin_instance(id=901, label="plain", tags=["owner=lakehouse", "just-a-tag"], ipv4=["203.0.113.60"]))
    listing = {"data": data, "page": 1, "pages": 1, "results": len(data)}
    rec = (Recorder().on("GET", "/v4/linode/instances?page=1&page_size=500", (200, listing))
           .on("GET", "/v4/linode/types?page=1&page_size=500", (200, LIN_TYPES)))
    out, err = run(rec, lambda: P().list_instances("*"))
    by = {x.name: x for x in out}
    check("linode list_instances('*'): state mapping for every Linode status",
          all(by[f"vm-{s}"].state == want for s, want in statuses.items()), {n: x.state for n, x in by.items()})
    a = by["vm-running"]
    check("linode instance parsing: ids, ips, GB, price, created, image, ssh_user, tags",
          (a.id, a.region, a.machine_type, a.public_ip, a.private_ip, a.disk_gb, a.vcpus, a.memory_gb, a.price_hourly, a.created_at, a.image, a.ssh_user)
          == ("100", "us-east", "g6-standard-2", "203.0.113.50", "192.168.133.20", 80, 2, 4.0, 0.036, "2025-03-01T10:15:30Z", "linode/ubuntu24.04", "root"), a)
    check("linode tags round trip: 'k:v' and 'k=v' decode to dict, plain tag keeps an empty value, managed flag",
          a.tags == {"owner": "lakehouse", "team": "data"} and a.managed and by["plain"].tags == {"owner": "lakehouse", "just-a-tag": ""}
          and by["plain"].managed and not by["other-region"].managed and by["plain"].private_ip is None, (a.tags, by["plain"].tags))
    sequence_ok("linode list_instances", rec, ["GET /v4/linode/instances?page=1&page_size=500", "GET /v4/linode/types?page=1&page_size=500"])
    rec = (Recorder().on("GET", "/v4/linode/instances?page=1&page_size=500", (200, listing)).on("GET", "/v4/linode/types?page=1&page_size=500", (200, LIN_TYPES)))
    out, _ = run(rec, lambda: P().list_instances("de-fra"))
    check("linode list_instances(region): client-side region filter", [x.name for x in out] == ["other-region"], out)
    rec = (Recorder().on("GET", "/v4/linode/instances?page=1&page_size=500", (200, listing)).on("GET", "/v4/linode/types?page=1&page_size=500", (200, LIN_TYPES)))
    out, _ = run(rec, lambda: P().list_instances(None, managed_only=True))
    check("linode list_instances(None, managed_only): all regions, managed only",
          len(out) == len(statuses) + 1 and all(x.managed for x in out) and "other-region" not in {x.name for x in out}, len(out))
    two = [{"data": [lin_instance(id=1, label="a")], "page": 1, "pages": 2, "results": 2}, {"data": [lin_instance(id=2, label="b")], "page": 2, "pages": 2, "results": 2}]
    rec = (Recorder().on("GET", "/v4/linode/instances?page=1&page_size=500", (200, two[0])).on("GET", "/v4/linode/instances?page=2&page_size=500", (200, two[1]))
           .on("GET", "/v4/linode/types?page=1&page_size=500", (200, LIN_TYPES)))
    out, _ = run(rec, lambda: P().list_instances())
    check("linode list_instances: follows page/pages", [x.id for x in out] == ["1", "2"], out)
    rec = Recorder().on("GET", "/v4/linode/instances?page=1&page_size=500", (200, {"data": [], "page": 1, "pages": 1, "results": 0}))
    out, _ = run(rec, lambda: P().list_instances("*"))
    check("linode list_instances: empty account makes no types request", out == [] and len(rec.calls) == 1, rec.sequence())

    # --- get_instance
    rec = (Recorder().on("GET", "/v4/linode/instances/123", (200, lin_instance())).on("GET", "/v4/linode/types/g6-standard-2", (200, LIN_TYPES["data"][1])))
    inst, err = run(rec, lambda: P().get_instance("us-east", "123"))
    check("linode get_instance: parsed with price", inst and inst.id == "123" and inst.price_hourly == 0.036 and inst.state == "running", (inst, err))
    sequence_ok("linode get_instance", rec, ["GET /v4/linode/instances/123", "GET /v4/linode/types/g6-standard-2"])

    # --- launch
    created = lin_instance(id=777, label="lh-demo", status="provisioning", ipv4=["203.0.113.77"], specs={"disk": 81920, "memory": 4096, "vcpus": 2, "gpus": 0, "transfer": 4000})
    rec = (Recorder().on("POST", FW, (200, {**LIN_FW, "id": 4401})).on("POST", "/v4/linode/instances", (200, created)))
    with capture() as cap:
        inst, err = run(rec, lambda: P().launch(SPEC))
    sequence_ok("linode launch", rec, [f"POST {FW}", "POST /v4/linode/instances"])
    fw_body = rec.body("POST", FW)
    expected_fw = {"label": "lakehouse-lh-demo", "tags": ["owner:lakehouse"], "rules": {
        "inbound": [{"label": f"allow-tcp-{p}", "action": "ACCEPT", "protocol": "TCP", "ports": str(p), "addresses": {"ipv4": ["203.0.113.7/32"]}} for p in (22, 5432, 8080)],
        "inbound_policy": "DROP", "outbound_policy": "ACCEPT"}}
    check("linode launch: firewall body (inbound DROP, tcp 22 + extra ports from allowed_cidr as ipv4, outbound ACCEPT)", fw_body == expected_fw, fw_body)
    body = rec.body("POST", "/v4/linode/instances")
    root = body.get("root_pass", "")
    check("linode launch: instance body (label, region, type, default ubuntu24.04, authorized_keys, tags, booted, firewall_id)",
          {k: v for k, v in body.items() if k != "root_pass"} == {
              "label": "lh-demo", "region": "us-east", "type": "g6-standard-2", "image": "linode/ubuntu24.04", "authorized_keys": [SPEC.ssh_public_key],
              "tags": ["owner:lakehouse"], "booted": True, "firewall_id": 4401}, body)
    check("linode launch: root_pass is a strong random 32 character password (all four character classes), different every call",
          len(root) == 32 and re.search(r"[a-z]", root) and re.search(r"[A-Z]", root) and re.search(r"\d", root) and re.search(r"[^A-Za-z0-9]", root)
          and linode._root_password() != linode._root_password(), root and "present")
    check("linode launch: returned Instance is pending, managed, parsed", inst and (inst.id, inst.state, inst.public_ip, inst.tags.get("owner"), inst.managed) == ("777", "pending", "203.0.113.77", "lakehouse", True), (inst, err))
    check("linode launch: root_pass absent from Instance, logs, stdout and stderr", root and root not in repr(inst) and root not in cap.getvalue() and TOKEN not in cap.getvalue(), cap.getvalue())
    rec = (Recorder().on("POST", FW, (200, LIN_FW)).on("POST", "/v4/linode/instances", (200, created)))
    run(rec, lambda: P().launch(LaunchSpec(**{**SPEC.__dict__, "image": "linode/ubuntu22.04", "extra_ports": [], "allowed_cidr": "198.51.100.0/24", "tags": {"owner": "lakehouse", "team": "data"}})))
    b = rec.body("POST", "/v4/linode/instances")
    check("linode launch: explicit image, extra tags kept alongside owner, only ssh rule when no extra ports",
          b["image"] == "linode/ubuntu22.04" and b["tags"] == ["owner:lakehouse", "team:data"]
          and [r["ports"] for r in rec.body("POST", FW)["rules"]["inbound"]] == ["22"] and rec.body("POST", FW)["rules"]["inbound"][0]["addresses"] == {"ipv4": ["198.51.100.0/24"]}, (b, rec.body("POST", FW)))
    rec = Recorder().on("POST", FW, (200, {**LIN_FW, "label": "x" * 32}))
    run(rec, lambda: P().launch(LaunchSpec(**{**SPEC.__dict__, "name": "a" * 60})))
    label = rec.body("POST", FW)["label"]
    check("linode launch: long names yield a valid <=32 character unique firewall label", 3 <= len(label) <= 32 and label.startswith("lakehouse-") and re.match(r"^[a-zA-Z]((?!--|__|\.\.)[a-zA-Z0-9\-_.])+$", label), label)

    # --- launch failures
    rec = (Recorder().on("POST", FW, (200, LIN_FW)).on("POST", "/v4/linode/instances", (422, LIN_ERRORS[422][0])).on("DELETE", f"{FW}/4401", (200, {})))
    _, err = run(rec, lambda: P().launch(SPEC))
    check("linode launch failure: vendor reason surfaced (code invalid) and the new firewall deleted", err and err.code == "invalid" and "label: Label must be unique; type: Invalid type" in str(err), err)
    sequence_ok("linode launch failure", rec, [f"POST {FW}", "POST /v4/linode/instances", f"DELETE {FW}/4401"])

    def echo(request: httpx.Request):
        return 400, {"errors": [{"field": "root_pass", "reason": f"Password does not meet strength requirement: {json.loads(request.content)['root_pass']}"}]}

    rec = (Recorder().on("POST", FW, (200, LIN_FW)).on("POST", "/v4/linode/instances", echo).on("DELETE", f"{FW}/4401", (200, {})))
    _, err = run(rec, lambda: P().launch(SPEC))
    echoed = rec.body("POST", "/v4/linode/instances")["root_pass"]
    check("linode launch failure: a vendor error that echoes root_pass is scrubbed from the ProviderError", err and echoed not in str(err) and "***" in str(err) and "Password does not meet" in str(err), err)
    rec = (Recorder().on("POST", FW, (200, LIN_FW)).on("POST", "/v4/linode/instances", httpx.ReadTimeout("timed out")))
    _, err = run(rec, lambda: P().launch(SPEC))
    check("linode launch network error: code network, firewall left in place and said so (outcome unknown), no DELETE sent",
          err and err.code == "network" and "left in place" in str(err) and "4401" in str(err) and not any(c["method"] == "DELETE" for c in rec.calls), (err, rec.sequence()))
    rec = (Recorder().on("POST", FW, (200, LIN_FW)).on("POST", "/v4/linode/instances", (422, LIN_ERRORS[422][0])).on("DELETE", f"{FW}/4401", (403, LIN_ERRORS[403][0])))
    _, err = run(rec, lambda: P().launch(SPEC))
    check("linode launch failure + firewall cleanup failure: both reasons reported, leftover named", err and "Label must be unique" in str(err) and "4401" in str(err) and "could not be removed" in str(err) and "not authorized" in str(err), err)
    rec = Recorder().on("POST", FW, (422, {"errors": [{"field": "label", "reason": "Label must be unique"}]}))
    _, err = run(rec, lambda: P().launch(SPEC))
    check("linode launch: firewall create failure stops before creating an instance", err and err.code == "invalid" and rec.sequence() == [f"POST {FW}"], (err, rec.sequence()))
    rec = Recorder()
    _, err = run(rec, lambda: P().launch(LaunchSpec(**{**SPEC.__dict__, "name": "9bad"})))
    check("linode launch: label the API would reject is refused locally with no request", err and err.code == "invalid" and not rec.calls, (err, rec.calls))
    rec = Recorder()
    _, err = run(rec, lambda: P().launch(LaunchSpec(**{**SPEC.__dict__, "allowed_cidr": "2001:db8::/32"})))
    check("linode launch: IPv6 source range refused locally", err and err.code == "invalid" and not rec.calls, err)

    # --- power
    for method, action in (("start", "boot"), ("stop", "shutdown"), ("reboot", "reboot")):
        rec = Recorder().on("POST", f"/v4/linode/instances/123/{action}", (200, {}))
        _, err = run(rec, lambda: getattr(P(), method)("us-east", "123"))
        sequence_ok(f"linode {method}", rec, [f"POST /v4/linode/instances/123/{action}"])
        check(f"linode {method}: POST body is an empty JSON object", err is None and rec.calls[0]["body"] == {}, err)

    # --- terminate
    ours = {**LIN_FW, "entities": [{"id": 123, "type": "linode", "label": "lh-demo", "url": "/v4/linode/instances/123"}]}
    shared = {**LIN_FW, "id": 4402, "label": "lakehouse-shared", "entities": [{"id": 123, "type": "linode"}, {"id": 124, "type": "linode"}]}
    foreign = {**LIN_FW, "id": 4403, "label": "corp-default", "tags": [], "entities": [{"id": 123, "type": "linode"}]}
    untagged = {**LIN_FW, "id": 4404, "label": "lakehouse-hand-made", "tags": [], "entities": [{"id": 123, "type": "linode"}]}
    listing = {"data": [ours, shared, foreign, untagged], "page": 1, "pages": 1, "results": 4}
    fwl = "/v4/linode/instances/123/firewalls?page=1&page_size=500"
    rec = (Recorder().on("GET", fwl, (200, listing)).on("DELETE", "/v4/linode/instances/123", (200, {})).on("DELETE", f"{FW}/4401", (200, {})))
    _, err = run(rec, lambda: P().terminate("us-east", "123"))
    sequence_ok("linode terminate", rec, [f"GET {fwl}", "DELETE /v4/linode/instances/123", f"DELETE {FW}/4401"])
    check("linode terminate: deletes only its own per-instance firewall (shared, foreign, untagged ones untouched)", err is None, err)
    rec = (Recorder().on("GET", fwl, (200, listing)).on("DELETE", "/v4/linode/instances/123", (200, {})).on("DELETE", f"{FW}/4401", (403, LIN_ERRORS[403][0])))
    _, err = run(rec, lambda: P().terminate("us-east", "123"))
    check("linode terminate: leftover firewall reported truthfully after the instance was deleted",
          err and err.code == "permission" and "123 was deleted" in str(err) and "lakehouse-lh-demo (id 4401)" in str(err) and "not authorized" in str(err), err)
    rec = Recorder().on("GET", fwl, (404, LIN_ERRORS[404][0]))
    _, err = run(rec, lambda: P().terminate("us-east", "123"))
    check("linode terminate: unknown instance fails with not_found before anything is deleted", err and err.code == "not_found" and rec.sequence() == [f"GET {fwl}"], (err, rec.sequence()))

    # --- error mapping (all operations share the helper; exercised through get_instance and validate)
    for status, (body_, code, text) in LIN_ERRORS.items():
        rec = Recorder().on("GET", "/v4/linode/instances/123", (status, body_))
        _, err = run(rec, lambda: P().get_instance("us-east", "123"))
        check(f"linode error {status}: code {code}, message carries vendor text", err and err.code == code and text in str(err) and str(status) in str(err) and TOKEN not in str(err), err)
    for exc in (httpx.ConnectError("refused"), httpx.ReadTimeout("slow")):
        _, err = run(Recorder().on("GET", "/v4/linode/instances/123", exc), lambda: P().get_instance("us-east", "123"))
        check(f"linode transport error {type(exc).__name__}: code network", err and err.code == "network" and "api.linode.com" in str(err), err)
    rec = Recorder().on("GET", "/v4/regions?page=1&page_size=500", (502, None))
    _, err = run(rec, P().regions)
    check("linode error with empty body falls back to the HTTP reason, code api", err and err.code == "api" and "502" in str(err), err)


# ====================================================================================================== Vultr

VUL_GROUP = "5f2d7a64-8c63-4dd5-b3a6-4bb0a5c1d111"
VUL_INSTANCE = "cb676a46-66fd-4dfb-b839-443f2e6c0b60"


def vul_instance(**over: Any) -> dict[str, Any]:
    """Shape of the Vultr instance object (https://www.vultr.com/api/#operation/get-instance)."""
    base = {"id": VUL_INSTANCE, "os": "Ubuntu 24.04 LTS x64", "ram": 2048, "disk": 55, "main_ip": "203.0.113.80", "vcpu_count": 1, "region": "ewr",
            "plan": "vc2-1c-2gb", "date_created": "2025-03-01T10:15:30+00:00", "status": "active", "allowed_bandwidth": 2000, "netmask_v4": "255.255.254.0",
            "gateway_v4": "203.0.112.1", "power_status": "running", "server_status": "ok", "v6_network": "", "v6_main_ip": "", "v6_network_size": 0,
            "label": "lh-demo", "internal_ip": "10.1.96.3", "kvm": "https://my.vultr.com/subs/vps/novnc/api.php?data=xyz", "hostname": "lh-demo", "tag": "",
            "tags": ["owner:lakehouse", "team:data"], "os_id": 2284, "app_id": 0, "image_id": "", "firewall_group_id": VUL_GROUP,
            "features": ["ipv6"], "user_scheme": "root"}
    return {**base, **over}


VUL_PLANS = {"plans": [
    {"id": "vc2-1c-1gb", "vcpu_count": 1, "ram": 1024, "disk": 25, "disk_count": 1, "bandwidth": 1024, "monthly_cost": 5, "type": "vc2", "locations": ["ewr", "ord"]},
    {"id": "vc2-1c-2gb", "vcpu_count": 1, "ram": 2048, "disk": 55, "disk_count": 1, "bandwidth": 2048, "monthly_cost": 10, "type": "vc2", "locations": ["ewr"]},
    {"id": "vhf-1c-1gb", "vcpu_count": 1, "ram": 1024, "disk": 32, "disk_count": 1, "bandwidth": 1024, "monthly_cost": 6, "hourly_cost": 0.009, "type": "vhf", "locations": ["ewr", "fra"]},
    {"id": "vdc-2vc-8gb", "vcpu_count": 2, "ram": 8192, "disk": 110, "disk_count": 1, "bandwidth": 4096, "monthly_cost": 60, "type": "vdc", "locations": ["fra"]},
], "meta": {"total": 4, "links": {"next": "", "prev": ""}}}
VUL_OS = [
    {"id": 2136, "name": "Debian 12 x64", "arch": "x64", "family": "debian"},
    {"id": 387, "name": "Ubuntu 20.04 LTS x64", "arch": "x64", "family": "ubuntu"},
    {"id": 1743, "name": "Ubuntu 22.04 LTS x64", "arch": "x64", "family": "ubuntu"},
    {"id": 2284, "name": "Ubuntu 24.04 LTS x64", "arch": "x64", "family": "ubuntu"},
    {"id": 2285, "name": "Ubuntu 24.04 LTS i386", "arch": "i386", "family": "ubuntu"},
]
VUL_ERRORS = {
    401: ({"error": "Invalid API key.", "status": 401}, "auth", "Invalid API key."),
    403: ({"error": "Unauthorized IP: 198.51.100.9", "status": 403}, "permission", "Unauthorized IP: 198.51.100.9"),
    404: ({"error": "Invalid instance ID.", "status": 404}, "not_found", "Invalid instance ID."),
    422: ({"error": "Invalid plan.", "status": 422}, "invalid", "Invalid plan."),
    429: ({"error": "Rate limit exceeded.", "status": 429}, "quota", "Rate limit exceeded."),
}


def vultr_tests() -> None:
    P = lambda: vultr.VultrProvider({"token": TOKEN})  # noqa: E731
    vultr.GROUP_DELETE_RETRY_DELAYS = (0.0, 0.0, 0.0)  # retries are real; only the waiting is skipped
    META_END = {"total": 1, "links": {"next": "", "prev": ""}}

    i = vultr.PROVIDER.info
    check("vultr: info (single secret token field, custom_disk False, Region label, access-control help)",
          i.id == "vultr" and [(f.key, f.type, f.secret, f.required) for f in i.fields] == [("token", "password", True, True)] and i.custom_disk is False
          and i.location_label == "Region" and "access control" in i.fields[0].help and P().ssh_user(None) == "root")

    # --- validate
    rec = Recorder().on("GET", "/v2/account", (200, {"account": {"balance": -5.0, "pending_charges": 1.2, "last_payment_date": "2025-02-01T00:00:00+00:00",
                                                               "last_payment_amount": -10.0, "name": "Alice Doe", "email": "alice@example.com", "acls": ["manage_users"]}}))
    v, err = run(rec, P().validate)
    check("vultr validate: ok, identity email (name)", v and v.ok and v.identity == "alice@example.com (Alice Doe)", (v, err))
    sequence_ok("vultr validate", rec, ["GET /v2/account"])
    v, err = run(Recorder().on("GET", "/v2/account", (403, VUL_ERRORS[403][0])), P().validate)
    check("vultr validate: 403 returns ok=False with the vendor reason and the API access control hint, no exception",
          err is None and not v.ok and "Unauthorized IP: 198.51.100.9" in v.detail and "access control" in v.detail.lower(), v)
    v, err = run(Recorder().on("GET", "/v2/account", (401, VUL_ERRORS[401][0])), P().validate)
    check("vultr validate: 401 returns the vendor reason without the IP hint", err is None and not v.ok and "Invalid API key." in v.detail and "Access control" not in v.detail, v)
    v, err = run(Recorder().on("GET", "/v2/account", httpx.ConnectError("refused")), P().validate)
    check("vultr validate: transport error returns ok=False", err is None and not v.ok and "cannot reach api.vultr.com" in v.detail, v)

    # --- regions (cursor pagination)
    r1 = {"regions": [{"id": "ewr", "city": "New Jersey", "country": "US", "continent": "North America", "options": ["ddos_protection"]}], "meta": {"total": 2, "links": {"next": "cur123", "prev": ""}}}
    r2 = {"regions": [{"id": "fra", "city": "Frankfurt", "country": "DE", "continent": "Europe", "options": []}], "meta": {"total": 2, "links": {"next": "", "prev": "cur0"}}}
    rec = Recorder().on("GET", "/v2/regions?per_page=500", (200, r1)).on("GET", "/v2/regions?per_page=500&cursor=cur123", (200, r2))
    rs, err = run(rec, P().regions)
    check("vultr regions: cursor pagination, Region(id, city, 'continent, country')",
          [(r.id, r.name, r.location) for r in rs] == [("ewr", "New Jersey", "North America, US"), ("fra", "Frankfurt", "Europe, DE")], (rs, err))
    sequence_ok("vultr regions", rec, ["GET /v2/regions?per_page=500", "GET /v2/regions?per_page=500&cursor=cur123"])

    # --- machine types
    rec = Recorder().on("GET", "/v2/plans?type=all&per_page=500", (200, VUL_PLANS))
    ts, err = run(rec, lambda: P().machine_types("ewr"))
    got = {t.id: t for t in ts}
    check("vultr machine_types(ewr): only plans whose locations include the region", sorted(got) == ["vc2-1c-1gb", "vc2-1c-2gb", "vhf-1c-1gb"], (ts, err))
    t = got["vc2-1c-2gb"]
    check("vultr machine_types: vcpus, RAM MB->GB, disk_gb, monthly_cost/730 when there is no hourly cost",
          (t.vcpus, t.memory_gb, t.disk_gb, t.price_hourly) == (1, 2.0, 55, round(10 / 730, 6)) and got["vc2-1c-1gb"].memory_gb == 1.0, t)
    check("vultr machine_types: hourly_cost used when the API provides it", got["vhf-1c-1gb"].price_hourly == 0.009, got["vhf-1c-1gb"])
    sequence_ok("vultr machine_types", rec, ["GET /v2/plans?type=all&per_page=500"])
    rec = Recorder().on("GET", "/v2/plans?type=all&per_page=500", (200, VUL_PLANS))
    ts, _ = run(rec, lambda: P().machine_types("fra"))
    check("vultr machine_types(fra)", sorted(t.id for t in ts) == ["vdc-2vc-8gb", "vhf-1c-1gb"], ts)
    rec = Recorder().on("GET", "/v2/plans?type=all&per_page=500", (200, VUL_PLANS))
    price, _ = run(rec, lambda: P().price_hourly("ewr", "vc2-1c-1gb"))
    check("vultr price_hourly (default implementation over machine_types)", price == round(5 / 730, 6), price)

    # --- images
    rec = Recorder().on("GET", "/v2/os?per_page=500", (200, {"os": VUL_OS, "meta": META_END}))
    out, err = run(rec, lambda: P().images("ewr"))
    check("vultr images: Ubuntu 24.04 x64 (default) then 22.04 x64, ids as strings, 20.04/Debian/i386 ignored",
          [(x.id, x.default, x.version, x.name) for x in out] == [("2284", True, "24.04", "Ubuntu 24.04 LTS x64"), ("1743", False, "22.04", "Ubuntu 22.04 LTS x64")], (out, err))
    sequence_ok("vultr images", rec, ["GET /v2/os?per_page=500"])
    o1 = {"os": VUL_OS[:3], "meta": {"total": 5, "links": {"next": "osc1", "prev": ""}}}
    o2 = {"os": VUL_OS[3:], "meta": {"total": 5, "links": {"next": "", "prev": ""}}}
    rec = Recorder().on("GET", "/v2/os?per_page=500", (200, o1)).on("GET", "/v2/os?per_page=500&cursor=osc1", (200, o2))
    out, _ = run(rec, lambda: P().images("ewr"))
    check("vultr images: /os is paginated by cursor", [x.id for x in out] == ["2284", "1743"] and len(rec.calls) == 2, rec.sequence())

    # --- list instances, states, tags
    combos = {  # (status, power_status, server_status) -> state
        ("active", "running", "ok"): "running", ("active", "running", "none"): "pending", ("active", "running", "installingbooting"): "pending",
        ("active", "running", "locked"): "unknown", ("active", "stopped", "ok"): "stopped", ("active", "stopped", "none"): "stopped",
        ("pending", "running", "none"): "pending", ("pending", "stopped", "none"): "pending", ("resizing", "running", "locked"): "pending",
        ("suspended", "stopped", "ok"): "unknown", ("active", "paused", "ok"): "unknown"}
    rows = [vul_instance(id=f"id-{n}", label=f"vm-{n}", status=s, power_status=p, server_status=ss) for n, ((s, p, ss), _) in enumerate(combos.items())]
    rows.append(vul_instance(id="other", label="other-region", region="fra", tags=[]))
    rows.append(vul_instance(id="fresh", label="fresh", status="pending", main_ip="0.0.0.0", internal_ip="", tags=["owner=lakehouse", "loose"], os_id=0, ram=512, disk=0))
    page1 = {"instances": rows[:6], "meta": {"total": len(rows), "links": {"next": "nextcur", "prev": ""}}}
    page2 = {"instances": rows[6:], "meta": {"total": len(rows), "links": {"next": "", "prev": "nextcur"}}}
    routes = lambda: (Recorder().on("GET", "/v2/instances?per_page=500", (200, page1)).on("GET", "/v2/instances?per_page=500&cursor=nextcur", (200, page2))  # noqa: E731
                      .on("GET", "/v2/plans?type=all&per_page=500", (200, VUL_PLANS)))
    rec = routes()
    out, err = run(rec, lambda: P().list_instances("*"))
    by = {x.name: x for x in out}
    check("vultr list_instances('*'): cursor pagination followed", len(out) == len(rows), (len(out), err))
    check("vultr state mapping for every status x power_status x server_status combination",
          all(by[f"vm-{n}"].state == want for n, (_, want) in enumerate(combos.items())), {n: x.state for n, x in by.items()})
    a = by["vm-0"]
    check("vultr instance parsing: ids, ips, GB, plan price, created, image, ssh_user, tags",
          (a.id, a.region, a.machine_type, a.public_ip, a.private_ip, a.disk_gb, a.vcpus, a.memory_gb, a.price_hourly, a.created_at, a.image, a.ssh_user, a.tags)
          == ("id-0", "ewr", "vc2-1c-2gb", "203.0.113.80", "10.1.96.3", 55, 1, 2.0, round(10 / 730, 6), "2025-03-01T10:15:30+00:00", "2284", "root",
              {"owner": "lakehouse", "team": "data"}), a)
    f = by["fresh"]
    check("vultr tags round trip ('k=v' and loose tags), 0.0.0.0 and empty addresses become None, managed flags",
          f.tags == {"owner": "lakehouse", "loose": ""} and f.managed and f.public_ip is None and f.private_ip is None and f.memory_gb == 0.5
          and not by["other-region"].managed and a.managed, (f.tags, f.public_ip, f.private_ip))
    sequence_ok("vultr list_instances", rec, ["GET /v2/instances?per_page=500", "GET /v2/instances?per_page=500&cursor=nextcur", "GET /v2/plans?type=all&per_page=500"])
    rec = routes()
    out, _ = run(rec, lambda: P().list_instances("fra"))
    check("vultr list_instances(region): client-side region filter", [x.name for x in out] == ["other-region"], out)
    rec = routes()
    out, _ = run(rec, lambda: P().list_instances(None, managed_only=True))
    check("vultr list_instances(None, managed_only): all regions, managed only", len(out) == len(rows) - 1 and all(x.managed for x in out), len(out))
    rec = Recorder().on("GET", "/v2/instances?per_page=500", (200, {"instances": [], "meta": META_END}))
    out, _ = run(rec, lambda: P().list_instances("*"))
    check("vultr list_instances: empty account makes no plans request", out == [] and len(rec.calls) == 1, rec.sequence())

    # --- get_instance
    rec = (Recorder().on("GET", f"/v2/instances/{VUL_INSTANCE}", (200, {"instance": vul_instance()})).on("GET", "/v2/plans?type=all&per_page=500", (200, VUL_PLANS)))
    inst, err = run(rec, lambda: P().get_instance("ewr", VUL_INSTANCE))
    check("vultr get_instance: parsed with price", inst and inst.id == VUL_INSTANCE and inst.state == "running" and inst.price_hourly == round(10 / 730, 6), (inst, err))
    sequence_ok("vultr get_instance", rec, [f"GET /v2/instances/{VUL_INSTANCE}", "GET /v2/plans?type=all&per_page=500"])

    # --- launch
    keys = "/v2/ssh-keys?per_page=500"
    OS = "/v2/os?per_page=500"
    existing = {"ssh_keys": [{"id": "k-old", "name": "laptop", "ssh_key": "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQExistingOther me@laptop", "date_created": "2024-01-01T00:00:00+00:00"}], "meta": META_END}
    new_key = {"ssh_key": {"id": "k-new", "name": "lakehouse-x", "ssh_key": SPEC.ssh_public_key, "date_created": "2025-03-01T10:15:00+00:00"}}
    vspec = LaunchSpec(**{**SPEC.__dict__, "region": "ewr", "machine_type": "vc2-1c-2gb"})
    created = {"instance": vul_instance(id="new-1", status="pending", power_status="running", server_status="none", main_ip="0.0.0.0", internal_ip="", disk=0,
                                        default_password="nreqnusibni-DEFAULT-PW", tags=["owner:lakehouse"])}

    def launch_routes(fresh_key: bool = True) -> Recorder:
        rec = (Recorder().on("GET", OS, (200, {"os": VUL_OS, "meta": META_END}))
               .on("GET", keys, (200, existing if fresh_key else {"ssh_keys": existing["ssh_keys"] + [{"id": "k-same", "name": "mine", "ssh_key": SPEC.ssh_public_key.rsplit(" ", 1)[0] + " other-comment"}], "meta": META_END}))
               .on("POST", "/v2/ssh-keys", (201, new_key)).on("POST", "/v2/firewalls", (201, {"firewall_group": {"id": VUL_GROUP, "description": "lakehouse-lh-demo", "instance_count": 0, "rule_count": 0, "max_rule_count": 50}}))
               .on("POST", f"/v2/firewalls/{VUL_GROUP}/rules", (201, {"firewall_rule": {"id": 1, "action": "accept", "ip_type": "v4", "protocol": "tcp", "port": "22", "subnet": "203.0.113.7", "subnet_size": 32}}))
               .on("POST", "/v2/instances", (202, created)))
        return rec

    rec = launch_routes()
    with capture() as cap:
        inst, err = run(rec, lambda: P().launch(vspec))
    rules = f"POST /v2/firewalls/{VUL_GROUP}/rules"
    sequence_ok("vultr launch", rec, [f"GET {OS}", f"GET {keys}", "POST /v2/ssh-keys", "POST /v2/firewalls", rules, rules, rules, "POST /v2/instances"])
    check("vultr launch: ssh key body {name, ssh_key}", rec.body("POST", "/v2/ssh-keys") == {"name": rec.body("POST", "/v2/ssh-keys")["name"], "ssh_key": SPEC.ssh_public_key}
          and rec.body("POST", "/v2/ssh-keys")["name"].startswith("lakehouse-"), rec.body("POST", "/v2/ssh-keys"))
    check("vultr launch: firewall group body {description: lakehouse-<name>}", rec.body("POST", "/v2/firewalls") == {"description": "lakehouse-lh-demo"}, rec.body("POST", "/v2/firewalls"))
    rule_bodies = [c["body"] for c in rec.calls if c["target"] == f"/v2/firewalls/{VUL_GROUP}/rules"]
    check("vultr launch: one rule per port (22, 5432, 8080): ip_type v4, tcp, subnet and subnet_size from allowed_cidr",
          rule_bodies == [{"ip_type": "v4", "protocol": "tcp", "subnet": "203.0.113.7", "subnet_size": 32, "port": str(p), "notes": f"lakehouse tcp {p}"} for p in (22, 5432, 8080)], rule_bodies)
    check("vultr launch: instance body (region, plan, label, hostname, os_id int default Ubuntu 24.04, sshkey_id, tags, firewall_group_id, backups disabled)",
          rec.body("POST", "/v2/instances") == {"region": "ewr", "plan": "vc2-1c-2gb", "label": "lh-demo", "hostname": "lh-demo", "os_id": 2284, "sshkey_id": ["k-new"],
                                                 "tags": ["owner:lakehouse"], "firewall_group_id": VUL_GROUP, "backups": "disabled"}, rec.body("POST", "/v2/instances"))
    check("vultr launch: returned Instance is pending, managed, 0.0.0.0 is not reported as an address",
          inst and (inst.id, inst.state, inst.public_ip, inst.managed, inst.ssh_user) == ("new-1", "pending", None, True, "root"), (inst, err))
    check("vultr launch: the one-time default_password from the response is not retained or leaked",
          "nreqnusibni-DEFAULT-PW" not in repr(inst) and "nreqnusibni-DEFAULT-PW" not in cap.getvalue() and TOKEN not in cap.getvalue(), cap.getvalue())
    rec = launch_routes(fresh_key=False)
    inst, err = run(rec, lambda: P().launch(vspec))
    seq = rec.sequence()
    check("vultr launch: an SSH key with the same key material (comment ignored) is reused, not registered twice",
          "POST /v2/ssh-keys" not in seq and rec.body("POST", "/v2/instances")["sshkey_id"] == ["k-same"], seq)
    rec = launch_routes()
    run(rec, lambda: P().launch(LaunchSpec(**{**vspec.__dict__, "image": "1743", "extra_ports": [], "allowed_cidr": "198.51.100.0/24", "name": "My_Host.01", "tags": {"owner": "lakehouse", "team": "data"}})))
    b = rec.body("POST", "/v2/instances")
    check("vultr launch: explicit image id skips /os lookup, label kept, hostname sanitised, /24 range, extra tags", f"GET {OS}" not in rec.sequence() and b["os_id"] == 1743
          and b["label"] == "My_Host.01" and b["hostname"] == "my-host-01" and b["tags"] == ["owner:lakehouse", "team:data"]
          and [c["body"]["subnet_size"] for c in rec.calls if c["target"].endswith("/rules")] == [24] and rec.body("POST", rules.split(" ", 1)[1])["subnet"] == "198.51.100.0", (b, rec.sequence()))
    rec = launch_routes()
    _, err = run(rec, lambda: P().launch(LaunchSpec(**{**vspec.__dict__, "image": "ubuntu-24"})))
    check("vultr launch: non numeric image refused locally before any change", err and err.code == "invalid" and not any(c["method"] == "POST" for c in rec.calls), (err, rec.sequence()))
    rec = launch_routes()
    _, err = run(rec, lambda: P().launch(LaunchSpec(**{**vspec.__dict__, "allowed_cidr": "2001:db8::/32"})))
    check("vultr launch: IPv6 source range refused locally with no request", err and err.code == "invalid" and not rec.calls, (err, rec.calls))

    # --- launch failures
    rec = launch_routes().on("POST", "/v2/instances", (422, VUL_ERRORS[422][0])).on("DELETE", f"/v2/firewalls/{VUL_GROUP}", (204, None))
    _, err = run(rec, lambda: P().launch(vspec))
    check("vultr launch failure: vendor reason surfaced (code invalid) and the new firewall group deleted",
          err and err.code == "invalid" and "Invalid plan." in str(err) and rec.sequence()[-2:] == ["POST /v2/instances", f"DELETE /v2/firewalls/{VUL_GROUP}"], (err, rec.sequence()))
    rec = launch_routes().on("POST", "/v2/instances", httpx.ReadTimeout("timed out"))
    _, err = run(rec, lambda: P().launch(vspec))
    check("vultr launch network error: code network, group left in place and said so, no DELETE sent",
          err and err.code == "network" and "left in place" in str(err) and VUL_GROUP in str(err) and not any(c["method"] == "DELETE" for c in rec.calls), (err, rec.sequence()))
    rec = launch_routes().on("POST", "/v2/instances", (422, VUL_ERRORS[422][0])).on("DELETE", f"/v2/firewalls/{VUL_GROUP}", (403, VUL_ERRORS[403][0]))
    _, err = run(rec, lambda: P().launch(vspec))
    check("vultr launch failure + group cleanup failure: both reasons reported, leftover named",
          err and "Invalid plan." in str(err) and VUL_GROUP in str(err) and "could not be removed" in str(err) and "Unauthorized IP" in str(err), err)
    rec = launch_routes().on("POST", f"/v2/firewalls/{VUL_GROUP}/rules", (400, {"error": "Invalid subnet.", "status": 400})).on("DELETE", f"/v2/firewalls/{VUL_GROUP}", (204, None))
    _, err = run(rec, lambda: P().launch(vspec))
    check("vultr launch: a rule failure stops before the instance is created and removes the group",
          err and "Invalid subnet." in str(err) and "POST /v2/instances" not in rec.sequence() and rec.sequence()[-1] == f"DELETE /v2/firewalls/{VUL_GROUP}", (err, rec.sequence()))

    # --- power
    for method, action in (("start", "start"), ("stop", "halt"), ("reboot", "reboot")):
        rec = Recorder().on("POST", f"/v2/instances/{VUL_INSTANCE}/{action}", (204, None))
        _, err = run(rec, lambda: getattr(P(), method)("ewr", VUL_INSTANCE))
        sequence_ok(f"vultr {method}", rec, [f"POST /v2/instances/{VUL_INSTANCE}/{action}"])
        check(f"vultr {method}: no request body, 204 accepted", err is None and rec.calls[0]["body"] is None, err)

    # --- terminate
    grp = lambda desc, count: {"firewall_group": {"id": VUL_GROUP, "description": desc, "date_created": "2025-03-01T10:15:20+00:00", "instance_count": count, "rule_count": 3, "max_rule_count": 50}}  # noqa: E731
    inst_url, grp_url = f"/v2/instances/{VUL_INSTANCE}", f"/v2/firewalls/{VUL_GROUP}"
    base = lambda: Recorder().on("GET", inst_url, (200, {"instance": vul_instance()}))  # noqa: E731
    rec = base().on("GET", grp_url, (200, grp("lakehouse-lh-demo", 1))).on("DELETE", inst_url, (204, None)).on("DELETE", grp_url, (204, None))
    _, err = run(rec, lambda: P().terminate("ewr", VUL_INSTANCE))
    sequence_ok("vultr terminate", rec, [f"GET {inst_url}", f"GET {grp_url}", f"DELETE {inst_url}", f"DELETE {grp_url}"])
    check("vultr terminate: instance then its own per-instance firewall group", err is None, err)
    rec = base().on("GET", grp_url, (200, grp("lakehouse-lh-demo", 1))).on("DELETE", inst_url, (204, None)).on(
        "DELETE", grp_url, [(400, {"error": "Unable to remove firewall group while instances still use it.", "status": 400}), (204, None)])
    _, err = run(rec, lambda: P().terminate("ewr", VUL_INSTANCE))
    check("vultr terminate: group delete is retried while the vendor still refuses it", err is None and rec.sequence().count(f"DELETE {grp_url}") == 2, (err, rec.sequence()))
    rec = base().on("GET", grp_url, (200, grp("lakehouse-lh-demo", 1))).on("DELETE", inst_url, (204, None)).on(
        "DELETE", grp_url, (400, {"error": "Unable to remove firewall group while instances still use it.", "status": 400}))
    _, err = run(rec, lambda: P().terminate("ewr", VUL_INSTANCE))
    check("vultr terminate: persistent group failure reported truthfully after the instance was deleted (1 try + 3 retries)",
          err and "was deleted" in str(err) and VUL_GROUP in str(err) and "Unable to remove firewall group" in str(err) and rec.sequence().count(f"DELETE {grp_url}") == 4, (err, rec.sequence()))
    rec = base().on("GET", grp_url, (200, grp("lakehouse-lh-demo", 1))).on("DELETE", inst_url, (204, None)).on("DELETE", grp_url, (403, VUL_ERRORS[403][0]))
    _, err = run(rec, lambda: P().terminate("ewr", VUL_INSTANCE))
    check("vultr terminate: permission failure on the group is not retried", err and err.code == "permission" and rec.sequence().count(f"DELETE {grp_url}") == 1, (err, rec.sequence()))
    rec = base().on("GET", grp_url, (200, grp("lakehouse-lh-demo", 1))).on("DELETE", inst_url, (204, None)).on("DELETE", grp_url, (404, VUL_ERRORS[404][0]))
    _, err = run(rec, lambda: P().terminate("ewr", VUL_INSTANCE))
    check("vultr terminate: a group that is already gone is not an error", err is None, err)
    for desc, count, label in (("corp-default", 1, "foreign group"), ("lakehouse-shared", 3, "group shared with other instances")):
        rec = base().on("GET", grp_url, (200, grp(desc, count))).on("DELETE", inst_url, (204, None))
        _, err = run(rec, lambda: P().terminate("ewr", VUL_INSTANCE))
        check(f"vultr terminate: {label} is left alone", err is None and rec.sequence() == [f"GET {inst_url}", f"GET {grp_url}", f"DELETE {inst_url}"], (err, rec.sequence()))
    rec = Recorder().on("GET", inst_url, (200, {"instance": vul_instance(firewall_group_id="")})).on("DELETE", inst_url, (204, None))
    _, err = run(rec, lambda: P().terminate("ewr", VUL_INSTANCE))
    check("vultr terminate: instance without a firewall group makes no firewall calls", err is None and rec.sequence() == [f"GET {inst_url}", f"DELETE {inst_url}"], (err, rec.sequence()))
    rec = Recorder().on("GET", inst_url, (404, VUL_ERRORS[404][0]))
    _, err = run(rec, lambda: P().terminate("ewr", VUL_INSTANCE))
    check("vultr terminate: unknown instance fails with not_found before anything is deleted", err and err.code == "not_found" and rec.sequence() == [f"GET {inst_url}"], (err, rec.sequence()))

    # --- error mapping
    for status, (body_, code, text) in VUL_ERRORS.items():
        rec = Recorder().on("GET", inst_url, (status, body_))
        _, err = run(rec, lambda: P().get_instance("ewr", VUL_INSTANCE))
        check(f"vultr error {status}: code {code}, message carries vendor text", err and err.code == code and text in str(err) and str(status) in str(err) and TOKEN not in str(err), err)
    rec = Recorder().on("GET", inst_url, (400, {"error": "Invalid region.", "status": 400}))
    _, err = run(rec, lambda: P().get_instance("ewr", VUL_INSTANCE))
    check("vultr error 400: code invalid, vendor text", err and err.code == "invalid" and "Invalid region." in str(err), err)
    for exc in (httpx.ConnectError("refused"), httpx.ReadTimeout("slow")):
        _, err = run(Recorder().on("GET", inst_url, exc), lambda: P().get_instance("ewr", VUL_INSTANCE))
        check(f"vultr transport error {type(exc).__name__}: code network", err and err.code == "network" and "api.vultr.com" in str(err), err)
    rec = Recorder().on("GET", "/v2/regions?per_page=500", (502, None))
    _, err = run(rec, P().regions)
    check("vultr error with empty body falls back to the HTTP reason, code api", err and err.code == "api" and "502" in str(err), err)
    _, err = run(Recorder(), vultr.VultrProvider({"token": ""}).regions)
    check("vultr: empty API key rejected before any request", err is not None and err.code == "invalid", err)


def main() -> int:
    for fn in (linode_tests, vultr_tests):
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - a crashing scenario is a failed verification, reported with its traceback
            import traceback
            traceback.print_exc()
            check(f"{fn.__name__} completed without an unexpected exception", False, f"{type(e).__name__}: {e}")
    failed = RESULTS.count(False)
    print(f"\n{RESULTS.count(True)} passed, {failed} failed ({len(RESULTS)} checks). No network access was used; vendor responses are canned.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
