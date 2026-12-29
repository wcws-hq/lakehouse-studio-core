# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Amazon EC2 provider (boto3).

Credentials come only from the connection `values` (explicit keys or a named profile), never from the process
environment when auth_method is `keys`. The one environment input is LAKEHOUSE_AWS_ENDPOINT_URL, an endpoint
override used when a connection leaves its own endpoint_url blank (for example to point at a moto server).
Constructing the provider never touches the network.

Per-instance resources (security group, key pair) are created at launch and removed after terminate. A security
group cannot be deleted while its instance still holds a network interface, so terminate starts a background
worker that waits for the instance to reach `terminated` and then deletes them. Because that worker dies with the
process, every list/terminate also sweeps orphaned lakehouse-tagged groups and key pairs older than a grace
period. Anything that cannot be removed is logged (no secrets) and tagged `lakehouse:cleanup-error` on the AWS
resource itself, and a later sweep retries it.
"""
import json
import logging
import os
import re
import secrets
import string
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator
from urllib.parse import urlparse

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectionError as BotoConnectionError,
    HTTPClientError,
    InvalidRegionError,
    NoCredentialsError,
    ParamValidationError,
    PartialCredentialsError,
    ProfileNotFound,
    WaiterError,
)

from app import netsafe
from app.cloud.providers.base import (
    MANAGED_TAG,
    FieldSpec,
    Image,
    Instance,
    LaunchSpec,
    MachineType,
    Provider,
    ProviderError,
    ProviderInfo,
    Region,
    Validation,
)
from app.cloud.vault import redact

log = logging.getLogger("lakehouse.cloud.aws")

CANONICAL_OWNER = "099720109477"
PREFIX = "lakehouse-"
TAG_NAME = "lakehouse:instance-name"
TAG_CREATED = "lakehouse:created"
TAG_ERROR = "lakehouse:cleanup-error"
SWEEP_GRACE_SECONDS = 15 * 60  # a resource this young may belong to a launch that is still in flight
SWEEP_INTERVAL_SECONDS = 60
PRICE_TTL_SECONDS = 24 * 3600
PRICE_MISS_TTL_SECONDS = 300
TERMINATE_WAIT = {"Delay": 5, "MaxAttempts": 72}
SG_DELETE_ATTEMPTS = 24
SG_DELETE_DELAY = 5.0

_STATES = {
    "pending": "pending",
    "running": "running",
    "shutting-down": "terminating",
    "terminated": "terminated",
    "stopping": "stopping",
    "stopped": "stopped",
}

# Display names; AWS' DescribeRegions only returns ids. Unknown ids (new regions) are shown by id.
_REGION_NAMES = {
    "us-east-1": "US East (N. Virginia)", "us-east-2": "US East (Ohio)", "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)", "af-south-1": "Africa (Cape Town)", "ap-east-1": "Asia Pacific (Hong Kong)",
    "ap-south-1": "Asia Pacific (Mumbai)", "ap-south-2": "Asia Pacific (Hyderabad)",
    "ap-southeast-1": "Asia Pacific (Singapore)", "ap-southeast-2": "Asia Pacific (Sydney)",
    "ap-southeast-3": "Asia Pacific (Jakarta)", "ap-southeast-4": "Asia Pacific (Melbourne)",
    "ap-southeast-5": "Asia Pacific (Malaysia)", "ap-northeast-1": "Asia Pacific (Tokyo)",
    "ap-northeast-2": "Asia Pacific (Seoul)", "ap-northeast-3": "Asia Pacific (Osaka)",
    "ca-central-1": "Canada (Central)", "ca-west-1": "Canada West (Calgary)", "eu-central-1": "Europe (Frankfurt)",
    "eu-central-2": "Europe (Zurich)", "eu-west-1": "Europe (Ireland)", "eu-west-2": "Europe (London)",
    "eu-west-3": "Europe (Paris)", "eu-north-1": "Europe (Stockholm)", "eu-south-1": "Europe (Milan)",
    "eu-south-2": "Europe (Spain)", "il-central-1": "Israel (Tel Aviv)", "me-south-1": "Middle East (Bahrain)",
    "me-central-1": "Middle East (UAE)", "mx-central-1": "Mexico (Central)", "sa-east-1": "South America (Sao Paulo)",
}

_AUTH_CODES = {
    "AuthFailure", "InvalidClientTokenId", "SignatureDoesNotMatch", "ExpiredToken", "ExpiredTokenException",
    "UnrecognizedClientException", "InvalidAccessKeyId", "MissingAuthenticationToken", "IncompleteSignature",
    "RequestExpired", "InvalidToken",
}
_PERMISSION_CODES = {
    "UnauthorizedOperation", "AccessDenied", "AccessDeniedException", "OperationNotPermitted", "UnauthorizedAccess",
    "OptInRequired", "Blocked", "PendingVerification",
}
_QUOTA_CODES = {
    "InstanceLimitExceeded", "VcpuLimitExceeded", "InsufficientInstanceCapacity", "MaxSpotInstanceCountExceeded",
    "SecurityGroupLimitExceeded", "RequestLimitExceeded", "Throttling", "ThrottlingException", "LimitExceeded",
    "InsufficientAddressCapacity", "InsufficientFreeAddressesInSubnet", "VolumeLimitExceeded",
}
_INVALID_CODES = {
    "InvalidParameterValue", "InvalidParameterCombination", "MissingParameter", "ValidationError", "InvalidParameter",
    "Unsupported", "UnsupportedOperation", "InvalidParameterDependency", "InvalidGroup.Duplicate",
    "InvalidKeyPair.Duplicate", "InvalidPermission.Duplicate", "InvalidPermission.Malformed", "InvalidInstanceType",
    "InvalidBlockDeviceMapping", "IncorrectState", "IncorrectInstanceState", "DependencyViolation",
}

# Process-wide state shared by every provider instance (providers are built per request).
_lock = threading.Lock()
_type_specs: dict[tuple[str, str, str], tuple[float, float]] = {}
_prices: dict[tuple[str, str, str], tuple[float, float | None]] = {}
_sweep_at: dict[tuple[str, str, str], float] = {}


def _client_code(code: str, status: int | None) -> str:
    if code in _AUTH_CODES:
        return "auth"
    if code in _PERMISSION_CODES or code.endswith(".AccessDenied"):
        return "permission"
    if code in _QUOTA_CODES or code.endswith("LimitExceeded"):
        return "quota"
    if code.endswith(".NotFound") or code in {"NoSuchEntity", "ResourceNotFoundException"}:
        return "not_found"
    if code in _INVALID_CODES or code.endswith(".Malformed") or code.endswith(".Duplicate"):
        return "invalid"
    if status == 401:
        return "auth"
    if status == 403:
        return "permission"
    return "api"


def _tags(items: list[dict[str, str]] | None) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in items or [] if "Key" in t}


def _now_tag() -> str:
    return str(int(time.time()))


def _age_seconds(tags: dict[str, str]) -> float:
    raw = tags.get(TAG_CREATED)
    if raw and raw.isdigit():
        return time.time() - int(raw)
    return float("inf")


def _ascii(text: str, limit: int) -> str:
    return re.sub(r"[^A-Za-z0-9 _.:/=+@-]", "-", text)[:limit]


class AwsProvider(Provider):
    info = ProviderInfo(
        id="aws",
        label="Amazon Web Services",
        service="EC2",
        kind="cloud",
        description="Launch and manage EC2 instances and use them as Lakehouse workers over SSH.",
        docs="https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/concepts.html",
        fields=[
            FieldSpec("auth_method", "Authentication", type="select", required=True, default="keys",
                      options=[{"value": "keys", "label": "Access keys"}, {"value": "profile", "label": "Named profile on this machine"}],
                      help="Access keys are stored encrypted. A profile is read from the AWS config files of the machine running the API."),
            FieldSpec("access_key_id", "Access key ID", placeholder="AKIA...", when={"key": "auth_method", "equals": "keys"}),
            FieldSpec("secret_access_key", "Secret access key", type="password", secret=True, when={"key": "auth_method", "equals": "keys"}),
            FieldSpec("session_token", "Session token", type="password", secret=True, required=False,
                      help="Only for temporary credentials issued by STS.", when={"key": "auth_method", "equals": "keys"}),
            FieldSpec("profile", "Profile name", placeholder="default", when={"key": "auth_method", "equals": "profile"}),
            FieldSpec("region", "Default region", default="us-east-1", placeholder="us-east-1",
                      help="Used for validation and when a region is not chosen explicitly."),
            FieldSpec("endpoint_url", "Endpoint URL", required=False, advanced=True, placeholder="https://ec2.example.internal",
                      help="AWS-compatible endpoint URL. Loopback and private hosts work only when the server administrator lists them in LAKEHOUSE_FETCH_ALLOW_HOSTS."),
        ],
        permissions=[
            "sts:GetCallerIdentity",
            "ec2:DescribeRegions",
            "ec2:DescribeInstanceTypes",
            "ec2:DescribeImages",
            "ec2:DescribeInstances",
            "ec2:DescribeVpcs",
            "ec2:DescribeSubnets",
            "ec2:DescribeSecurityGroups",
            "ec2:CreateSecurityGroup",
            "ec2:AuthorizeSecurityGroupIngress",
            "ec2:DeleteSecurityGroup",
            "ec2:DescribeKeyPairs",
            "ec2:ImportKeyPair",
            "ec2:DeleteKeyPair",
            "ec2:RunInstances",
            "ec2:CreateTags",
            "ec2:StartInstances",
            "ec2:StopInstances",
            "ec2:RebootInstances",
            "ec2:TerminateInstances",
            "pricing:GetProducts (optional, for price estimates)",
        ],
        location_label="Region",
    )

    def __init__(self, values: dict[str, Any]):
        super().__init__(values)
        self._session_lock = threading.Lock()
        self._session: boto3.session.Session | None = None
        self._clients: dict[tuple[str, str, str], Any] = {}

    # ------------------------------------------------------------------ plumbing

    @property
    def _region(self) -> str:
        return str(self.values.get("region") or "us-east-1").strip()

    @property
    def _endpoint(self) -> str | None:
        raw = str(self.values.get("endpoint_url") or os.environ.get("LAKEHOUSE_AWS_ENDPOINT_URL") or "").strip()
        return raw or None

    @property
    def _scope(self) -> str:
        """Identifies this account/endpoint in the process-wide caches without storing a secret."""
        who = self.values.get("profile") if self.values.get("auth_method") == "profile" else self.values.get("access_key_id")
        return f"{self._endpoint or 'aws'}|{who or ''}"

    def _secrets(self) -> dict[str, Any]:
        return {k: self.values.get(k) for k in ("secret_access_key", "session_token", "access_key_id")}

    def _redact(self, text: str) -> str:
        return redact(text, self._secrets())

    def _boto_session(self) -> boto3.session.Session:
        with self._session_lock:
            if self._session is None:
                if self.values.get("auth_method", "keys") == "profile":
                    profile = str(self.values.get("profile") or "").strip()
                    if not profile:
                        raise ProviderError("AWS profile name is required", "invalid")
                    self._session = boto3.session.Session(profile_name=profile, region_name=self._region)
                else:
                    key, secret = self.values.get("access_key_id"), self.values.get("secret_access_key")
                    if not key or not secret:
                        raise ProviderError("Access key ID and secret access key are required", "auth")
                    self._session = boto3.session.Session(
                        aws_access_key_id=str(key).strip(),
                        aws_secret_access_key=str(secret).strip(),
                        aws_session_token=(str(self.values["session_token"]).strip() if self.values.get("session_token") else None),
                        region_name=self._region,
                    )
            return self._session

    def _client(self, service: str, region: str | None = None, attempts: int = 3) -> Any:
        region = region or self._region
        endpoint = self._endpoint
        if endpoint:
            parsed = urlparse(endpoint)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ProviderError(f"Endpoint URL must start with http:// or https://: {endpoint}", "invalid")
            if str(self.values.get("endpoint_url") or "").strip():  # the connection's own endpoint is user input; LAKEHOUSE_AWS_ENDPOINT_URL is the administrator's
                try:
                    netsafe.check_url(endpoint)
                except netsafe.UnsafeTarget as e:
                    raise ProviderError(f"Endpoint URL refused: {e}", "invalid") from e
        key = (service, region, str(attempts))
        with self._session_lock:
            cached = self._clients.get(key)
        if cached is not None:
            return cached
        session = self._boto_session()
        cfg = Config(
            connect_timeout=5,
            read_timeout=30,
            retries={"max_attempts": attempts, "mode": "standard"},
            user_agent_extra="lakehouse-studio",
            ignore_configured_endpoint_urls=self.values.get("auth_method", "keys") == "keys",
        )
        with self._session_lock:
            client = session.client(service, region_name=region, endpoint_url=endpoint, config=cfg)
            self._clients[key] = client
        return client

    def _translate(self, e: Exception) -> ProviderError:
        if isinstance(e, ClientError):
            err = e.response.get("Error", {})
            code = err.get("Code") or "Unknown"
            message = err.get("Message") or str(e)
            status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            return ProviderError(self._redact(f"AWS {code}: {message}"), _client_code(code, status))
        if isinstance(e, (NoCredentialsError, PartialCredentialsError)):
            return ProviderError(self._redact(f"AWS credentials unavailable: {e}"), "auth")
        if isinstance(e, ProfileNotFound):
            return ProviderError(self._redact(str(e)), "auth")
        if isinstance(e, (BotoConnectionError, HTTPClientError)):
            return ProviderError(self._redact(f"cannot reach the AWS endpoint {self._endpoint or '(default)'}: {e}"), "network")
        if isinstance(e, (InvalidRegionError, ParamValidationError)):
            return ProviderError(self._redact(str(e)), "invalid")
        if isinstance(e, WaiterError):
            return ProviderError(self._redact(f"AWS wait failed: {e}"), "api")
        return ProviderError(self._redact(f"AWS SDK error: {e}"), "api")

    @contextmanager
    def _guard(self) -> Iterator[None]:
        try:
            yield
        except ProviderError:
            raise
        except (BotoCoreError, ClientError) as e:
            raise self._translate(e) from e

    # ------------------------------------------------------------------ validation and catalogs

    def validate(self) -> Validation:
        try:
            with self._guard():
                ident = self._client("sts").get_caller_identity()
        except ProviderError as e:
            if e.code == "network":
                raise
            return Validation(False, None, str(e), code=e.code)
        arn, account = ident.get("Arn"), ident.get("Account")
        warnings: list[str] = []
        try:
            with self._guard():
                enabled = {r["RegionName"] for r in self._client("ec2").describe_regions()["Regions"]}
            if self._region not in enabled:
                warnings.append(f"Region {self._region} is not enabled for this account; choose one of the enabled regions when launching.")
        except ProviderError as e:
            if e.code == "network":
                raise
            warnings.append(f"Credentials are valid but listing regions failed, so EC2 access is not confirmed: {e}")
        return Validation(True, arn, f"Authenticated as {arn} (account {account})", warnings)

    def _enabled_regions(self) -> list[str]:
        with self._guard():
            return sorted(r["RegionName"] for r in self._client("ec2").describe_regions()["Regions"])

    def regions(self) -> list[Region]:
        with self._guard():
            items = self._client("ec2").describe_regions()["Regions"]
        return sorted((Region(r["RegionName"], _REGION_NAMES.get(r["RegionName"], r["RegionName"])) for r in items), key=lambda r: r.id)

    def machine_types(self, region: str) -> list[MachineType]:
        out: list[MachineType] = []
        with self._guard():
            ec2 = self._client("ec2", region)
            pages = ec2.get_paginator("describe_instance_types").paginate(Filters=[{"Name": "current-generation", "Values": ["true"]}])
            for page in pages:
                for t in page["InstanceTypes"]:
                    if t.get("CurrentGeneration") is False:
                        continue
                    archs = t.get("ProcessorInfo", {}).get("SupportedArchitectures", [])
                    arch = "arm64" if "arm64" in archs else "x86_64" if "x86_64" in archs else None
                    if arch is None:  # mac instances need dedicated hosts
                        continue
                    if "on-demand" not in t.get("SupportedUsageClasses", ["on-demand"]):
                        continue
                    vcpus = float(t.get("VCpuInfo", {}).get("DefaultVCpus") or 0)
                    mem = round(float(t.get("MemoryInfo", {}).get("SizeInMiB") or 0) / 1024, 2)
                    _remember_spec(self._scope, region, t["InstanceType"], vcpus, mem)
                    out.append(MachineType(id=t["InstanceType"], name=t["InstanceType"], vcpus=vcpus, memory_gb=mem, arch=arch,
                                           description=_describe_type(t)))
        return sorted(out, key=lambda m: (m.vcpus, m.memory_gb, m.id))

    def images(self, region: str) -> list[Image]:
        patterns = [f"ubuntu/images/hvm-ssd*/ubuntu-{code}-{ver}-{arch}-server-*"
                    for code, ver in (("noble", "24.04"), ("jammy", "22.04")) for arch in ("amd64", "arm64")]
        with self._guard():
            found = self._client("ec2", region).describe_images(Owners=[CANONICAL_OWNER], Filters=[
                {"Name": "name", "Values": patterns},
                {"Name": "state", "Values": ["available"]},
                {"Name": "root-device-type", "Values": ["ebs"]},
            ])["Images"]
        newest: dict[tuple[str, str], dict[str, Any]] = {}
        for im in found:
            m = re.search(r"ubuntu-(?:noble|jammy)-(\d\d\.\d\d)-(amd64|arm64)-server-", im.get("Name", ""))
            if not m:
                continue
            k = (m.group(1), m.group(2))
            if k not in newest or str(im.get("CreationDate", "")) > str(newest[k].get("CreationDate", "")):
                newest[k] = im
        out: list[Image] = []
        for (ver, arch), im in sorted(newest.items(), key=lambda kv: (-float(kv[0][0]), kv[0][1] != "amd64")):
            root = im.get("RootDeviceName")
            size = next((b["Ebs"].get("VolumeSize") for b in im.get("BlockDeviceMappings", []) if b.get("DeviceName") == root and "Ebs" in b), None)
            label = f"Ubuntu {ver} LTS ({'amd64' if arch == 'amd64' else 'arm64, Graviton'})"
            out.append(Image(id=im["ImageId"], name=label, description=im.get("Name", ""), os="ubuntu", version=ver,
                             default=(ver == "24.04" and arch == "amd64"), min_disk_gb=size))
        return out

    def price_hourly(self, region: str, machine_type: str) -> float | None:
        key = (self._scope, region, machine_type)
        with _lock:
            hit = _prices.get(key)
        if hit and time.monotonic() < hit[0]:
            return hit[1]
        price: float | None = None
        try:
            with self._guard():
                resp = self._client("pricing", "us-east-1", attempts=2).get_products(
                    ServiceCode="AmazonEC2",
                    MaxResults=20,
                    Filters=[{"Type": "TERM_MATCH", "Field": f, "Value": v} for f, v in (
                        ("instanceType", machine_type), ("regionCode", region), ("operatingSystem", "Linux"),
                        ("tenancy", "Shared"), ("preInstalledSw", "NA"), ("capacityStatus", "Used"),
                        ("licenseModel", "No License required"))],
                )
            price = _parse_price(resp.get("PriceList", []))
        except ProviderError as e:
            log.info("no AWS price for %s in %s: %s", machine_type, region, e)
        ttl = PRICE_TTL_SECONDS if price is not None else PRICE_MISS_TTL_SECONDS
        with _lock:
            _prices[key] = (time.monotonic() + ttl, price)
        return price

    # ------------------------------------------------------------------ instances

    def list_instances(self, region: str | None = None, managed_only: bool = False) -> list[Instance]:
        if region == "*":
            regions = self._enabled_regions()
            with ThreadPoolExecutor(max_workers=max(1, min(8, len(regions)))) as pool:
                results = list(pool.map(self._try_region, regions, [managed_only] * len(regions)))
            failures = [(r, res) for r, res in zip(regions, results) if isinstance(res, ProviderError)]
            if failures and len(failures) == len(regions):
                raise failures[0][1]
            for r, err in failures:
                log.warning("listing instances in %s failed: %s", r, err)
            return [i for res in results if not isinstance(res, ProviderError) for i in res]
        return self._list_region(region or self._region, managed_only)

    def _try_region(self, region: str, managed_only: bool) -> list[Instance] | ProviderError:
        try:
            return self._list_region(region, managed_only)
        except ProviderError as e:
            return e

    def _list_region(self, region: str, managed_only: bool) -> list[Instance]:
        filters = [{"Name": f"tag:{MANAGED_TAG[0]}", "Values": [MANAGED_TAG[1]]}] if managed_only else []
        raw: list[dict[str, Any]] = []
        with self._guard():
            for page in self._client("ec2", region).get_paginator("describe_instances").paginate(Filters=filters):
                for res in page["Reservations"]:
                    raw.extend(res["Instances"])
        specs = self._specs(region, {i["InstanceType"] for i in raw})
        self._sweep_async(region)
        return [self._to_instance(i, region, specs) for i in raw]

    def get_instance(self, region: str, instance_id: str) -> Instance:
        with self._guard():
            res = self._client("ec2", region).describe_instances(InstanceIds=[instance_id])["Reservations"]
        raw = [i for r in res for i in r["Instances"]]
        if not raw:
            raise ProviderError(f"AWS InvalidInstanceID.NotFound: instance {instance_id} does not exist in {region}", "not_found")
        return self._to_instance(raw[0], region, self._specs(region, {raw[0]["InstanceType"]}))

    def _specs(self, region: str, types: set[str]) -> dict[str, tuple[float, float]]:
        """vCPU and memory for instance types, from a process-wide cache filled by DescribeInstanceTypes."""
        with _lock:
            known = {t: _type_specs[(self._scope, region, t)] for t in types if (self._scope, region, t) in _type_specs}
        missing = sorted(types - set(known))
        for i in range(0, len(missing), 100):
            chunk = missing[i:i + 100]
            try:
                with self._guard():
                    for t in self._client("ec2", region).describe_instance_types(InstanceTypes=chunk)["InstanceTypes"]:
                        vcpus = float(t.get("VCpuInfo", {}).get("DefaultVCpus") or 0)
                        mem = round(float(t.get("MemoryInfo", {}).get("SizeInMiB") or 0) / 1024, 2)
                        _remember_spec(self._scope, region, t["InstanceType"], vcpus, mem)
                        known[t["InstanceType"]] = (vcpus, mem)
            except ProviderError as e:
                log.warning("could not look up vCPU/memory for %s in %s: %s", ", ".join(chunk), region, e)
        return known

    def _to_instance(self, i: dict[str, Any], region: str, specs: dict[str, tuple[float, float]]) -> Instance:
        tags = _tags(i.get("Tags"))
        launched = i.get("LaunchTime")
        spec = specs.get(i.get("InstanceType", ""))
        managed = tags.get(MANAGED_TAG[0]) == MANAGED_TAG[1]
        return Instance(
            id=i["InstanceId"],
            name=(tags.get("Name") or "").strip() or i["InstanceId"],
            state=_STATES.get(i.get("State", {}).get("Name", ""), "unknown"),
            region=region,
            machine_type=i.get("InstanceType", ""),
            public_ip=i.get("PublicIpAddress") or None,
            private_ip=i.get("PrivateIpAddress") or None,
            created_at=launched.isoformat() if isinstance(launched, datetime) else (str(launched) if launched else None),
            tags=tags,
            vcpus=spec[0] if spec else None,
            memory_gb=spec[1] if spec else None,
            image=i.get("ImageId"),
            ssh_user="ubuntu" if managed else None,
        )

    # ------------------------------------------------------------------ launch

    def launch(self, spec: LaunchSpec) -> Instance:
        region = spec.region
        with self._guard():
            ec2 = self._client("ec2", region)
            image_id = spec.image or next((im.id for im in self.images(region) if im.default), None)
            if not image_id:
                raise ProviderError(f"no Ubuntu 24.04 image found in {region}; choose an image explicitly", "not_found")
            image = self._describe_image(ec2, image_id, spec.disk_gb)
            vpc_id, subnets = self._default_network(ec2, region)
            base = re.sub(r"[^A-Za-z0-9._-]+", "-", spec.name).strip("-")[:40] or "instance"
            suffix = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(5))
            resource_name = f"{PREFIX}{base}-{suffix}"
            created = _now_tag()
            own_tags = [{"Key": MANAGED_TAG[0], "Value": MANAGED_TAG[1]}, {"Key": TAG_NAME, "Value": _ascii(spec.name, 256)},
                        {"Key": TAG_CREATED, "Value": created}]
            ports = [22] + [p for p in sorted(set(spec.extra_ports)) if p != 22]
            sg_id = ec2.create_security_group(
                GroupName=resource_name, VpcId=vpc_id, Description=_ascii(f"Lakehouse Studio instance {base}", 200),
                TagSpecifications=[{"ResourceType": "security-group", "Tags": [*own_tags, {"Key": "Name", "Value": resource_name}]}],
            )["GroupId"]
            try:
                ec2.authorize_security_group_ingress(GroupId=sg_id, IpPermissions=[
                    {"IpProtocol": "tcp", "FromPort": p, "ToPort": p,
                     "IpRanges": [{"CidrIp": spec.allowed_cidr, "Description": "Lakehouse Studio"}]} for p in ports])
                ec2.import_key_pair(KeyName=resource_name, PublicKeyMaterial=spec.ssh_public_key.strip().encode(),
                                    TagSpecifications=[{"ResourceType": "key-pair", "Tags": own_tags}])
            except (ClientError, BotoCoreError) as e:
                self._rollback(ec2, region, sg_id, None)
                raise e
            tags = {**spec.tags, MANAGED_TAG[0]: MANAGED_TAG[1], "Name": spec.name}
            tag_list = [{"Key": k, "Value": v} for k, v in tags.items()]
            token = uuid.uuid4().hex
            last: ClientError | None = None
            tried: list[str] = []
            for subnet in subnets:
                try:
                    run = ec2.run_instances(
                        ImageId=image_id, InstanceType=spec.machine_type, MinCount=1, MaxCount=1, KeyName=resource_name,
                        ClientToken=token,
                        NetworkInterfaces=[{"DeviceIndex": 0, "SubnetId": subnet["SubnetId"], "Groups": [sg_id],
                                            "AssociatePublicIpAddress": True, "DeleteOnTermination": True}],
                        BlockDeviceMappings=[{"DeviceName": image["root"], "Ebs": {
                            "VolumeSize": spec.disk_gb, "VolumeType": "gp3", "DeleteOnTermination": True}}],
                        MetadataOptions={"HttpTokens": "required", "HttpEndpoint": "enabled"},
                        TagSpecifications=[{"ResourceType": "instance", "Tags": tag_list}, {"ResourceType": "volume", "Tags": tag_list}],
                    )
                    inst = self._to_instance(run["Instances"][0], region, self._specs(region, {spec.machine_type}))
                    inst.state = "pending" if inst.state == "unknown" else inst.state
                    inst.disk_gb = spec.disk_gb
                    inst.tags = {**tags, **inst.tags}
                    inst.ssh_user = "ubuntu"
                    return inst
                except ClientError as e:
                    code = e.response.get("Error", {}).get("Code")
                    last = e
                    tried.append(subnet.get("AvailabilityZone", subnet["SubnetId"]))
                    if code not in ("Unsupported", "InsufficientInstanceCapacity") or subnet is subnets[-1]:
                        break
                    token = uuid.uuid4().hex
                except BotoCoreError as e:
                    last = e  # type: ignore[assignment]
                    break
            failed = self._rollback(ec2, region, sg_id, resource_name)
            assert last is not None
            err = self._translate(last)
            extra = f" (tried zones: {', '.join(tried)})" if len(tried) > 1 else ""
            raise ProviderError(f"{err}{extra}{failed}", err.code) from last

    def _describe_image(self, ec2: Any, image_id: str, disk_gb: int) -> dict[str, Any]:
        found = ec2.describe_images(ImageIds=[image_id])["Images"]
        if not found:
            raise ProviderError(f"AWS InvalidAMIID.NotFound: image {image_id} does not exist in this region", "not_found")
        im = found[0]
        if im.get("RootDeviceType", "ebs") != "ebs":
            raise ProviderError(f"image {image_id} is an instance-store image; only EBS-backed images can be launched", "invalid")
        root = im.get("RootDeviceName") or "/dev/sda1"
        minimum = next((b["Ebs"].get("VolumeSize") for b in im.get("BlockDeviceMappings", []) if b.get("DeviceName") == root and "Ebs" in b), None)
        if minimum and disk_gb < minimum:
            raise ProviderError(f"root disk of {disk_gb} GB is smaller than the {minimum} GB this image requires", "invalid")
        return {"root": root}

    def _default_network(self, ec2: Any, region: str) -> tuple[str, list[dict[str, Any]]]:
        vpcs = ec2.describe_vpcs(Filters=[{"Name": "is-default", "Values": ["true"]}])["Vpcs"]
        if not vpcs:
            raise ProviderError(f"{region} has no default VPC. Create one with `aws ec2 create-default-vpc --region {region}` "
                                "or choose a region that has one.", "invalid")
        vpc_id = vpcs[0]["VpcId"]
        subnets = ec2.describe_subnets(Filters=[{"Name": "vpc-id", "Values": [vpc_id]}])["Subnets"]
        if not subnets:
            raise ProviderError(f"the default VPC {vpc_id} in {region} has no subnets", "invalid")
        subnets.sort(key=lambda s: (not s.get("DefaultForAz", False), s.get("AvailabilityZone", ""), s["SubnetId"]))
        return vpc_id, subnets

    def _rollback(self, ec2: Any, region: str, sg_id: str, key_name: str | None) -> str:
        """Undo a failed launch. Returns text to append to the error when something could not be removed."""
        left: list[str] = []
        if key_name:
            err = self._delete_key(ec2, key_name)
            if err:
                self._record_leak(ec2, region, "key pair", key_name, err)
                left.append(f"key pair {key_name} ({err})")
        err = self._delete_sg(ec2, sg_id, attempts=1)
        if err:
            self._record_leak(ec2, region, "security group", sg_id, err)
            left.append(f"security group {sg_id} ({err})")
        return f". Could not remove {'; '.join(left)}; a later sweep will retry." if left else ""

    # ------------------------------------------------------------------ power and terminate

    def start(self, region: str, instance_id: str) -> None:
        with self._guard():
            self._client("ec2", region).start_instances(InstanceIds=[instance_id])

    def stop(self, region: str, instance_id: str) -> None:
        with self._guard():
            self._client("ec2", region).stop_instances(InstanceIds=[instance_id])

    def reboot(self, region: str, instance_id: str) -> None:
        with self._guard():
            self._client("ec2", region).reboot_instances(InstanceIds=[instance_id])

    def terminate(self, region: str, instance_id: str) -> None:
        with self._guard():
            ec2 = self._client("ec2", region)
            res = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"]
            raw = next((i for r in res for i in r["Instances"]), None)
            if raw is None:
                raise ProviderError(f"AWS InvalidInstanceID.NotFound: instance {instance_id} does not exist in {region}", "not_found")
            groups = _group_ids(raw)
            key_name = raw.get("KeyName")
            ec2.terminate_instances(InstanceIds=[instance_id])
        threading.Thread(target=self._cleanup_after_terminate, args=(region, instance_id, groups, key_name),
                         name=f"aws-cleanup-{instance_id}", daemon=True).start()
        self._sweep_async(region)

    def _cleanup_after_terminate(self, region: str, instance_id: str, group_ids: list[str], key_name: str | None) -> None:
        """Runs in a daemon thread. Never raises: every failure is logged."""
        try:
            ec2 = self._client("ec2", region)
            try:
                ec2.get_waiter("instance_terminated").wait(InstanceIds=[instance_id], WaiterConfig=TERMINATE_WAIT)
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") != "InvalidInstanceID.NotFound":
                    raise
            owned_groups = self._owned_groups(ec2, group_ids)
            for sg in owned_groups:
                err = self._delete_sg(ec2, sg, attempts=SG_DELETE_ATTEMPTS)
                if err:
                    self._record_leak(ec2, region, "security group", sg, err)
            if key_name and key_name.startswith(PREFIX) and self._owned_keys(ec2, [key_name]):
                err = self._delete_key(ec2, key_name)
                if err:
                    self._record_leak(ec2, region, "key pair", key_name, err)
        except Exception as e:  # noqa: BLE001 - a background thread must report, not die silently
            msg = self._redact(f"{type(e).__name__}: {e}")
            log.error("cleanup after terminating %s in %s failed: %s", instance_id, region, msg)

    def _owned_groups(self, ec2: Any, group_ids: list[str]) -> list[str]:
        if not group_ids:
            return []
        found = ec2.describe_security_groups(GroupIds=group_ids)["SecurityGroups"]
        return [g["GroupId"] for g in found if g.get("GroupName", "").startswith(PREFIX)
                and _tags(g.get("Tags")).get(MANAGED_TAG[0]) == MANAGED_TAG[1]]

    def _owned_keys(self, ec2: Any, names: list[str]) -> list[str]:
        found = ec2.describe_key_pairs(KeyNames=names)["KeyPairs"]
        return [k["KeyName"] for k in found if k.get("KeyName", "").startswith(PREFIX)
                and _tags(k.get("Tags")).get(MANAGED_TAG[0]) == MANAGED_TAG[1]]

    def _delete_sg(self, ec2: Any, sg_id: str, attempts: int) -> str | None:
        """Delete a security group, retrying while AWS still reports it in use. None on success, else the reason."""
        reason = ""
        for n in range(attempts):
            try:
                ec2.delete_security_group(GroupId=sg_id)
                return None
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "")
                if code == "InvalidGroup.NotFound":
                    return None
                reason = self._redact(f"AWS {code}: {e.response.get('Error', {}).get('Message', e)}")
                if code != "DependencyViolation":
                    return reason
            except BotoCoreError as e:
                return self._redact(f"AWS SDK error: {e}")
            if n < attempts - 1:
                time.sleep(SG_DELETE_DELAY)
        return reason

    def _delete_key(self, ec2: Any, key_name: str) -> str | None:
        try:
            ec2.delete_key_pair(KeyName=key_name)  # idempotent: AWS answers 200 for a missing key pair
            return None
        except ClientError as e:
            err = e.response.get("Error", {})
            return self._redact(f"AWS {err.get('Code')}: {err.get('Message', e)}")
        except BotoCoreError as e:
            return self._redact(f"AWS SDK error: {e}")

    def _record_leak(self, ec2: Any, region: str, kind: str, rid: str, error: str) -> None:
        log.error("could not delete %s %s in %s: %s", kind, rid, region, error)
        try:
            target = rid
            if kind == "key pair":  # CreateTags takes the key pair id, not its name
                target = ec2.describe_key_pairs(KeyNames=[rid])["KeyPairs"][0]["KeyPairId"]
            ec2.create_tags(Resources=[target], Tags=[{"Key": TAG_ERROR, "Value": _ascii(error, 250)}])
        except (ClientError, BotoCoreError, KeyError, IndexError) as e:
            log.warning("could not tag %s %s with its cleanup error: %s", kind, rid, self._redact(str(e)))

    # ------------------------------------------------------------------ orphan sweep

    def _sweep_async(self, region: str) -> None:
        key = (self._scope, region, "sweep")
        with _lock:
            now = time.monotonic()
            if now - _sweep_at.get(key, -SWEEP_INTERVAL_SECONDS) < SWEEP_INTERVAL_SECONDS:
                return
            _sweep_at[key] = now
        threading.Thread(target=self._sweep, args=(region,), name=f"aws-sweep-{region}", daemon=True).start()

    def _sweep(self, region: str) -> None:
        """Delete lakehouse-tagged security groups and key pairs that no live instance uses and that are past the
        launch grace period. Runs in a daemon thread; failures are logged and recorded, never raised."""
        try:
            ec2 = self._client("ec2", region)
            used_groups: set[str] = set()
            used_keys: set[str] = set()
            for page in ec2.get_paginator("describe_instances").paginate(Filters=[{
                    "Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped", "shutting-down"]}]):
                for res in page["Reservations"]:
                    for i in res["Instances"]:
                        used_groups.update(g["GroupId"] for g in i.get("SecurityGroups", []))
                        if i.get("KeyName"):
                            used_keys.add(i["KeyName"])
            groups = ec2.describe_security_groups(Filters=[{"Name": f"tag:{MANAGED_TAG[0]}", "Values": [MANAGED_TAG[1]]}])["SecurityGroups"]
            for g in groups:
                if (g.get("GroupName", "").startswith(PREFIX) and g["GroupId"] not in used_groups
                        and _age_seconds(_tags(g.get("Tags"))) > SWEEP_GRACE_SECONDS):
                    err = self._delete_sg(ec2, g["GroupId"], attempts=1)
                    if err and "DependencyViolation" not in err:
                        self._record_leak(ec2, region, "security group", g["GroupId"], err)
                    elif not err:
                        log.info("swept orphaned security group %s in %s", g["GroupId"], region)
            for k in ec2.describe_key_pairs()["KeyPairs"]:
                name = k.get("KeyName", "")
                tags = _tags(k.get("Tags"))
                if (name.startswith(PREFIX) and tags.get(MANAGED_TAG[0]) == MANAGED_TAG[1] and name not in used_keys
                        and _age_seconds(tags) > SWEEP_GRACE_SECONDS):
                    err = self._delete_key(ec2, name)
                    if err:
                        self._record_leak(ec2, region, "key pair", name, err)
                    else:
                        log.info("swept orphaned key pair %s in %s", name, region)
        except Exception as e:  # noqa: BLE001
            log.warning("orphan sweep in %s failed: %s", region, self._redact(f"{type(e).__name__}: {e}"))


def _group_ids(raw: dict[str, Any]) -> list[str]:
    """Security groups of a described instance: its own list plus those of its network interfaces."""
    ids = [g["GroupId"] for g in raw.get("SecurityGroups", [])]
    for eni in raw.get("NetworkInterfaces", []):
        ids.extend(g["GroupId"] for g in eni.get("Groups", []))
    return list(dict.fromkeys(ids))


def _remember_spec(scope: str, region: str, instance_type: str, vcpus: float, mem: float) -> None:
    with _lock:
        _type_specs[(scope, region, instance_type)] = (vcpus, mem)


def _describe_type(t: dict[str, Any]) -> str:
    parts = []
    maker = t.get("ProcessorInfo", {}).get("Manufacturer")
    if maker:
        parts.append(maker)
    net = t.get("NetworkInfo", {}).get("NetworkPerformance")
    if net:
        parts.append(f"{net[0].lower()}{net[1:]} network")
    storage = t.get("InstanceStorageInfo", {}).get("TotalSizeInGB")
    parts.append(f"{storage} GB local storage" if storage else "EBS only")
    return ", ".join(parts)


def _parse_price(price_list: list[Any]) -> float | None:
    """Lowest positive on-demand hourly USD rate in a Pricing API PriceList."""
    rates: list[float] = []
    for raw in price_list:
        product = json.loads(raw) if isinstance(raw, str) else raw
        for term in product.get("terms", {}).get("OnDemand", {}).values():
            for dim in term.get("priceDimensions", {}).values():
                usd = dim.get("pricePerUnit", {}).get("USD")
                if dim.get("unit") == "Hrs" and usd and float(usd) > 0:
                    rates.append(float(usd))
    return min(rates) if rates else None


PROVIDER = AwsProvider
