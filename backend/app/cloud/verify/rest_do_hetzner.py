# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request-shape verification of the DigitalOcean and Hetzner providers. No network, no real accounts.

Run: `.venv/bin/python -m app.cloud.verify.rest_do_hetzner`

httpx's transport is replaced by a strict recorder: every request must match the next scripted step (method, exact
path, exact query), must carry `Authorization: Bearer <token>`, and its JSON body is checked field by field. The canned
responses copy the shapes in the vendor references (DigitalOcean OpenAPI spec, Hetzner Cloud OpenAPI spec). This proves
the provider code builds the requests we believe the APIs want and parses the documented responses. It does not prove
the vendors accept those requests: that needs a real account.
"""
import contextlib
import json
import re
import subprocess
import secrets
import sys
import tempfile
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from app.cloud import keys
from app.cloud.providers import digitalocean, hetzner
from app.cloud.providers.base import LaunchSpec, ProviderError

TOKEN = "test-" + secrets.token_hex(12)
PRIVATE, PUBLIC = keys.generate_keypair()
CIDR = "203.0.113.7/32"
DO_HOST, HZ_HOST = "https://api.digitalocean.com/v2", "https://api.hetzner.cloud/v1"
ANY = object()


# ------------------------------------------------------------------ recorder

@dataclass
class Call:
    method: str
    url: str
    path: str
    query: dict[str, str]
    headers: httpx.Headers
    json: Any


@dataclass
class Step:
    method: str
    path: str
    query: dict[str, str] | None = None  # None: the request must carry no query string
    status: int = 200
    body: Any = None  # a value, or a callable(Call) building the response from the request
    check: Callable[[Call], None] | None = None
    raises: Exception | None = None
    text: str | None = None


@dataclass
class Recorder:
    steps: list[Step]
    calls: list[Call] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    ids: dict[str, Any] = field(default_factory=dict)  # values for {name} placeholders in scripted paths

    def handler(self, request: httpx.Request) -> httpx.Response:
        call = Call(request.method, str(request.url), request.url.path, dict(request.url.params), request.headers,
                    json.loads(request.content) if request.content else None)
        self.calls.append(call)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            self.errors.append(f"{call.method} {call.path}: Authorization header is {request.headers.get('authorization')!r}")
        if not self.steps:
            self.errors.append(f"unexpected extra request {call.method} {call.url}")
            return httpx.Response(599, json={"message": "unexpected request"})
        step = self.steps.pop(0)
        want_query = step.query or {}
        want_path = step.path.format(**self.ids) if "{" in step.path else step.path
        if (call.method, call.path, call.query) != (step.method, want_path, want_query):
            self.errors.append(f"expected {step.method} {step.path} {want_query}, got {call.method} {call.path} {call.query}")
            return httpx.Response(599, json={"message": "unexpected request"})
        if step.check:
            try:
                step.check(call)
            except AssertionError as e:
                self.errors.append(f"{call.method} {call.path}: {e}")
        if step.raises:
            raise step.raises
        if step.text is not None:
            return httpx.Response(step.status, text=step.text)
        body = step.body(call) if callable(step.body) else step.body
        if body is None:
            return httpx.Response(step.status)
        return httpx.Response(step.status, json=body)

    def finish(self) -> None:
        if self.steps:
            self.errors.append(f"{len(self.steps)} scripted request(s) never happened, next: {self.steps[0].method} {self.steps[0].path}")
        assert not self.errors, "; ".join(self.errors)


@contextlib.contextmanager
def transport(steps: list[Step], ids: dict[str, Any] | None = None):
    rec = Recorder(list(steps), ids=ids if ids is not None else {})
    original = httpx.Client

    class Mocked(original):  # type: ignore[misc, valid-type]
        def __init__(self, *a: Any, **kw: Any):
            super().__init__(*a, transport=httpx.MockTransport(rec.handler), **kw)

    httpx.Client = Mocked  # type: ignore[misc]
    try:
        yield rec
    finally:
        httpx.Client = original  # type: ignore[misc]


def eq(actual: Any, expected: Any, what: str) -> None:
    assert actual == expected, f"{what}: expected {expected!r}, got {actual!r}"


def raises(code: str, fn: Callable[[], Any]) -> ProviderError:
    try:
        fn()
    except ProviderError as e:
        eq(e.code, code, f"error code of '{e}'")
        return e
    raise AssertionError("expected ProviderError, nothing was raised")


# ------------------------------------------------------------------ test registry

TESTS: list[tuple[str, Callable[[], None]]] = []


def test(name: str):
    def deco(fn: Callable[[], None]):
        TESTS.append((name, fn))
        return fn
    return deco


def spec(**kw: Any) -> LaunchSpec:
    base = dict(name="lh-box", region="nyc3", machine_type="s-1vcpu-1gb", image=None, disk_gb=30, ssh_public_key=PUBLIC,
                allowed_cidr=CIDR, extra_ports=[8080, 5432], tags={"owner": "lakehouse", "team": "data"})
    return LaunchSpec(**{**base, **kw})


def ssh_md5(public_line: str) -> str:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d, "k.pub")
        p.write_text(public_line + "\n")
        out = subprocess.run(["ssh-keygen", "-E", "md5", "-lf", str(p)], capture_output=True, text=True, check=True).stdout
    return re.search(r"MD5:((?:[0-9a-f]{2}:){15}[0-9a-f]{2})", out).group(1)  # type: ignore[union-attr]


# ================================================================== DigitalOcean fixtures

PAGE_QS = {"per_page": "200", "page": "1"}


def do_page(key: str, items: list[Any], nxt: str | None = None) -> dict[str, Any]:
    pages = {"next": nxt} if nxt else {}
    return {key: items, "links": {"pages": pages}, "meta": {"total": len(items)}}


def do_droplet(did: int = 3164444, name: str = "lh-box", status: str = "active", region: str = "nyc3",
               tags: tuple[str, ...] = ("owner:lakehouse", "team:data", "lh-fw-lh-box-ab12cd"),
               public: str | None = "104.236.32.182", private: str | None = "10.128.192.124") -> dict[str, Any]:
    v4 = ([{"ip_address": private, "netmask": "255.255.0.0", "gateway": "10.128.192.1", "type": "private"}] if private else []) \
        + ([{"ip_address": public, "netmask": "255.255.192.0", "gateway": "104.236.32.1", "type": "public"}] if public else [])
    return {
        "id": did, "name": name, "memory": 1024, "vcpus": 1, "disk": 25, "locked": False, "status": status,
        "kernel": None, "created_at": "2020-07-21T18:37:44Z", "features": ["private_networking", "ipv6"], "backup_ids": [],
        "next_backup_window": None, "snapshot_ids": [],
        "image": {"id": 6918990, "name": "24.04 (LTS) x64", "distribution": "Ubuntu", "slug": "ubuntu-24-04-x64", "public": True,
                  "regions": ["nyc3"], "created_at": "2024-04-25T20:31:11Z", "min_disk_size": 15, "type": "base",
                  "size_gigabytes": 2.36, "description": "Ubuntu 24.04 x64", "tags": [], "status": "available"},
        "volume_ids": [],
        "size": {"slug": "s-1vcpu-1gb", "memory": 1024, "vcpus": 1, "disk": 25, "transfer": 1.0, "price_monthly": 6.0,
                 "price_hourly": 0.00893, "regions": ["nyc1", "nyc3"], "available": True, "description": "Basic"},
        "size_slug": "s-1vcpu-1gb", "networks": {"v4": v4, "v6": []},
        "region": {"name": "New York 3", "slug": region, "features": ["backups"], "available": True, "sizes": ["s-1vcpu-1gb"]},
        "tags": list(tags), "vpc_uuid": "760e09ef-dc84-11e8-981e-3cfdfeaae000"}


DO_REGIONS = [
    {"name": "New York 3", "slug": "nyc3", "features": ["backups", "ipv6"], "available": True, "sizes": ["s-1vcpu-1gb"]},
    {"name": "Frankfurt 1", "slug": "fra1", "features": ["backups"], "available": True, "sizes": ["s-1vcpu-1gb"]},
    {"name": "San Francisco 1", "slug": "sfo1", "features": [], "available": False, "sizes": []},
]
DO_SIZES = [
    {"slug": "s-2vcpu-4gb", "memory": 4096, "vcpus": 2, "disk": 80, "transfer": 4.0, "price_monthly": 24.0, "price_hourly": 0.03571,
     "regions": ["nyc3", "fra1"], "available": True, "description": "Basic"},
    {"slug": "s-1vcpu-1gb", "memory": 1024, "vcpus": 1, "disk": 25, "transfer": 1.0, "price_monthly": 6.0, "price_hourly": 0.00893,
     "regions": ["nyc3", "fra1"], "available": True, "description": "Basic"},
    {"slug": "s-1vcpu-512mb-10gb", "memory": 512, "vcpus": 1, "disk": 10, "transfer": 0.5, "price_monthly": 4.0, "price_hourly": 0.00595,
     "regions": ["fra1"], "available": True, "description": "Basic"},
    {"slug": "s-8vcpu-16gb", "memory": 16384, "vcpus": 8, "disk": 320, "transfer": 6.0, "price_monthly": 96.0, "price_hourly": 0.14286,
     "regions": ["nyc3"], "available": False, "description": "Basic"},
    {"slug": "gpu-h100x1-80gb", "memory": 245760, "vcpus": 20, "disk": 720, "transfer": 15.0, "price_monthly": 2000.0, "price_hourly": 3.39,
     "regions": ["nyc3"], "available": True, "description": "GPU", "gpu_info": {"count": 1, "model": "nvidia_h100", "vram": {"amount": 80, "unit": "gib"}}},
]
DO_IMAGES = [
    {"id": 1, "name": "24.04 (LTS) x64", "type": "base", "distribution": "Ubuntu", "slug": "ubuntu-24-04-x64", "public": True,
     "regions": ["nyc3", "fra1"], "min_disk_size": 15, "size_gigabytes": 2.36, "status": "available", "tags": [], "created_at": "2024-04-25T20:31:11Z"},
    {"id": 2, "name": "22.04 (LTS) x64", "type": "base", "distribution": "Ubuntu", "slug": "ubuntu-22-04-x64", "public": True,
     "regions": ["nyc3", "fra1"], "min_disk_size": 7, "size_gigabytes": 2.3, "status": "available", "tags": [], "created_at": "2022-04-20T20:31:11Z"},
    {"id": 3, "name": "20.04 (LTS) x64", "type": "base", "distribution": "Ubuntu", "slug": "ubuntu-20-04-x64", "public": True,
     "regions": ["nyc3"], "min_disk_size": 7, "size_gigabytes": 2.0, "status": "available", "tags": [], "created_at": "2020-04-20T20:31:11Z"},
    {"id": 4, "name": "12 x64", "type": "base", "distribution": "Debian", "slug": "debian-12-x64", "public": True,
     "regions": ["nyc3"], "min_disk_size": 7, "size_gigabytes": 2.0, "status": "available", "tags": [], "created_at": "2023-06-10T20:31:11Z"},
    {"id": 5, "name": "26.04 (LTS) x64", "type": "base", "distribution": "Ubuntu", "slug": "ubuntu-24-04-x64-arm", "public": True,
     "regions": ["fra1"], "min_disk_size": 7, "size_gigabytes": 2.0, "status": "available", "tags": [], "created_at": "2024-06-10T20:31:11Z"},
]
DO_ACTION = {"action": {"id": 36804636, "status": "in-progress", "type": "power_off", "started_at": "2020-11-14T16:29:21Z",
                        "completed_at": None, "resource_id": 3164444, "resource_type": "droplet", "region_slug": "nyc3"}}
DO_KEY = {"ssh_key": {"id": 512190, "fingerprint": "3b:16:bf:e4:8b:00:8b:b8:59:8c:a9:d3:f0:19:45:fa", "public_key": "ssh-ed25519 AAAA", "name": "x"}}
DO_ERR = {
    401: {"id": "unauthorized", "message": "Unable to authenticate you"},
    403: {"id": "forbidden", "message": "You are not authorized to perform this operation"},
    404: {"id": "not_found", "message": "The resource you requested could not be found."},
    422: {"id": "unprocessable_entity", "message": "Name can only contain valid hostname characters"},
    429: {"id": "too_many_requests", "message": "API Rate limit exceeded."},
}


def do() -> digitalocean.DigitalOceanProvider:
    return digitalocean.DigitalOceanProvider({"token": TOKEN})


# ------------------------------------------------------------------ DigitalOcean tests

@test("do: provider info")
def _() -> None:
    i = digitalocean.PROVIDER.info
    eq((i.id, i.kind, i.location_label, i.custom_disk, i.supports_instances), ("digitalocean", "vps", "Region", False, True), "info")
    f = i.fields
    eq(len(f), 1, "fields")
    eq((f[0].key, f[0].type, f[0].secret, f[0].required), ("token", "password", True, True), "token field")
    assert {"droplet:create", "droplet:delete", "firewall:create", "ssh_key:create", "tag:create", "account:read"} <= set(i.permissions)
    eq(do().ssh_user(None), "root", "ssh user")
    eq(do().ssh_user("ubuntu-24-04-x64"), "root", "ssh user for image")


@test("do: key fingerprint equals ssh-keygen md5")
def _() -> None:
    eq(digitalocean._fingerprint(PUBLIC), ssh_md5(PUBLIC), "fingerprint")


@test("do: validate ok -> GET /v2/account, identity email + team")
def _() -> None:
    body = {"account": {"droplet_limit": 25, "floating_ip_limit": 3, "email": "sammy@example.com", "name": "Sammy", "uuid": "b6fr89dbf6d9156cace5f3c78dc9851d957381ef",
                        "email_verified": True, "status": "active", "status_message": "", "team": {"uuid": "5df3e3004a17e242b7c20ca6c9fc25b701a47ece", "name": "Lakehouse"}}}
    with transport([Step("GET", "/v2/account", body=body)]) as rec:
        v = do().validate()
    rec.finish()
    eq((v.ok, v.identity), (True, "sammy@example.com (team Lakehouse)"), "validation")
    assert v.verified and "25" in v.detail
    eq(len(v.warnings), 1, "warnings (write scope note only)")


@test("do: validate warns on locked account / unverified email")
def _() -> None:
    body = {"account": {"droplet_limit": 0, "floating_ip_limit": 0, "email": "a@b.co", "uuid": "u", "email_verified": False,
                        "status": "locked", "status_message": "Account locked for billing"}}
    with transport([Step("GET", "/v2/account", body=body)]) as rec:
        v = do().validate()
    rec.finish()
    eq(v.identity, "a@b.co", "identity without team")
    assert any("locked" in w and "Account locked for billing" in w for w in v.warnings) and any("not verified" in w for w in v.warnings), v.warnings


@test("do: validate 401 / transport error -> ok=False with the real reason")
def _() -> None:
    with transport([Step("GET", "/v2/account", status=401, body=DO_ERR[401])]) as rec:
        v = do().validate()
    rec.finish()
    assert not v.ok and "401" in v.detail and "Unable to authenticate you" in v.detail and "unauthorized" in v.detail, v.detail
    with transport([Step("GET", "/v2/account", raises=httpx.ConnectError("dns failure"))]) as rec:
        v = do().validate()
    rec.finish()
    assert not v.ok and "cannot reach api.digitalocean.com" in v.detail and "dns failure" in v.detail, v.detail


@test("do: regions -> /v2/regions, available only")
def _() -> None:
    with transport([Step("GET", "/v2/regions", PAGE_QS, body=do_page("regions", DO_REGIONS))]) as rec:
        r = do().regions()
    rec.finish()
    eq([(x.id, x.name) for x in r], [("nyc3", "New York 3"), ("fra1", "Frankfurt 1")], "regions")


@test("do: machine_types -> /v2/sizes paged, region + available filter, MB->GB, disk, price")
def _() -> None:
    nxt = f"{DO_HOST}/sizes?page=2&per_page=200"
    steps = [Step("GET", "/v2/sizes", PAGE_QS, body=do_page("sizes", DO_SIZES[:2], nxt)),
             Step("GET", "/v2/sizes", {"per_page": "200", "page": "2"}, body=do_page("sizes", DO_SIZES[2:]))]
    with transport(steps) as rec:
        t = do().machine_types("nyc3")
    rec.finish()
    eq([x.id for x in t], ["s-1vcpu-1gb", "s-2vcpu-4gb", "gpu-h100x1-80gb"], "ids sorted by price, unavailable and other-region dropped")
    small = t[0]
    eq((small.vcpus, small.memory_gb, small.disk_gb, small.price_hourly, small.currency, small.arch), (1, 1.0, 25, 0.00893, "USD", "x86_64"), "small")
    eq(t[1].memory_gb, 4.0, "4 GB")
    assert "1x nvidia_h100" in t[2].description, t[2].description
    with transport(steps) as rec:
        eq(do().price_hourly("fra1", "s-1vcpu-512mb-10gb"), 0.00595, "price_hourly via machine_types")
    rec.finish()


@test("do: images -> /v2/images?type=distribution, Ubuntu 24.04 default + 22.04 only")
def _() -> None:
    with transport([Step("GET", "/v2/images", {"type": "distribution", **PAGE_QS}, body=do_page("images", DO_IMAGES))]) as rec:
        imgs = do().images("nyc3")
    rec.finish()
    eq([(i.id, i.version, i.default, i.min_disk_gb, i.os) for i in imgs],
       [("ubuntu-24-04-x64", "24.04", True, 15, "ubuntu"), ("ubuntu-22-04-x64", "22.04", False, 7, "ubuntu")], "images")
    eq(imgs[0].name, "Ubuntu 24.04 LTS", "image name")


@test("do: list_instances paginates, decodes tags, maps IPs/specs, all states")
def _() -> None:
    d1 = [do_droplet(1, "a", "new"), do_droplet(2, "b", "active"), do_droplet(3, "c", "off", region="fra1", private=None),
          do_droplet(4, "d", "archive", public=None, private=None, tags=("web", "env:prod", "k=v"))]
    d2 = [do_droplet(5, "e", "weird")]
    steps = [Step("GET", "/v2/droplets", PAGE_QS, body=do_page("droplets", d1, f"{DO_HOST}/droplets?page=2&per_page=200")),
             Step("GET", "/v2/droplets", {"per_page": "200", "page": "2"}, body=do_page("droplets", d2))]
    with transport(steps) as rec:
        items = do().list_instances("*")
    rec.finish()
    eq([i.state for i in items], ["pending", "running", "stopped", "terminated", "unknown"], "states")
    a, b, c, d, _e = items
    eq((a.id, a.name, a.region, a.machine_type, a.public_ip, a.private_ip, a.created_at), ("1", "a", "nyc3", "s-1vcpu-1gb", "104.236.32.182", "10.128.192.124", "2020-07-21T18:37:44Z"), "instance fields")
    eq((a.disk_gb, a.vcpus, a.memory_gb, a.price_hourly, a.image, a.ssh_user), (25, 1, 1.0, 0.00893, "ubuntu-24-04-x64", "root"), "instance sizing")
    eq(a.tags, {"owner": "lakehouse", "team": "data", "lh-fw-lh-box-ab12cd": ""}, "tag decode")
    assert a.managed and b.managed
    eq(c.private_ip, None, "no private ip")
    eq(d.tags, {"web": "", "env": "prod", "k=v": ""}, "plain tags kept, k:v decoded")
    assert not d.managed
    eq((d.public_ip, d.private_ip), (None, None), "no addresses")


@test("do: list_instances region filter is client side; None = all; managed_only sends tag_name")
def _() -> None:
    d = [do_droplet(1, "a", region="nyc3"), do_droplet(2, "b", region="fra1")]
    with transport([Step("GET", "/v2/droplets", PAGE_QS, body=do_page("droplets", d))]) as rec:
        eq([i.name for i in do().list_instances("fra1")], ["b"], "region filter")
    rec.finish()
    with transport([Step("GET", "/v2/droplets", PAGE_QS, body=do_page("droplets", d))]) as rec:
        eq([i.name for i in do().list_instances(None)], ["a", "b"], "None = all regions")
    rec.finish()
    with transport([Step("GET", "/v2/droplets", {"tag_name": "owner:lakehouse", **PAGE_QS}, body=do_page("droplets", d[:1]))]) as rec:
        eq([i.name for i in do().list_instances("*", managed_only=True)], ["a"], "managed only")
    rec.finish()


@test("do: get_instance request, region mismatch, bad id")
def _() -> None:
    with transport([Step("GET", "/v2/droplets/3164444", body={"droplet": do_droplet()})]) as rec:
        eq(do().get_instance("nyc3", "3164444").id, "3164444", "id")
    rec.finish()
    with transport([Step("GET", "/v2/droplets/3164444", body={"droplet": do_droplet()})]) as rec:
        raises("not_found", lambda: do().get_instance("fra1", "3164444"))
    rec.finish()
    with transport([]) as rec:
        raises("invalid", lambda: do().get_instance("nyc3", "../account"))
    rec.finish()
    with transport([Step("GET", "/v2/droplets/9", status=404, body=DO_ERR[404])]) as rec:
        e = raises("not_found", lambda: do().get_instance("nyc3", "9"))
    rec.finish()
    assert "could not be found" in str(e) and "404" in str(e), str(e)


def launch_steps(*, key: Step | list[Step], tail: list[Step], ids: dict[str, Any]) -> list[Step]:
    """Shared request sequence of a launch: key, tag, firewall, droplet. ids collects what the checks observe."""
    def tag_check(c: Call) -> None:
        assert re.fullmatch(r"lh-fw-lh-box-[0-9a-f]{6}", c.json["name"]), c.json
        eq(set(c.json), {"name"}, "tag body keys")
        ids["fw"] = c.json["name"]

    def fw_check(c: Call) -> None:
        fw = ids["fw"]
        eq(c.json, {
            "name": fw,
            "inbound_rules": [{"protocol": "tcp", "ports": p, "sources": {"addresses": [CIDR]}} for p in ("22", "8080", "5432")],
            "outbound_rules": [{"protocol": pr, "ports": "0", "destinations": {"addresses": ["0.0.0.0/0", "::/0"]}} for pr in ("tcp", "udp", "icmp")],
            "tags": [fw]}, "firewall body")

    fw_resp = {"firewall": {"id": "bb4b2611-3d72-467b-8602-280330ecd65c", "name": "x", "status": "waiting", "droplet_ids": [], "tags": ["x"],
                            "inbound_rules": [], "outbound_rules": [], "created_at": "2020-05-23T21:24:00Z", "pending_changes": []}}
    return [*(key if isinstance(key, list) else [key]),
            Step("POST", "/v2/tags", status=201, body={"tag": {"name": "x", "resources": {"count": 0, "droplets": {"count": 0}}}}, check=tag_check),
            Step("POST", "/v2/firewalls", status=202, body=fw_resp, check=fw_check), *tail]


def key_ok(ids: dict[str, Any]) -> Step:
    def check(c: Call) -> None:
        eq(set(c.json), {"name", "public_key"}, "key body keys")
        assert re.fullmatch(r"lh-key-lh-box-[0-9a-f]{6}", c.json["name"]), c.json["name"]
        eq(c.json["public_key"], PUBLIC, "public key sent verbatim")
        ids["key"] = c.json["name"]
    return Step("POST", "/v2/account/keys", status=201, body={"ssh_key": {**DO_KEY["ssh_key"], "id": 512190, "name": "lh-key"}}, check=check)


def droplet_check(ids: dict[str, Any], ssh_key: int) -> Callable[[Call], None]:
    def check(c: Call) -> None:
        eq(c.json, {"name": "lh-box", "region": "nyc3", "size": "s-1vcpu-1gb", "image": "ubuntu-24-04-x64", "ssh_keys": [ssh_key],
                    "tags": ["owner:lakehouse", "team:data", ids["fw"]]}, "droplet create body")
        if "key" in ids:  # absent when an existing account key was reused
            assert ids["key"].replace("lh-key-", "lh-fw-") == ids["fw"], "key, tag and firewall share one launch id"
    return check


@test("do: launch -> key, tag, firewall, droplet (exact bodies), returns pending Instance with tags")
def _() -> None:
    ids: dict[str, Any] = {}
    created = do_droplet(77, "lh-box", "new", public=None, private=None)
    steps = launch_steps(key=key_ok(ids), ids=ids, tail=[
        Step("POST", "/v2/droplets", status=202, body={"droplet": created, "links": {"actions": []}}, check=droplet_check(ids, 512190))])
    with transport(steps) as rec:
        inst = do().launch(spec())
    rec.finish()
    eq((inst.id, inst.name, inst.state, inst.region, inst.machine_type, inst.public_ip, inst.ssh_user), ("77", "lh-box", "pending", "nyc3", "s-1vcpu-1gb", None, "root"), "instance")
    assert inst.managed and inst.tags["team"] == "data"
    eq((inst.disk_gb, inst.vcpus, inst.memory_gb), (25, 1, 1.0), "plan disk")


@test("do: launch ignores disk_gb and defaults image; reserved owner tag always present")
def _() -> None:
    ids: dict[str, Any] = {}

    def check(c: Call) -> None:
        eq(c.json["image"], "ubuntu-22-04-x64", "explicit image passed through")
        eq(c.json["tags"][0], "owner:lakehouse", "owner first")
        assert "disk" not in c.json and "disk_gb" not in c.json
    with transport(launch_steps(key=key_ok(ids), ids=ids, tail=[Step("POST", "/v2/droplets", status=202, body={"droplet": do_droplet(78, status="new")}, check=check)])) as rec:
        do().launch(spec(image="ubuntu-22-04-x64", tags={"team": "data"}, disk_gb=500, extra_ports=[8080, 5432]))
    rec.finish()


@test("do: launch reuses an existing account key on 'already in use' (lookup by md5 fingerprint)")
def _() -> None:
    ids: dict[str, Any] = {}
    fp = ssh_md5(PUBLIC)
    conflict = {"id": "unprocessable_entity", "message": "SSH Key is already in use on your account"}
    key_steps = [Step("POST", "/v2/account/keys", status=422, body=conflict),
                 Step("GET", f"/v2/account/keys/{fp}", body={"ssh_key": {"id": 999, "name": "laptop", "fingerprint": fp, "public_key": PUBLIC}})]
    steps = launch_steps(key=key_steps, ids=ids, tail=[Step("POST", "/v2/droplets", status=202, body={"droplet": do_droplet(79, status="new")}, check=droplet_check(ids, 999))])
    with transport(steps) as rec:
        do().launch(spec())
    rec.finish()


@test("do: key 422 that is not a duplicate is surfaced, nothing else created")
def _() -> None:
    with transport([Step("POST", "/v2/account/keys", status=422, body={"id": "unprocessable_entity", "message": "SSH Key is invalid"})]) as rec:
        e = raises("invalid", lambda: do().launch(spec()))
    rec.finish()
    assert "SSH Key is invalid" in str(e), str(e)
    with transport([Step("POST", "/v2/account/keys", status=403, body=DO_ERR[403])]) as rec:
        e = raises("permission", lambda: do().launch(spec()))
    rec.finish()
    assert "not authorized" in str(e)


@test("do: duplicate key but lookup 404 -> original vendor error")
def _() -> None:
    conflict = {"id": "unprocessable_entity", "message": "SSH Key is already in use on your account"}
    fp = ssh_md5(PUBLIC)
    with transport([Step("POST", "/v2/account/keys", status=422, body=conflict), Step("GET", f"/v2/account/keys/{fp}", status=404, body=DO_ERR[404])]) as rec:
        e = raises("invalid", lambda: do().launch(spec()))
    rec.finish()
    assert "already in use" in str(e)


@test("do: droplet create failure rolls back firewall, tag, key (reverse order) and keeps vendor message")
def _() -> None:
    ids: dict[str, Any] = {}
    bad = {"id": "unprocessable_entity", "message": "Size is not available in this region"}
    steps = launch_steps(key=key_ok(ids), ids=ids, tail=[
        Step("POST", "/v2/droplets", status=422, body=bad, check=droplet_check(ids, 512190)),
        Step("DELETE", f"/v2/firewalls/{FW_ID}", status=204), Step("DELETE", "/v2/tags/{fw}", status=204), Step("DELETE", "/v2/account/keys/512190", status=204)])
    with transport(steps, ids) as rec:
        e = raises("invalid", lambda: do().launch(spec()))
    rec.finish()
    assert "Size is not available in this region" in str(e) and "rolled back" in str(e), str(e)
    eq([c.method for c in rec.calls], ["POST", "POST", "POST", "POST", "DELETE", "DELETE", "DELETE"], "call sequence")


@test("do: rollback failures are named, not hidden")
def _() -> None:
    ids: dict[str, Any] = {}
    bad = {"id": "unprocessable_entity", "message": "Size is not available in this region"}
    steps = launch_steps(key=key_ok(ids), ids=ids, tail=[
        Step("POST", "/v2/droplets", status=422, body=bad),
        Step("DELETE", f"/v2/firewalls/{FW_ID}", status=403, body=DO_ERR[403]),
        Step("DELETE", "/v2/tags/{fw}", status=204), Step("DELETE", "/v2/account/keys/512190", status=404, body=DO_ERR[404])])
    with transport(steps, ids) as rec:
        e = raises("invalid", lambda: do().launch(spec()))
    rec.finish()
    msg = str(e)
    assert "Size is not available in this region" in msg and "could not remove" in msg and f"firewall {FW_ID}" in msg and "not authorized" in msg, msg
    assert "ssh key" not in msg, "a 404 on cleanup means already gone, not a leftover"
    assert "tag lh-fw" not in msg


@test("do: power actions")
def _() -> None:
    for fn, kind in (("start", "power_on"), ("stop", "power_off"), ("reboot", "reboot")):
        with transport([Step("POST", "/v2/droplets/3164444/actions", status=201, body=DO_ACTION, check=lambda c, k=kind: eq(c.json, {"type": k}, "action body"))]) as rec:
            eq(getattr(do(), fn)("nyc3", "3164444"), None, fn)
        rec.finish()
    with transport([Step("POST", "/v2/droplets/3164444/actions", status=422, body={"id": "unprocessable_entity", "message": "Droplet already has a pending event."})]) as rec:
        e = raises("invalid", lambda: do().stop("nyc3", "3164444"))
    rec.finish()
    assert "pending event" in str(e)


FW_TAG = "lh-fw-lh-box-ab12cd"
FW_ID = "bb4b2611-3d72-467b-8602-280330ecd65c"


def terminate_steps(shared: bool = False, fw_status: int = 204, keys_present: bool = True) -> list[Step]:
    other = [do_droplet(500, "other")] if shared else []
    steps = [Step("GET", "/v2/droplets/3164444", body={"droplet": do_droplet()}),
             Step("DELETE", "/v2/droplets/3164444", status=204),
             Step("GET", "/v2/droplets", {"tag_name": FW_TAG, "per_page": "2"}, body=do_page("droplets", other))]
    if shared:
        steps.append(Step("GET", "/v2/account/keys", PAGE_QS, body=do_page("ssh_keys", [{"id": 1, "name": "lh-key-lh-box-ab12cd", "fingerprint": "f", "public_key": "k"}])))
        steps.append(Step("DELETE", "/v2/account/keys/1", status=204))
        return steps
    steps += [Step("GET", "/v2/firewalls", PAGE_QS, body=do_page("firewalls", [{"id": "other-fw", "name": "unrelated"}, {"id": FW_ID, "name": FW_TAG}])),
              Step("GET", "/v2/account/keys", PAGE_QS, body=do_page("ssh_keys", [{"id": 8, "name": "laptop", "fingerprint": "f", "public_key": "k"}]
                                                                     + ([{"id": 512190, "name": "lh-key-lh-box-ab12cd", "fingerprint": "f", "public_key": "k"}] if keys_present else []))),
              Step("DELETE", f"/v2/firewalls/{FW_ID}", status=fw_status, body=None if fw_status == 204 else DO_ERR[403]),
              Step("DELETE", f"/v2/tags/{FW_TAG}", status=204)]
    if keys_present:
        steps.append(Step("DELETE", "/v2/account/keys/512190", status=204))
    return steps


@test("do: terminate -> delete droplet, then own firewall, tag and own key only")
def _() -> None:
    with transport(terminate_steps()) as rec:
        eq(do().terminate("nyc3", "3164444"), None, "terminate result")
    rec.finish()


@test("do: terminate with a reused (not ours) key never deletes it")
def _() -> None:
    with transport(terminate_steps(keys_present=False)) as rec:
        do().terminate("nyc3", "3164444")
    rec.finish()


@test("do: terminate reports a leftover firewall truthfully but still removes tag and key")
def _() -> None:
    with transport(terminate_steps(fw_status=403)) as rec:
        e = raises("api", lambda: do().terminate("nyc3", "3164444"))
    rec.finish()
    msg = str(e)
    assert "3164444 was deleted" in msg and f"firewall {FW_ID}" in msg and "not authorized" in msg and "manual cleanup" in msg, msg
    assert "tag " not in msg.split("remain")[1] and "ssh key" not in msg.split("remain")[1], msg


@test("do: terminate leaves a firewall that another droplet still uses and says so")
def _() -> None:
    with transport(terminate_steps(shared=True)) as rec:
        e = raises("api", lambda: do().terminate("nyc3", "3164444"))
    rec.finish()
    assert "still used by droplet 500" in str(e), str(e)


@test("do: terminate unknown droplet -> 404 and nothing deleted")
def _() -> None:
    with transport([Step("GET", "/v2/droplets/5", status=404, body=DO_ERR[404])]) as rec:
        raises("not_found", lambda: do().terminate("nyc3", "5"))
    rec.finish()


@test("do: error mapping 401/403/404/422/429, 5xx html, transport error")
def _() -> None:
    codes = {401: "auth", 403: "permission", 404: "not_found", 422: "invalid", 429: "quota"}
    for status, code in codes.items():
        with transport([Step("GET", "/v2/regions", PAGE_QS, status=status, body=DO_ERR[status])]) as rec:
            e = raises(code, lambda: do().regions())
        rec.finish()
        assert f"answered {status}" in str(e) and DO_ERR[status]["message"] in str(e) and DO_ERR[status]["id"] in str(e), str(e)
    with transport([Step("GET", "/v2/regions", PAGE_QS, status=502, text="<html>Bad Gateway</html>")]) as rec:
        e = raises("api", lambda: do().regions())
    rec.finish()
    assert "502" in str(e) and "Bad Gateway" in str(e)
    with transport([Step("GET", "/v2/regions", PAGE_QS, raises=httpx.ConnectTimeout("timed out"))]) as rec:
        e = raises("network", lambda: do().regions())
    rec.finish()
    assert "api.digitalocean.com" in str(e) and "timed out" in str(e)


@test("do: token never appears in an error message")
def _() -> None:
    with transport([Step("GET", "/v2/regions", PAGE_QS, status=401, body=DO_ERR[401])]) as rec:
        e = raises("auth", lambda: do().regions())
    rec.finish()
    assert TOKEN not in str(e)


# ================================================================== Hetzner fixtures

def hz_page(key: str, items: list[Any], nxt: int | None = None, page: int = 1) -> dict[str, Any]:
    return {key: items, "meta": {"pagination": {"page": page, "per_page": 50, "previous_page": page - 1 if page > 1 else None, "next_page": nxt,
                                                  "last_page": nxt or page, "total_entries": len(items)}}}


HZ_PAGE = {"per_page": "50", "page": "1"}


def hz_type(name: str = "cx22", cores: int = 2, memory: float = 4.0, disk: int = 40, arch: str = "x86", cpu: str = "shared",
            deprecated: bool = False, locs: tuple[tuple[str, bool], ...] = (("fsn1", True), ("nbg1", True), ("hel1", False)),
            price_net: dict[str, str] | None = None) -> dict[str, Any]:
    prices = price_net or {"fsn1": "0.0052", "nbg1": "0.0054", "hel1": "0.0056"}
    return {
        "id": 22, "name": name, "description": name.upper(), "cores": cores, "memory": memory, "disk": disk, "deprecated": deprecated,
        "prices": [{"location": loc, "price_hourly": {"net": net, "gross": f"{float(net) * 1.19:.4f}"},
                    "price_monthly": {"net": "3.2900", "gross": "3.9151"}, "included_traffic": 21990232555520,
                    "price_per_tb_traffic": {"net": "1.0000", "gross": "1.1900"}} for loc, net in prices.items()],
        "storage_type": "local", "cpu_type": cpu, "category": "Shared vCPU", "architecture": arch,
        "deprecation": {"announced": "2025-01-01T00:00:00Z", "unavailable_after": "2025-06-01T00:00:00Z"} if deprecated else None,
        "locations": [{"id": i, "name": n, "deprecation": None, "recommended": True, "available": av} for i, (n, av) in enumerate(locs, 1)]}


def hz_server(sid: int = 42, name: str = "lh-box", status: str = "running", loc: str = "fsn1", public: str | None = "203.0.113.50",
              labels: dict[str, str] | None = None, private: str | None = "10.0.0.2") -> dict[str, Any]:
    return {
        "id": sid, "name": name, "status": status, "created": "2025-03-01T10:00:00+00:00",
        "public_net": {"ipv4": {"id": 1, "ip": public, "blocked": False, "dns_ptr": "static.50.113.0.203.clients.your-server.de"} if public else None,
                       "ipv6": {"id": 2, "ip": "2001:db8::/64", "blocked": False, "dns_ptr": []}, "floating_ips": [],
                       "firewalls": [{"id": 38, "status": "applied"}]},
        "private_net": [{"network": 4711, "ip": private, "alias_ips": [], "mac_address": "86:00:ff:2a:7d:e1"}] if private else [],
        "server_type": hz_type(), "location": {"id": 1, "name": loc, "description": "Falkenstein DC Park 1", "country": "DE", "city": "Falkenstein",
                                               "latitude": 50.47612, "longitude": 12.370071, "network_zone": "eu-central"},
        "image": {"id": 4711, "type": "system", "status": "available", "name": "ubuntu-24.04", "description": "Ubuntu 24.04", "image_size": None,
                  "disk_size": 5, "created": "2024-04-25T00:00:00+00:00", "os_flavor": "ubuntu", "os_version": "24.04", "rapid_deploy": True,
                  "protection": {"delete": False}, "deprecated": None, "labels": {}, "architecture": "x86"},
        "iso": None, "rescue_enabled": False, "locked": False, "backup_window": None, "outgoing_traffic": 0, "ingoing_traffic": 0,
        "included_traffic": 21990232555520, "protection": {"delete": False, "rebuild": False},
        "labels": labels if labels is not None else {"owner": "lakehouse", "team": "data", "lh-instance": "lh-box-ab12cd"},
        "volumes": [], "load_balancers": [], "primary_disk_size": 40, "placement_group": None}


HZ_LOCATIONS = [
    {"id": 1, "name": "fsn1", "description": "Falkenstein DC Park 1", "country": "DE", "city": "Falkenstein", "latitude": 50.47612, "longitude": 12.370071, "network_zone": "eu-central"},
    {"id": 3, "name": "hel1", "description": "Helsinki DC Park 1", "country": "FI", "city": "Helsinki", "latitude": 60.16, "longitude": 24.93, "network_zone": "eu-central"},
    {"id": 5, "name": "ash", "description": "Ashburn, VA", "country": "US", "city": "Ashburn, VA", "latitude": 39.04, "longitude": -77.48, "network_zone": "us-east"},
]
HZ_ERR = {
    401: {"error": {"code": "unauthorized", "message": "unable to authenticate"}},
    403: {"error": {"code": "forbidden", "message": "insufficient permissions"}},
    404: {"error": {"code": "not_found", "message": "server not found"}},
    422: {"error": {"code": "invalid_input", "message": "invalid input in field 'name': is too long", "details": {"fields": [{"name": "name", "messages": ["is too long"]}]}}},
    429: {"error": {"code": "rate_limit_exceeded", "message": "limit of 3600 requests per hour reached"}},
}


def hz() -> hetzner.HetznerProvider:
    return hetzner.HetznerProvider({"token": TOKEN})


# ------------------------------------------------------------------ Hetzner tests

@test("hetzner: provider info")
def _() -> None:
    i = hetzner.PROVIDER.info
    eq((i.id, i.kind, i.location_label, i.custom_disk, i.supports_instances), ("hetzner", "vps", "Location", False, True), "info")
    f = i.fields
    eq(len(f), 1, "fields")
    eq((f[0].key, f[0].type, f[0].secret, f[0].required), ("token", "password", True, True), "token field")
    assert any("Read & Write" in p for p in i.permissions)
    eq(hz().ssh_user(None), "root", "ssh user")


@test("hetzner: key fingerprint equals ssh-keygen md5")
def _() -> None:
    eq(hetzner._fingerprint(PUBLIC), ssh_md5(PUBLIC), "fingerprint")


@test("hetzner: validate -> GET /v1/servers?per_page=1, fixed identity; 401 -> ok=False")
def _() -> None:
    with transport([Step("GET", "/v1/servers", {"per_page": "1"}, body=hz_page("servers", []))]) as rec:
        v = hz().validate()
    rec.finish()
    eq((v.ok, v.identity), (True, "Hetzner Cloud project (token accepted)"), "validation")
    assert v.verified and v.warnings
    with transport([Step("GET", "/v1/servers", {"per_page": "1"}, status=401, body=HZ_ERR[401])]) as rec:
        v = hz().validate()
    rec.finish()
    assert not v.ok and "401" in v.detail and "unable to authenticate" in v.detail and "unauthorized" in v.detail, v.detail
    with transport([Step("GET", "/v1/servers", {"per_page": "1"}, raises=httpx.ConnectError("no route"))]) as rec:
        v = hz().validate()
    rec.finish()
    assert not v.ok and "cannot reach api.hetzner.cloud" in v.detail


@test("hetzner: regions -> /v1/locations")
def _() -> None:
    with transport([Step("GET", "/v1/locations", HZ_PAGE, body=hz_page("locations", HZ_LOCATIONS))]) as rec:
        r = hz().regions()
    rec.finish()
    eq([(x.id, x.name, x.location) for x in r],
       [("fsn1", "Falkenstein, DE", "eu-central"), ("hel1", "Helsinki, FI", "eu-central"), ("ash", "Ashburn, VA, US", "us-east")], "regions")


@test("hetzner: machine_types -> server_types paged + pricing currency; location availability, deprecated skipped, net price, arch")
def _() -> None:
    types = [hz_type("cx22"), hz_type("cax11", 2, 4.0, 40, "arm", price_net={"fsn1": "0.0044", "nbg1": "0.0044", "hel1": "0.0044"}),
             hz_type("cpx11", deprecated=True), hz_type("ccx13", 2, 8.0, 80, cpu="dedicated", price_net={"fsn1": "0.0200"}, locs=(("fsn1", True),)),
             hz_type("cx32", 4, 8.0, 80)]
    steps = [Step("GET", "/v1/server_types", HZ_PAGE, body=hz_page("server_types", types[:3], 2)),
             Step("GET", "/v1/server_types", {"per_page": "50", "page": "2"}, body=hz_page("server_types", types[3:], None, 2)),
             Step("GET", "/v1/pricing", body={"pricing": {"currency": "EUR", "vat_rate": "19.0"}})]
    with transport(steps) as rec:
        t = hz().machine_types("fsn1")
    rec.finish()
    eq([x.id for x in t], ["cax11", "cx22", "cx32", "ccx13"], "sorted by net price then id; deprecated dropped")
    cax, cx = t[0], t[1]
    eq((cax.arch, cax.vcpus, cax.memory_gb, cax.disk_gb, cax.price_hourly, cax.currency), ("aarch64", 2, 4.0, 40, 0.0044, "EUR"), "arm type")
    eq((cx.arch, cx.price_hourly), ("x86_64", 0.0052), "x86 type uses price_hourly.net of the location")
    assert "dedicated" in t[3].description
    steps = [Step("GET", "/v1/server_types", HZ_PAGE, body=hz_page("server_types", types[:3], 2)),
             Step("GET", "/v1/server_types", {"per_page": "50", "page": "2"}, body=hz_page("server_types", types[3:], None, 2)),
             Step("GET", "/v1/pricing", body={"pricing": {"currency": "EUR"}})]
    with transport(steps) as rec:
        eq([x.id for x in hz().machine_types("hel1")], [], "hel1: cx22/cax11 unavailable there, ccx13 absent")
    rec.finish()
    steps = [Step("GET", "/v1/server_types", HZ_PAGE, body=hz_page("server_types", types[:3], 2)),
             Step("GET", "/v1/server_types", {"per_page": "50", "page": "2"}, body=hz_page("server_types", types[3:], None, 2)),
             Step("GET", "/v1/pricing", body={"pricing": {"currency": "EUR"}})]
    with transport(steps) as rec:
        eq([x.id for x in hz().machine_types("nbg1")], ["cax11", "cx22", "cx32"], "nbg1")
    rec.finish()


@test("hetzner: images -> /v1/images system ubuntu x86, 24.04 default + 22.04, deprecated skipped")
def _() -> None:
    def img(name: str, ver: str, dep: str | None = None) -> dict[str, Any]:
        return {"id": 1, "type": "system", "status": "available", "name": name, "description": f"Ubuntu {ver}", "image_size": None, "disk_size": 5,
                "created": "2024-04-25T00:00:00+00:00", "os_flavor": "ubuntu", "os_version": ver, "rapid_deploy": True, "deprecated": dep, "labels": {}, "architecture": "x86"}
    items = [img("ubuntu-22.04", "22.04"), img("ubuntu-24.04", "24.04"), img("ubuntu-20.04", "20.04"), img("ubuntu-18.04", "18.04", "2023-05-31T00:00:00Z")]
    q = {"type": "system", "os_flavor": "ubuntu", "architecture": "x86", "status": "available", **HZ_PAGE}
    with transport([Step("GET", "/v1/images", q, body=hz_page("images", items))]) as rec:
        imgs = hz().images("fsn1")
    rec.finish()
    eq([(i.id, i.version, i.default, i.min_disk_gb) for i in imgs], [("ubuntu-24.04", "24.04", True, 5), ("ubuntu-22.04", "22.04", False, 5)], "images")


@test("hetzner: list_instances paginates, labels round trip, states, location filter, managed selector")
def _() -> None:
    s1 = [hz_server(1, "a", "initializing"), hz_server(2, "b", "starting"), hz_server(3, "c", "running"), hz_server(4, "d", "stopping"),
          hz_server(5, "e", "off", loc="nbg1", public=None, private=None, labels={"purpose": "x"})]
    s2 = [hz_server(6, "f", "deleting"), hz_server(7, "g", "migrating"), hz_server(8, "h", "mystery")]
    steps = [Step("GET", "/v1/servers", HZ_PAGE, body=hz_page("servers", s1, 2)),
             Step("GET", "/v1/servers", {"per_page": "50", "page": "2"}, body=hz_page("servers", s2, None, 2))]
    with transport(steps) as rec:
        items = hz().list_instances("*")
    rec.finish()
    eq([i.state for i in items], ["pending", "pending", "running", "stopping", "stopped", "terminating", "pending", "unknown"], "states")
    a, e = items[0], items[4]
    eq((a.id, a.name, a.region, a.machine_type, a.public_ip, a.private_ip, a.created_at, a.image, a.ssh_user),
       ("1", "a", "fsn1", "cx22", "203.0.113.50", "10.0.0.2", "2025-03-01T10:00:00+00:00", "ubuntu-24.04", "root"), "instance fields")
    eq((a.disk_gb, a.vcpus, a.memory_gb, a.price_hourly), (40, 2, 4.0, 0.0052), "sizing and net price at the server's location")
    eq(a.tags, {"owner": "lakehouse", "team": "data", "lh-instance": "lh-box-ab12cd"}, "labels")
    assert a.managed and not e.managed
    eq((e.public_ip, e.private_ip, e.region, e.price_hourly), (None, None, "nbg1", 0.0054), "server without addresses")
    with transport([Step("GET", "/v1/servers", HZ_PAGE, body=hz_page("servers", s1[:2] + s1[4:]))]) as rec:
        eq([i.name for i in hz().list_instances("nbg1")], ["e"], "location filter")
    rec.finish()
    with transport([Step("GET", "/v1/servers", {"label_selector": "owner=lakehouse", **HZ_PAGE}, body=hz_page("servers", s1[:1]))]) as rec:
        eq([i.name for i in hz().list_instances(None, managed_only=True)], ["a"], "managed selector")
    rec.finish()


@test("hetzner: get_instance request, location mismatch, bad id")
def _() -> None:
    with transport([Step("GET", "/v1/servers/42", body={"server": hz_server()})]) as rec:
        eq(hz().get_instance("fsn1", "42").id, "42", "id")
    rec.finish()
    with transport([Step("GET", "/v1/servers/42", body={"server": hz_server()})]) as rec:
        raises("not_found", lambda: hz().get_instance("nbg1", "42"))
    rec.finish()
    with transport([]) as rec:
        raises("invalid", lambda: hz().get_instance("fsn1", "42/actions"))
    rec.finish()
    with transport([Step("GET", "/v1/servers/9", status=404, body=HZ_ERR[404])]) as rec:
        e = raises("not_found", lambda: hz().get_instance("fsn1", "9"))
    rec.finish()
    assert "server not found" in str(e) and "not_found" in str(e)


def hz_launch_steps(ids: dict[str, Any], key_steps: list[Step], tail: list[Step], key_name: str | None = None) -> list[Step]:
    def fw_check(c: Call) -> None:
        uid = c.json["labels"]["lh-instance"]
        assert re.fullmatch(r"lh-box-[0-9a-f]{6}", uid), uid
        ids["uid"] = uid
        eq(c.json, {"name": f"lh-fw-{uid}", "labels": {"owner": "lakehouse", "lh-instance": uid},
                    "rules": [{"direction": "in", "protocol": "tcp", "port": p, "source_ips": [CIDR]} for p in ("22", "8080", "5432")]}, "firewall body")
    fw = {"firewall": {"id": 38, "name": "x", "labels": {}, "created": "2025-03-01T10:00:00+00:00", "rules": [], "applied_to": []}, "actions": []}
    return [*key_steps, Step("POST", "/v1/firewalls", status=201, body=fw, check=fw_check), *tail]


def hz_key_ok(ids: dict[str, Any]) -> Step:
    def check(c: Call) -> None:
        eq(set(c.json), {"name", "public_key", "labels"}, "key body keys")
        assert re.fullmatch(r"lh-key-lh-box-[0-9a-f]{6}", c.json["name"]), c.json["name"]
        eq(c.json["public_key"], PUBLIC, "public key sent verbatim")
        eq((c.json["labels"]["owner"], c.json["labels"]["lh-instance"]), ("lakehouse", c.json["name"].removeprefix("lh-key-")), "key labels")
        ids["key"] = c.json["name"]
    return Step("POST", "/v1/ssh_keys", status=201, check=check, body=lambda c: {"ssh_key": {
        "id": 2323, "name": c.json["name"], "fingerprint": ssh_md5(PUBLIC), "public_key": PUBLIC, "labels": c.json["labels"], "created": "2025-03-01T10:00:00+00:00"}})


def hz_server_check(ids: dict[str, Any], key_name: str | None = None) -> Callable[[Call], None]:
    def check(c: Call) -> None:
        uid = ids["uid"]
        eq(c.json, {"name": "lh-box", "server_type": "cx22", "image": "ubuntu-24.04", "location": "fsn1",
                    "ssh_keys": [key_name or f"lh-key-{uid}"], "firewalls": [{"firewall": 38}],
                    "labels": {"owner": "lakehouse", "team": "data", "lh-instance": uid},
                    "start_after_create": True, "public_net": {"enable_ipv4": True, "enable_ipv6": True}}, "server create body")
    return check


@test("hetzner: launch -> ssh key, firewall, server (exact bodies), returns pending Instance with labels")
def _() -> None:
    ids: dict[str, Any] = {}
    created = hz_server(42, "lh-box", "initializing", public="203.0.113.50")
    body = {"server": created, "action": {"id": 13, "command": "create_server", "status": "running", "progress": 0}, "next_actions": [], "root_password": None}
    steps = hz_launch_steps(ids, [hz_key_ok(ids)], [Step("POST", "/v1/servers", status=201, body=body, check=hz_server_check(ids))])
    with transport(steps) as rec:
        inst = hz().launch(spec(machine_type="cx22", region="fsn1"))
    rec.finish()
    eq((inst.id, inst.name, inst.state, inst.region, inst.machine_type, inst.ssh_user), ("42", "lh-box", "pending", "fsn1", "cx22", "root"), "instance")
    assert inst.managed and inst.tags["team"] == "data"
    eq((inst.disk_gb, inst.vcpus, inst.memory_gb), (40, 2, 4.0), "plan disk")


@test("hetzner: launch ignores disk_gb, honours explicit image, owner label forced")
def _() -> None:
    ids: dict[str, Any] = {}

    def check(c: Call) -> None:
        eq(c.json["image"], "ubuntu-22.04", "image")
        eq(c.json["labels"]["owner"], "lakehouse", "owner")
        assert "disk" not in c.json and "disk_gb" not in c.json
    steps = hz_launch_steps(ids, [hz_key_ok(ids)], [Step("POST", "/v1/servers", status=201, body={"server": hz_server(43, status="initializing")}, check=check)])
    with transport(steps) as rec:
        hz().launch(spec(machine_type="cx22", region="fsn1", image="ubuntu-22.04", disk_gb=500, tags={"team": "data"}))
    rec.finish()


@test("hetzner: launch reuses the project key on uniqueness_error (lookup by md5 fingerprint)")
def _() -> None:
    ids: dict[str, Any] = {}
    fp = ssh_md5(PUBLIC)
    dup = {"error": {"code": "uniqueness_error", "message": "SSH key with the same fingerprint already exists", "details": {"fields": [{"name": "public_key"}]}}}
    key_steps = [Step("POST", "/v1/ssh_keys", status=409, body=dup),
                 Step("GET", "/v1/ssh_keys", {"fingerprint": fp}, body={"ssh_keys": [{"id": 5, "name": "laptop", "fingerprint": fp, "public_key": PUBLIC, "labels": {}}]})]
    steps = hz_launch_steps(ids, key_steps, [Step("POST", "/v1/servers", status=201, body={"server": hz_server(44, status="initializing")}, check=hz_server_check(ids, "laptop"))])
    with transport(steps) as rec:
        hz().launch(spec(machine_type="cx22", region="fsn1"))
    rec.finish()


@test("hetzner: non-duplicate key failure surfaced; duplicate with empty lookup -> original error")
def _() -> None:
    with transport([Step("POST", "/v1/ssh_keys", status=403, body=HZ_ERR[403])]) as rec:
        e = raises("permission", lambda: hz().launch(spec()))
    rec.finish()
    assert "insufficient permissions" in str(e)
    dup = {"error": {"code": "uniqueness_error", "message": "SSH key with the same fingerprint already exists"}}
    with transport([Step("POST", "/v1/ssh_keys", status=409, body=dup), Step("GET", "/v1/ssh_keys", {"fingerprint": ssh_md5(PUBLIC)}, body={"ssh_keys": []})]) as rec:
        e = raises("invalid", lambda: hz().launch(spec()))
    rec.finish()
    assert "same fingerprint" in str(e)


@test("hetzner: server create failure deletes firewall then key and keeps the vendor message")
def _() -> None:
    ids: dict[str, Any] = {}
    bad = {"error": {"code": "invalid_input", "message": "invalid input in field 'server_type': unknown server type"}}
    steps = hz_launch_steps(ids, [hz_key_ok(ids)], [Step("POST", "/v1/servers", status=422, body=bad, check=hz_server_check(ids)),
                                                    Step("DELETE", "/v1/firewalls/38", status=204), Step("DELETE", "/v1/ssh_keys/2323", status=204)])
    with transport(steps) as rec:
        e = raises("invalid", lambda: hz().launch(spec(machine_type="cx22", region="fsn1")))
    rec.finish()
    assert "unknown server type" in str(e) and "rolled back" in str(e), str(e)


@test("hetzner: rollback failures are named; 404 on cleanup is not a leftover")
def _() -> None:
    ids: dict[str, Any] = {}
    bad = {"error": {"code": "resource_limit_exceeded", "message": "server limit exceeded"}}
    locked = {"error": {"code": "locked", "message": "The item you are trying to access is locked (there is already an Action running)."}}
    steps = hz_launch_steps(ids, [hz_key_ok(ids)], [Step("POST", "/v1/servers", status=403, body=bad),
                                                    Step("DELETE", "/v1/firewalls/38", status=423, body=locked), Step("DELETE", "/v1/ssh_keys/2323", status=404, body=HZ_ERR[404])])
    with transport(steps) as rec:
        e = raises("permission", lambda: hz().launch(spec(machine_type="cx22", region="fsn1")))
    rec.finish()
    msg = str(e)
    assert "server limit exceeded" in msg and "could not remove" in msg and "firewall 38" in msg and "is locked" in msg and "ssh key" not in msg, msg


@test("hetzner: power actions")
def _() -> None:
    action = {"action": {"id": 13, "command": "x", "status": "running", "progress": 0, "started": "2025-03-01T10:00:00+00:00", "finished": None, "resources": [{"id": 42, "type": "server"}], "error": None}}
    for fn, path in (("start", "poweron"), ("stop", "poweroff"), ("reboot", "reboot")):
        with transport([Step("POST", f"/v1/servers/42/actions/{path}", status=201, body=action, check=lambda c: eq(c.json, None, "no body"))]) as rec:
            eq(getattr(hz(), fn)("fsn1", "42"), None, fn)
        rec.finish()
    locked = {"error": {"code": "locked", "message": "The item you are trying to access is locked (there is already an Action running)."}}
    with transport([Step("POST", "/v1/servers/42/actions/poweroff", status=423, body=locked)]) as rec:
        e = raises("api", lambda: hz().stop("fsn1", "42"))
    rec.finish()
    assert "is locked" in str(e)


def hz_terminate_steps(action_statuses: list[str], fw_status: int = 204, key_present: bool = True, labelled: bool = True) -> list[Step]:
    labels = {"owner": "lakehouse", "team": "data", "lh-instance": "lh-box-ab12cd"} if labelled else {"owner": "lakehouse"}
    act = lambda st, err=None: {"action": {"id": 77, "command": "delete_server", "status": st, "progress": 100 if st == "success" else 50,  # noqa: E731
                                           "started": "2025-03-01T10:00:00+00:00", "finished": None, "resources": [{"id": 42, "type": "server"}], "error": err}}
    steps = [Step("GET", "/v1/servers/42", body={"server": hz_server(labels=labels)}), Step("DELETE", "/v1/servers/42", body=act("running"))]
    if not labelled:
        return steps
    for st in action_statuses:
        err = {"code": "server_error", "message": "failed to delete the server"} if st == "error" else None
        steps.append(Step("GET", "/v1/actions/77", body=act(st, err)))
    if action_statuses[-1] == "error":
        return steps
    sel = {"label_selector": "lh-instance=lh-box-ab12cd", **HZ_PAGE}
    steps += [Step("GET", "/v1/firewalls", sel, body=hz_page("firewalls", [{"id": 38, "name": "lh-fw-lh-box-ab12cd", "labels": {}}])),
              Step("GET", "/v1/ssh_keys", sel, body=hz_page("ssh_keys", [{"id": 2323, "name": "lh-key-lh-box-ab12cd", "labels": {}}] if key_present else [])),
              Step("DELETE", "/v1/firewalls/38", status=fw_status, body=None if fw_status == 204 else {"error": {"code": "locked", "message": "firewall is locked"}})]
    if key_present:
        steps.append(Step("DELETE", "/v1/ssh_keys/2323", status=204))
    return steps


@contextlib.contextmanager
def fast_actions(timeout: float = 90.0):
    old = (hetzner.ACTION_POLL, hetzner.ACTION_TIMEOUT)
    hetzner.ACTION_POLL, hetzner.ACTION_TIMEOUT = 0.0, timeout
    try:
        yield
    finally:
        hetzner.ACTION_POLL, hetzner.ACTION_TIMEOUT = old


@test("hetzner: terminate -> delete server, wait for the action, then labelled firewall and key")
def _() -> None:
    with fast_actions(), transport(hz_terminate_steps(["running", "running", "success"])) as rec:
        eq(hz().terminate("fsn1", "42"), None, "terminate result")
    rec.finish()


@test("hetzner: terminate without our label deletes the server only; reused keys are never deleted")
def _() -> None:
    with fast_actions(), transport(hz_terminate_steps(["success"], labelled=False)) as rec:
        hz().terminate("fsn1", "42")
    rec.finish()
    with fast_actions(), transport(hz_terminate_steps(["success"], key_present=False)) as rec:
        hz().terminate("fsn1", "42")
    rec.finish()


@test("hetzner: terminate server deletion action error -> raised, firewall/key untouched")
def _() -> None:
    with fast_actions(), transport(hz_terminate_steps(["running", "error"])) as rec:
        e = raises("api", lambda: hz().terminate("fsn1", "42"))
    rec.finish()
    assert "was not deleted" in str(e) and "failed to delete the server" in str(e) and "server_error" in str(e), str(e)


@test("hetzner: terminate leftover firewall (action timeout + 423) named truthfully; key still removed")
def _() -> None:
    with fast_actions(timeout=0.0), transport(hz_terminate_steps(["running"], fw_status=423)) as rec:
        e = raises("api", lambda: hz().terminate("fsn1", "42"))
    rec.finish()
    msg = str(e)
    assert "42 was deleted" in msg and "firewall 38" in msg and "firewall is locked" in msg and "still running after" in msg and "manual cleanup" in msg, msg


@test("hetzner: terminate unknown server -> 404 and nothing deleted")
def _() -> None:
    with transport([Step("GET", "/v1/servers/5", status=404, body=HZ_ERR[404])]) as rec:
        raises("not_found", lambda: hz().terminate("fsn1", "5"))
    rec.finish()


@test("hetzner: error mapping 401/403/404/422/429, 5xx html, transport error")
def _() -> None:
    codes = {401: "auth", 403: "permission", 404: "not_found", 422: "invalid", 429: "quota"}
    for status, code in codes.items():
        with transport([Step("GET", "/v1/locations", HZ_PAGE, status=status, body=HZ_ERR[status])]) as rec:
            e = raises(code, lambda: hz().regions())
        rec.finish()
        err = HZ_ERR[status]["error"]
        assert f"answered {status}" in str(e) and err["message"] in str(e) and err["code"] in str(e), str(e)
    with transport([Step("GET", "/v1/locations", HZ_PAGE, status=502, text="<html>Bad Gateway</html>")]) as rec:
        e = raises("api", lambda: hz().regions())
    rec.finish()
    assert "502" in str(e) and "Bad Gateway" in str(e)
    with transport([Step("GET", "/v1/locations", HZ_PAGE, raises=httpx.ReadTimeout("read timed out"))]) as rec:
        e = raises("network", lambda: hz().regions())
    rec.finish()
    assert "api.hetzner.cloud" in str(e) and "read timed out" in str(e)


@test("hetzner: token never appears in an error message")
def _() -> None:
    with transport([Step("GET", "/v1/locations", HZ_PAGE, status=401, body=HZ_ERR[401])]) as rec:
        e = raises("auth", lambda: hz().regions())
    rec.finish()
    assert TOKEN not in str(e)


@test("providers: registry resolves both modules")
def _() -> None:
    from app.cloud import providers
    assert providers.provider_class("digitalocean") is digitalocean.DigitalOceanProvider
    assert providers.provider_class("hetzner") is hetzner.HetznerProvider
    assert isinstance(providers.build_from_values("hetzner", {"token": TOKEN}), hetzner.HetznerProvider)


def main() -> int:
    failed = 0
    for name, fn in TESTS:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - report every failure and keep going
            failed += 1
            print(f"FAIL {name}\n     {type(e).__name__}: {e}")
            if not isinstance(e, AssertionError):
                traceback.print_exc()
        else:
            print(f"PASS {name}")
    print(f"\n{len(TESTS) - failed} passed, {failed} failed, {len(TESTS)} checks (mock transport only, no vendor calls)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
