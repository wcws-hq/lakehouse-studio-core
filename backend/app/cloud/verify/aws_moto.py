# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Live verification of the AWS provider against a local moto server, then through the running API.

Run: .venv/bin/python -m app.cloud.verify.aws_moto

Spawns `moto_server` on 127.0.0.1:5301 (with Canonical Ubuntu 24.04/22.04 AMIs added to moto's catalogue, because
moto ships none), drives AwsProvider directly, then drives the running API on :8000 end to end. Prints PASS/FAIL
lines, always tears moto down, always removes the connections and hosts it created in the real store, and exits
non-zero when any check failed. Checks marked [shape] only verify the request/response handling with botocore's
Stubber; they do not prove behaviour against real AWS.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import boto3
import httpx
from botocore.exceptions import ClientError
from botocore.stub import Stubber

os.environ.setdefault("LAKEHOUSE_FETCH_ALLOW_HOSTS", "127.0.0.1,localhost")  # moto is on loopback; netsafe refuses a connection's loopback endpoint_url otherwise (the API server needs the same variable)

BASE = "http://localhost:8000"
MOTO_HOST, MOTO_PORT = "127.0.0.1", 5301
CLOSED_PORT = 5399
ENDPOINT = f"http://{MOTO_HOST}:{MOTO_PORT}"
CIDR = "203.0.113.7/32"
REGION = "us-east-1"
VALUES = {"auth_method": "keys", "access_key_id": "AKIAMOTOTEST0000000", "secret_access_key": "moto-secret-key-not-real-0000",
          "region": REGION, "endpoint_url": ENDPOINT}

results: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((bool(ok), name))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  -- {detail}" if detail and not ok else ""), flush=True)
    return bool(ok)


def attempt(name: str, fn: Callable[[], Any]) -> Any:
    """Run fn; an exception is a FAIL line carrying its real message, not a crash."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        check(name, False, f"{type(e).__name__}: {e}")
        return None


def wait_for(fn: Callable[[], bool], timeout: float = 30, interval: float = 0.5) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(interval)
    return fn()


def port_open(host: str, port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


# ---------------------------------------------------------------- moto lifecycle

def ubuntu_fixture(path: Path) -> list[dict[str, Any]]:
    """moto's default AMIs plus Canonical Ubuntu 24.04/22.04 (amd64, arm64), two builds of 24.04 amd64 to prove newest-first."""
    from moto.ec2.models.amis import AMIS  # noqa: PLC0415 - imported late: MOTO_AMIS_PATH must not be set here

    template = next(a for a in AMIS if a["owner_id"] == "099720109477")
    out = [dict(a) for a in AMIS]
    spec = [("ami-0a0a0a0a0a0a0a001", "gp3/ubuntu-noble-24.04-amd64-server-20250101", "x86_64", "2025-01-01T00:00:00.000Z"),
            ("ami-0a0a0a0a0a0a0a002", "gp3/ubuntu-noble-24.04-amd64-server-20250601", "x86_64", "2025-06-01T00:00:00.000Z"),
            ("ami-0a0a0a0a0a0a0a003", "gp3/ubuntu-noble-24.04-arm64-server-20250601", "arm64", "2025-06-01T00:00:00.000Z"),
            ("ami-0a0a0a0a0a0a0a004", "ubuntu-jammy-22.04-amd64-server-20250501", "x86_64", "2025-05-01T00:00:00.000Z"),
            ("ami-0a0a0a0a0a0a0a005", "ubuntu-jammy-22.04-arm64-server-20250501", "arm64", "2025-05-01T00:00:00.000Z")]
    for ami_id, tail, arch, created in spec:
        folder = "hvm-ssd-gp3" if tail.startswith("gp3/") else "hvm-ssd"
        name = tail.removeprefix("gp3/")
        out.append({**template, "ami_id": ami_id, "name": f"ubuntu/images/{folder}/{name}", "architecture": arch,
                    "creation_date": created, "description": f"Canonical, Ubuntu, {name}", "owner_id": "099720109477",
                    "root_device_type": "ebs", "root_device_name": "/dev/sda1", "virtualization_type": "hvm", "state": "available"})
    path.write_text(json.dumps(out))
    return out


def start_moto(tmp: Path) -> subprocess.Popen:
    if port_open(MOTO_HOST, MOTO_PORT):
        raise SystemExit(f"port {MOTO_PORT} is already in use; refusing to reuse another process's server")
    ubuntu_fixture(tmp / "amis.json")
    exe = Path(sys.executable).parent / "moto_server"
    log = open(tmp / "moto.log", "wb")  # noqa: SIM115 - lives as long as the process
    proc = subprocess.Popen([str(exe), "-H", MOTO_HOST, "-p", str(MOTO_PORT)], stdout=log, stderr=subprocess.STDOUT,
                            env={**os.environ, "MOTO_AMIS_PATH": str(tmp / "amis.json")})
    ready = wait_for(lambda: proc.poll() is None and port_open(MOTO_HOST, MOTO_PORT), timeout=40, interval=0.3)
    if proc.poll() is not None:
        raise SystemExit(f"moto_server exited with {proc.returncode}: {(tmp / 'moto.log').read_text()[-500:]}")
    if not ready:
        raise SystemExit("moto_server did not open its port within 40s")
    return proc


def raw_ec2() -> Any:
    return boto3.client("ec2", region_name=REGION, endpoint_url=ENDPOINT, aws_access_key_id="x", aws_secret_access_key="x")


# ---------------------------------------------------------------- provider level

def run_provider() -> None:
    from app.cloud import keys
    from app.cloud.providers import aws
    from app.cloud.providers.base import LaunchSpec, ProviderError

    print("\n# provider, direct against moto", flush=True)
    p = aws.AwsProvider(VALUES)
    ec2 = raw_ec2()

    v = attempt("validate", p.validate)
    if v:
        check("validate ok with identity ARN", v.ok and (v.identity or "").startswith("arn:aws:"), f"{v}")
    closed = aws.AwsProvider({**VALUES, "endpoint_url": f"http://{MOTO_HOST}:{CLOSED_PORT}"})
    t0 = time.monotonic()
    try:
        closed.validate()
        check(f"validate against closed port {CLOSED_PORT} raises a network ProviderError", False, "no error raised")
    except ProviderError as e:
        check(f"validate against closed port {CLOSED_PORT} raises a network ProviderError",
              e.code == "network" and str(CLOSED_PORT) in str(e), f"{e.code}: {e}")
        print(f"      closed-port message: {e}  ({time.monotonic() - t0:.1f}s)")
    missing = aws.AwsProvider({"auth_method": "keys", "region": REGION, "endpoint_url": ENDPOINT}).validate()
    check("validate without keys is ok=False and never falls back to environment credentials", not missing.ok, str(missing))
    bad_profile = aws.AwsProvider({"auth_method": "profile", "profile": "no-such-profile-lakehouse", "region": REGION}).validate()
    check("validate with unknown profile is ok=False naming the profile", not bad_profile.ok and "no-such-profile-lakehouse" in bad_profile.detail, str(bad_profile))
    bad_url = aws.AwsProvider({**VALUES, "endpoint_url": "ftp://x"}).validate()
    check("validate rejects a non-http endpoint URL", not bad_url.ok and "http" in bad_url.detail, str(bad_url))

    regions = attempt("regions", p.regions)
    if regions is not None:
        check("regions lists us-east-1 with a display name", any(r.id == REGION and "Virginia" in r.name for r in regions) and len(regions) > 5, f"{len(regions)} regions")
    types = attempt("machine_types", lambda: p.machine_types(REGION))
    if types is not None:
        t3 = next((t for t in types if t.id == "t3.micro"), None)
        check("machine_types has t3.micro with 2 vCPU and 1 GB", bool(t3) and t3.vcpus == 2 and t3.memory_gb == 1.0 and t3.price_hourly is None,
              f"{len(types)} types; {t3}")
        check("machine_types sorted by size", [(t.vcpus, t.memory_gb) for t in types] == sorted((t.vcpus, t.memory_gb) for t in types))
    images = attempt("images", lambda: p.images(REGION))
    default_ami = None
    if images is not None:
        defaults = [i for i in images if i.default]
        default_ami = defaults[0].id if defaults else None
        check("images: exactly one default and it is Ubuntu 24.04 amd64, newest build",
              len(defaults) == 1 and defaults[0].version == "24.04" and defaults[0].id == "ami-0a0a0a0a0a0a0a002", str(images))
        check("images: 22.04 and arm64 variants present, 24.04 first",
              {(i.version, "arm64" in i.name) for i in images} >= {("24.04", True), ("22.04", False), ("22.04", True)} and images[0].version == "24.04", str([i.name for i in images]))

    price = p.price_hourly(REGION, "t3.micro")
    check("price_hourly returns None, not an exception, when the endpoint has no Pricing API", price is None or isinstance(price, float), str(price))

    # --- launch, with a unique name so repeated runs cannot collide
    private, public = keys.generate_keypair()
    name = f"moto-verify-{int(time.time()) % 100000}"
    spec = LaunchSpec(name=name, region=REGION, machine_type="t3.micro", image=None, disk_gb=30, ssh_public_key=public,
                      allowed_cidr=CIDR, extra_ports=[8080])
    inst = attempt("launch", lambda: p.launch(spec))
    if inst is None:
        return
    check("launch returns a pending/running Instance tagged owner=lakehouse with ssh_user ubuntu",
          inst.state in ("pending", "running") and inst.managed and inst.ssh_user == "ubuntu" and inst.name == name and inst.disk_gb == 30, str(inst))
    raw = ec2.describe_instances(InstanceIds=[inst.id])["Reservations"][0]["Instances"][0]
    check("launched with the default Ubuntu 24.04 AMI", raw["ImageId"] == default_ami, f"{raw['ImageId']} vs {default_ami}")
    check("instance requires IMDSv2", raw.get("MetadataOptions", {}).get("HttpTokens") == "required", str(raw.get("MetadataOptions")))
    tags = {t["Key"]: t["Value"] for t in raw.get("Tags", [])}
    check("instance tags owner=lakehouse and Name", tags.get("owner") == "lakehouse" and tags.get("Name") == name, str(tags))
    sg_ids = aws._group_ids(raw)
    sgs = ec2.describe_security_groups(GroupIds=sg_ids)["SecurityGroups"] if sg_ids else []
    check("instance has exactly one security group named lakehouse-<name>-<5 random>",
          len(sgs) == 1 and sgs[0]["GroupName"].startswith(f"lakehouse-{name}-") and len(sgs[0]["GroupName"]) == len(f"lakehouse-{name}-") + 5,
          f"{raw.get('SecurityGroups')} {raw.get('NetworkInterfaces')}")
    sg = sgs[0]
    ingress = sorted((r.get("IpProtocol"), r.get("FromPort"), r.get("ToPort"), tuple(x["CidrIp"] for x in r.get("IpRanges", [])), len(r.get("Ipv6Ranges", [])), len(r.get("UserIdGroupPairs", [])))
                     for r in sg["IpPermissions"])
    check("security group ingress is exactly tcp 22 and 8080 from 203.0.113.7/32",
          ingress == [("tcp", 22, 22, (CIDR,), 0, 0), ("tcp", 8080, 8080, (CIDR,), 0, 0)], str(ingress))
    sg_tags = {t["Key"]: t["Value"] for t in sg.get("Tags", [])}
    check("security group tagged owner=lakehouse and lakehouse:instance-name", sg_tags.get("owner") == "lakehouse" and sg_tags.get("lakehouse:instance-name") == name, str(sg_tags))
    key_name = raw.get("KeyName", "")
    pairs = ec2.describe_key_pairs()["KeyPairs"]
    pair = next((k for k in pairs if k["KeyName"] == key_name), None)
    check("key pair lakehouse-<name>-<random> exists, tagged owner=lakehouse",
          bool(pair) and key_name.startswith(f"lakehouse-{name}-") and {t["Key"]: t["Value"] for t in (pair or {}).get("Tags", [])}.get("owner") == "lakehouse", f"{key_name} {pair}")
    vol_ids = [b["Ebs"]["VolumeId"] for b in raw.get("BlockDeviceMappings", []) if "Ebs" in b]
    vols = ec2.describe_volumes(VolumeIds=vol_ids)["Volumes"] if vol_ids else []
    check("root volume is 30 GB gp3 and deleted on termination",
          len(vols) == 1 and vols[0]["Size"] == 30 and vols[0].get("VolumeType") == "gp3"
          and raw["BlockDeviceMappings"][0]["Ebs"].get("DeleteOnTermination") is True, str(vols) + str(raw["BlockDeviceMappings"]))

    managed = attempt("list_instances managed_only", lambda: p.list_instances(REGION, managed_only=True))
    if managed is not None:
        mine = next((i for i in managed if i.id == inst.id), None)
        check("list_instances(managed_only) contains it with name, tags, vcpus, memory", bool(mine) and mine.name == name and mine.managed and mine.vcpus == 2 and mine.memory_gb == 1.0
              and all(i.managed for i in managed), str(mine))
    everywhere = attempt("list_instances '*'", lambda: p.list_instances("*"))
    if everywhere is not None:
        check("list_instances('*') searches every region and includes it", any(i.id == inst.id and i.region == REGION for i in everywhere), f"{len(everywhere)} instances")
    default_region = attempt("list_instances None", lambda: p.list_instances(None))
    if default_region is not None:
        check("list_instances(None) uses the default region", any(i.id == inst.id for i in default_region))
    got = attempt("get_instance", lambda: p.get_instance(REGION, inst.id))
    check("get_instance returns the instance", bool(got) and got.id == inst.id)
    try:
        p.get_instance(REGION, "i-00000000000000000")
        check("get_instance on an unknown id raises not_found", False, "no error")
    except ProviderError as e:
        check("get_instance on an unknown id raises not_found with the AWS code", e.code == "not_found" and "InvalidInstanceID" in str(e), f"{e.code}: {e}")

    def state() -> str:
        return p.get_instance(REGION, inst.id).state

    attempt("stop", lambda: p.stop(REGION, inst.id))
    check("stop -> stopped", wait_for(lambda: state() == "stopped"), state())
    attempt("start", lambda: p.start(REGION, inst.id))
    check("start -> running", wait_for(lambda: state() == "running"), state())
    attempt("reboot", lambda: p.reboot(REGION, inst.id))
    check("reboot keeps it running", state() == "running", state())

    attempt("terminate", lambda: p.terminate(REGION, inst.id))
    check("terminate -> terminated", wait_for(lambda: state() == "terminated"), state())
    check("security group deleted after terminate", wait_for(lambda: not exists_sg(ec2, sg_ids[0])), f"still present: {sg_ids[0]}")
    check("key pair deleted after terminate", wait_for(lambda: not exists_key(ec2, key_name)), f"still present: {key_name}")

    # --- orphan sweep: an old tagged group + key pair (as left by a crashed process) are removed, a fresh one is kept
    old = str(int(time.time()) - 3600)
    fresh = str(int(time.time()))
    vpc = ec2.describe_vpcs(Filters=[{"Name": "is-default", "Values": ["true"]}])["Vpcs"][0]["VpcId"]
    made: dict[str, str] = {}
    for label, created in (("old", old), ("young", fresh)):
        tag_spec = [{"Key": "owner", "Value": "lakehouse"}, {"Key": "lakehouse:created", "Value": created}]
        made[f"sg-{label}"] = ec2.create_security_group(GroupName=f"lakehouse-orphan-{label}", Description="orphan", VpcId=vpc,
                                                        TagSpecifications=[{"ResourceType": "security-group", "Tags": tag_spec}])["GroupId"]
        ec2.import_key_pair(KeyName=f"lakehouse-orphan-{label}", PublicKeyMaterial=public.encode(),
                            TagSpecifications=[{"ResourceType": "key-pair", "Tags": tag_spec}])
    foreign = ec2.create_security_group(GroupName="lakehouse-not-ours", Description="no owner tag", VpcId=vpc)["GroupId"]
    aws._sweep_at.clear()
    attempt("sweep trigger", lambda: p.list_instances(REGION))
    check("sweep removes the old orphaned security group", wait_for(lambda: not exists_sg(ec2, made["sg-old"])), "still present")
    check("sweep removes the old orphaned key pair", wait_for(lambda: not exists_key(ec2, "lakehouse-orphan-old")), "still present")
    check("sweep keeps young resources (launch may be in flight) and untagged groups", exists_sg(ec2, made["sg-young"]) and exists_key(ec2, "lakehouse-orphan-young") and exists_sg(ec2, foreign))
    ec2.delete_security_group(GroupId=made["sg-young"])
    ec2.delete_key_pair(KeyName="lakehouse-orphan-young")
    ec2.delete_security_group(GroupId=foreign)

    # --- launch failure rolls back what it created
    before_groups = {g["GroupId"] for g in ec2.describe_security_groups()["SecurityGroups"]}
    before_keys = {k["KeyName"] for k in ec2.describe_key_pairs()["KeyPairs"]}
    # RunInstances answers InsufficientInstanceCapacity in every zone (injected at the HTTP layer; moto has no capacity model)
    from botocore.awsrequest import AWSResponse  # noqa: PLC0415

    class _Raw:
        content = b""

    def refuse(**_: Any) -> tuple[Any, dict[str, Any]]:
        resp = AWSResponse(ENDPOINT, 500, {}, _Raw())
        return resp, {"Error": {"Code": "InsufficientInstanceCapacity", "Message": "We currently do not have sufficient capacity in the zone"},
                      "ResponseMetadata": {"HTTPStatusCode": 500}}

    p._client("ec2", REGION).meta.events.register("before-call.ec2.RunInstances", refuse)
    try:
        p.launch(LaunchSpec(name="moto-no-capacity", region=REGION, machine_type="t3.micro", image=None, disk_gb=30,
                            ssh_public_key=public, allowed_cidr=CIDR))
        check("launch without capacity raises", False, "no error")
    except ProviderError as e:
        print(f"      capacity error: {e.code}: {e}")
        check("launch without capacity raises quota ProviderError with AWS code and the zones tried",
              e.code == "quota" and "InsufficientInstanceCapacity" in str(e) and "tried zones" in str(e), f"{e.code}: {e}")
    p._client("ec2", REGION).meta.events.unregister("before-call.ec2.RunInstances", refuse)
    check("failed launch left no security group or key pair behind",
          {g["GroupId"] for g in ec2.describe_security_groups()["SecurityGroups"]} == before_groups
          and {k["KeyName"] for k in ec2.describe_key_pairs()["KeyPairs"]} == before_keys)

    # --- request shape only (Stubber): credential/permission mapping and Pricing API parsing
    stub_provider()


def exists_sg(ec2: Any, gid: str) -> bool:
    try:
        return bool(ec2.describe_security_groups(GroupIds=[gid])["SecurityGroups"])
    except ClientError:
        return False


def exists_key(ec2: Any, name: str) -> bool:
    try:
        return bool(ec2.describe_key_pairs(KeyNames=[name])["KeyPairs"])
    except ClientError:
        return False


def stub_provider() -> None:
    from app.cloud.providers import aws
    from app.cloud.providers.base import ProviderError

    print("\n# [shape] error mapping and Pricing API handling (botocore Stubber, no network)", flush=True)

    def err(code: str, msg: str, status: int = 400) -> dict[str, Any]:
        return {"code": code, "message": msg, "status": status}

    p = aws.AwsProvider(VALUES)
    sts = p._client("sts")
    with Stubber(sts) as s:
        s.add_client_error("get_caller_identity", "InvalidClientTokenId", "The security token included in the request is invalid.", 403)
        v = p.validate()
    check("[shape] invalid token -> ok=False with the AWS code and message", (not v.ok) and "InvalidClientTokenId" in v.detail and "security token" in v.detail, str(v))
    p = aws.AwsProvider(VALUES)
    sts, ec2 = p._client("sts"), p._client("ec2")
    with Stubber(sts) as s1, Stubber(ec2) as s2:
        s1.add_response("get_caller_identity", {"UserId": "U", "Account": "111122223333", "Arn": "arn:aws:iam::111122223333:user/ci"})
        s2.add_client_error("describe_regions", "UnauthorizedOperation", "You are not authorized to perform this operation.", 403)
        v = p.validate()
    check("[shape] DescribeRegions denial is a warning, validation still ok",
          v.ok and v.identity == "arn:aws:iam::111122223333:user/ci" and len(v.warnings) == 1 and "UnauthorizedOperation" in v.warnings[0], str(v))
    p = aws.AwsProvider(VALUES)
    ec2 = p._client("ec2")
    with Stubber(ec2) as s:
        s.add_client_error("describe_regions", "UnauthorizedOperation", "denied", 403)
        try:
            p.regions()
            check("[shape] UnauthorizedOperation maps to code permission", False, "no error")
        except ProviderError as e:
            check("[shape] UnauthorizedOperation maps to code permission", e.code == "permission" and "UnauthorizedOperation" in str(e), f"{e.code}: {e}")
    with Stubber(ec2) as s:
        s.add_client_error("describe_regions", "InstanceLimitExceeded", "limit", 400)
        try:
            p.regions()
        except ProviderError as e:
            check("[shape] InstanceLimitExceeded maps to code quota", e.code == "quota", e.code)

    price_doc = json.dumps({"product": {"attributes": {"instanceType": "t3.micro"}},
                            "terms": {"OnDemand": {"SKU.OFFER": {"priceDimensions": {"SKU.OFFER.RATE": {
                                "unit": "Hrs", "pricePerUnit": {"USD": "0.0104000000"}}}}}}})
    p = aws.AwsProvider({**VALUES, "access_key_id": "AKIASTUBPRICE000000"})
    pricing = p._client("pricing", "us-east-1", attempts=2)
    expected = {"ServiceCode": "AmazonEC2", "MaxResults": 20, "Filters": [
        {"Type": "TERM_MATCH", "Field": f, "Value": v} for f, v in (
            ("instanceType", "t3.micro"), ("regionCode", "eu-west-1"), ("operatingSystem", "Linux"), ("tenancy", "Shared"),
            ("preInstalledSw", "NA"), ("capacityStatus", "Used"), ("licenseModel", "No License required"))]}
    with Stubber(pricing) as s:
        s.add_response("get_products", {"PriceList": [price_doc]}, expected)
        got = p.price_hourly("eu-west-1", "t3.micro")
    check("[shape] Pricing request filters and OnDemand hourly parse -> 0.0104", got == 0.0104, str(got))
    with Stubber(pricing) as s:  # served from cache: the stubber would fail the test on any second call
        again = p.price_hourly("eu-west-1", "t3.micro")
    check("[shape] price cached in process", again == 0.0104 and not s._queue, str(again))
    with Stubber(pricing) as s:
        s.add_client_error("get_products", "AccessDeniedException", "not authorized to perform pricing:GetProducts", 403)
        denied = p.price_hourly("eu-west-1", "m5.large")
    check("[shape] Pricing denial returns None instead of raising", denied is None, str(denied))


# ---------------------------------------------------------------- API level

class Api:
    def __init__(self) -> None:
        self.c = httpx.Client(base_url=BASE, timeout=60)
        self.created: list[str] = []

    def call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        return self.c.request(method, path, **kw)

    def ok(self, name: str, method: str, path: str, expect: int = 200, **kw: Any) -> Any:
        try:
            r = self.call(method, path, **kw)
        except httpx.HTTPError as e:
            check(name, False, f"{type(e).__name__}: {e}")
            return None
        try:
            body = r.json()
        except ValueError:
            body = r.text
        check(name, r.status_code == expect, f"HTTP {r.status_code}: {str(body)[:400]}")
        return body if r.status_code == expect else None


def run_api(api: Api) -> None:
    print("\n# running API on :8000, end to end against moto", flush=True)
    try:
        api.call("GET", "/api/clouds")
    except httpx.HTTPError as e:
        check("API reachable on :8000", False, f"{type(e).__name__}: {e}")
        return
    conn_name = f"moto-aws-verify-{int(time.time()) % 100000}"
    conn = api.ok("POST /api/clouds (aws, endpoint_url=moto, dummy keys, verify)", "POST", "/api/clouds",
                  json={"name": conn_name, "provider": "aws", "values": VALUES, "verify": True})
    if not conn:
        return
    api.created.append(conn["id"])
    cid = conn["id"]
    check("connection is valid with an ARN identity and masked secrets",
          conn["status"] == "valid" and str(conn.get("identity", "")).startswith("arn:aws:")
          and VALUES["secret_access_key"] not in json.dumps(conn), json.dumps({k: conn.get(k) for k in ("status", "identity", "detail")}))
    again = api.ok("POST /api/clouds/{id}/validate", "POST", f"/api/clouds/{cid}/validate")
    check("re-validate reports valid", bool(again) and again["status"] == "valid", str(again))
    bad = api.call("POST", "/api/clouds/validate", json={"provider": "aws", "values": {**VALUES, "endpoint_url": f"http://{MOTO_HOST}:{CLOSED_PORT}"}})
    body = bad.json() if bad.status_code == 200 else {}
    check("POST /api/clouds/validate against a closed port is ok=false with a network reason",
          bad.status_code == 200 and body.get("ok") is False and str(CLOSED_PORT) in body.get("detail", ""), f"{bad.status_code} {bad.text[:300]}")

    regs = api.ok("GET /api/instances/regions", "GET", f"/api/instances/regions?connection={cid}")
    check("regions: label Region and us-east-1 present", bool(regs) and regs["label"] == "Region" and any(r["id"] == REGION for r in regs["regions"]), str(regs)[:200])
    types = api.ok("GET /api/instances/types", "GET", f"/api/instances/types?connection={cid}&region={REGION}")
    check("types: t3.micro with vcpus and memory", bool(types) and any(t["id"] == "t3.micro" and t["vcpus"] == 2 and t["memory_gb"] == 1.0 for t in types["types"]))
    imgs = api.ok("GET /api/instances/images", "GET", f"/api/instances/images?connection={cid}&region={REGION}")
    check("images: default is Ubuntu 24.04 and ssh_user is ubuntu", bool(imgs) and imgs["ssh_user"] == "ubuntu"
          and any(i["default"] and i["version"] == "24.04" for i in imgs["images"]), str(imgs)[:300])
    est = api.ok("GET /api/instances/estimate", "GET", f"/api/instances/estimate?connection={cid}&region={REGION}&type=t3.micro")
    check("estimate answers with the documented shape (hourly null on moto)", bool(est) and set(est) >= {"hourly", "daily", "monthly", "currency", "note"}, str(est))

    iname = f"moto-api-{int(time.time()) % 100000}"
    launched = api.ok("POST /api/instances/launch", "POST", "/api/instances/launch", json={
        "connection_id": cid, "name": iname, "region": REGION, "machine_type": "t3.micro", "disk_gb": 30,
        "allowed_cidr": CIDR, "extra_ports": [8080]})
    if not launched:
        return
    inst = launched["instance"]
    iid = inst["id"]
    host_id = launched.get("host_id")
    if host_id:
        api.created.append(host_id)
    check("launch response: instance pending/running, managed, host registered",
          inst["state"] in ("pending", "running") and inst["managed"] and inst["connection_id"] == cid and bool(host_id), json.dumps(launched)[:400])
    ec2 = raw_ec2()
    raw = ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]
    from app.cloud.providers import aws
    sg = ec2.describe_security_groups(GroupIds=aws._group_ids(raw))["SecurityGroups"][0]
    rules = sorted((r["FromPort"], tuple(x["CidrIp"] for x in r["IpRanges"])) for r in sg["IpPermissions"])
    check("API launch created the security group with only 22 and 8080 from the given CIDR", rules == [(22, (CIDR,)), (8080, (CIDR,))], str(rules))
    key_name = raw["KeyName"]
    check("API launch imported a key pair", exists_key(ec2, key_name), key_name)

    listed = api.ok("GET /api/instances?connection=<id>&managed=true", "GET", f"/api/instances?connection={cid}&managed=true")
    mine = next((i for i in (listed or {}).get("instances", []) if i["id"] == iid), None)
    check("instances list includes it with host_id and no errors", bool(mine) and mine.get("host_id") == host_id and not listed["errors"], str(listed)[:400])
    allc = api.ok("GET /api/instances?connection=all&state=running", "GET", "/api/instances?connection=all")
    check("connection=all includes it", any(i["id"] == iid for i in (allc or {}).get("instances", [])))

    def act(action: str, **extra: Any) -> Any:
        return api.ok(f"POST /api/instances/action {action}", "POST", "/api/instances/action",
                      json={"connection_id": cid, "region": REGION, "instance_id": iid, "action": action, **extra})

    def api_state() -> str:
        r = api.call("GET", f"/api/instances?connection={cid}&managed=true").json()
        return next((i["state"] for i in r["instances"] if i["id"] == iid), "gone")

    r = act("stop")
    check("stop -> stopped", wait_for(lambda: api_state() == "stopped"), f"{r and r['state']} / {api_state()}")
    r = act("start")
    check("start -> running", wait_for(lambda: api_state() == "running"), f"{r and r['state']} / {api_state()}")
    act("reboot")
    check("reboot keeps it running", api_state() == "running", api_state())
    unconfirmed = api.call("POST", "/api/instances/action", json={"connection_id": cid, "region": REGION, "instance_id": iid, "action": "terminate"})
    check("terminate without confirm is refused (409) and changes nothing", unconfirmed.status_code == 409 and api_state() == "running", f"{unconfirmed.status_code} {unconfirmed.text[:200]}")
    r = act("terminate", confirm=True)
    check("terminate -> terminated via the API", wait_for(lambda: api_state() in ("terminated", "gone")), api_state())
    check("terminate cleaned the security group", wait_for(lambda: not exists_sg(ec2, sg["GroupId"])), sg["GroupId"])
    check("terminate cleaned the key pair", wait_for(lambda: not exists_key(ec2, key_name)), key_name)
    if host_id:
        gone = api.call("GET", f"/api/clouds/{host_id}")
        if gone.status_code == 404:
            check("terminate removed the auto-registered host connection", True)
            api.created.remove(host_id)
        else:
            check("terminate removed the auto-registered host connection", False, f"GET host -> {gone.status_code}; deleting it explicitly")
            if api.ok("DELETE the auto-registered host connection", "DELETE", f"/api/clouds/{host_id}"):
                api.created.remove(host_id)
    api.ok("DELETE /api/clouds/{id} (aws connection)", "DELETE", f"/api/clouds/{cid}")
    api.created.remove(cid)
    after = api.call("GET", "/api/clouds").json()["connections"]
    check("no verification connections remain in the store", not [c for c in after if c["name"].startswith(("moto-aws-verify", "moto-api"))], str([c["name"] for c in after]))


def purge_store(api: Api) -> None:
    """Remove anything this run created that a failed step left behind (API first, then the store directly)."""
    from app.stores import cloud as store

    for cid in list(api.created):
        try:
            r = api.call("DELETE", f"/api/clouds/{cid}")
            if r.status_code in (200, 404):
                api.created.remove(cid)
        except httpx.HTTPError:
            pass
    for c in store.list_connections():
        src = c.get("source") or {}
        ours = c["id"] in api.created or c["name"].startswith(("moto-aws-verify", "moto-api")) or src.get("connection_id") in api.created
        if ours:
            store.delete_connection(c["id"])
            print(f"cleanup: removed leftover connection {c['name']} directly from the store", flush=True)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="lh-moto-") as d:
        tmp = Path(d)
        proc = start_moto(tmp)
        api = Api()
        try:
            print(f"moto_server up on {ENDPOINT} (pid {proc.pid})", flush=True)
            run_provider()
            run_api(api)
        except Exception as e:  # noqa: BLE001
            check("verification ran to completion", False, f"{type(e).__name__}: {e}")
        finally:
            try:
                purge_store(api)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                print(f"moto_server stopped; port {MOTO_PORT} {'still open' if port_open(MOTO_HOST, MOTO_PORT) else 'closed'}", flush=True)
    failed = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    for n in failed:
        print(f"  FAILED: {n}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
