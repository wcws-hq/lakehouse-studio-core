# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Google Compute Engine provider.

Transport: plain httpx against the Compute REST API (https://cloud.google.com/compute/docs/reference/rest/v1) with a
bearer token minted by google-auth's service-account JWT grant (RFC 7523 against the key's `token_uri`). REST over httpx
was chosen over google-cloud-compute because every request (method, path, query, body, Authorization header) is then
exactly what this module builds, which makes it checkable byte for byte against the REST reference.

The API's `region` parameter carries the zone id (for example us-central1-a); the provider's location label is "Zone".
Nothing here touches the network until a method is called: the key JSON is parsed on first use.
"""
import json
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from google.auth import exceptions as gauth_exceptions
from google.auth.transport import requests as gauth_requests
from google.oauth2 import service_account

from app import netsafe
from app.cloud.providers import _rest
from app.cloud.providers.base import (
    MANAGED_TAG, FieldSpec, Image, Instance, LaunchSpec, MachineType, Provider, ProviderError, ProviderInfo, Region, Validation,
)

SCOPES = ["https://www.googleapis.com/auth/compute"]
IMAGE_PROJECT = "ubuntu-os-cloud"
# (image family, version, architecture label)
IMAGE_FAMILIES = [
    ("ubuntu-2404-lts-amd64", "24.04", "x86_64"),
    ("ubuntu-2404-lts-arm64", "24.04", "arm64"),
    ("ubuntu-2204-lts", "22.04", "x86_64"),
    ("ubuntu-2204-lts-arm64", "22.04", "arm64"),
]
DEFAULT_FAMILY = "ubuntu-2404-lts-amd64"
DEFAULT_ARM_FAMILY = "ubuntu-2404-lts-arm64"
SSH_USER = "ubuntu"
PAGE_SIZE = 500
TOKEN_TIMEOUT = 15.0
POLL_SECONDS = 1.0
# Upper bounds (seconds) for waiting on an operation before returning with the operation still running.
FIREWALL_WAIT = 20.0
INSERT_WAIT = 20.0
POWER_WAIT = 5.0
DELETE_WAIT = 45.0

_NAME = re.compile(r"^[a-z]([-a-z0-9]*[a-z0-9])?$")
_LABEL_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_LABEL_VALUE = re.compile(r"^[a-z0-9_-]{0,63}$")
_QUOTA_REASONS = {"quotaExceeded", "rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded", "limitExceeded"}
_STATE = {
    "PROVISIONING": "pending", "STAGING": "pending", "RUNNING": "running", "STOPPING": "stopping", "SUSPENDING": "stopping",
    "STOPPED": "stopped", "SUSPENDED": "stopped",
    "TERMINATED": "stopped",  # GCP calls a stopped (not deleted) instance TERMINATED
    "REPAIRING": "unknown",
}


class GcpProvider(Provider):
    info = ProviderInfo(
        id="gcp", label="Google Cloud", service="Compute Engine", kind="cloud",
        description="Launch and manage Compute Engine VMs with a service account key. Each launch creates one firewall rule "
                    "(SSH plus the ports you choose, from your address only) that is removed when the instance is terminated.",
        docs="https://cloud.google.com/compute/docs/reference/rest/v1",
        location_label="Zone",
        fields=[
            FieldSpec("service_account_json", "Service account key (JSON)", type="textarea", secret=True, required=True,
                      help="Paste the whole JSON key file of a service account (IAM and admin, Service accounts, Keys, Add key).",
                      placeholder='{"type": "service_account", ...}'),
            FieldSpec("project", "Project", required=False,
                      help="Project id. Leave blank to use the project_id from the service account key.", placeholder="my-project-123"),
            FieldSpec("zone", "Default zone", required=True, default="us-central1-a",
                      help="Zone used when no zone is chosen, for example us-central1-a."),
        ],
        permissions=[
            "roles/compute.instanceAdmin.v1 (recommended)",
            "roles/compute.securityAdmin (recommended, for the per-instance firewall rules)",
            "or one custom role with the permissions below",
            "compute.projects.get",
            "compute.zones.list",
            "compute.machineTypes.list",
            "compute.machineTypes.get",
            "compute.images.getFromFamily (project ubuntu-os-cloud)",
            "compute.instances.list",
            "compute.instances.get",
            "compute.instances.create",
            "compute.instances.start",
            "compute.instances.stop",
            "compute.instances.reset",
            "compute.instances.delete",
            "compute.instances.setMetadata",
            "compute.instances.setLabels",
            "compute.instances.setTags",
            "compute.disks.create",
            "compute.subnetworks.use",
            "compute.subnetworks.useExternalIp",
            "compute.firewalls.create",
            "compute.firewalls.delete",
            "compute.firewalls.get",
            "compute.networks.updatePolicy",
            "compute.zoneOperations.get",
            "compute.globalOperations.get",
        ],
    )
    endpoint = "https://compute.googleapis.com/compute/v1"

    def __init__(self, values: dict[str, Any]):
        super().__init__(values)
        self._creds: service_account.Credentials | None = None
        self._key: dict[str, Any] | None = None

    # ------------------------------------------------------------------ credentials

    def _key_info(self) -> dict[str, Any]:
        if self._key is None:
            raw = self.values.get("service_account_json")
            if not isinstance(raw, str) or not raw.strip():
                raise ProviderError("the service account key (JSON) is empty", "invalid")
            try:
                data = json.loads(raw, strict=False)
            except ValueError as e:
                raise ProviderError(f"the service account key is not valid JSON: {e}", "invalid") from e
            if not isinstance(data, dict):
                raise ProviderError("the service account key must be a JSON object", "invalid")
            kind = data.get("type")
            if kind != "service_account":
                raise ProviderError(
                    f"this is not a service account key (its type is {kind!r}, expected 'service_account'); "
                    "create a key under IAM and admin, Service accounts, Keys", "invalid")
            missing = [k for k in ("client_email", "private_key", "token_uri") if not data.get(k)]
            if missing:
                raise ProviderError(f"the service account key is missing {', '.join(missing)}", "invalid")
            self._key = data
        return self._key

    def _project(self) -> str:
        project = (self.values.get("project") or "").strip() or self._key_info().get("project_id")
        if not project:
            raise ProviderError("no project: set Project, or use a key that contains project_id", "invalid")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.:-]{0,61}[a-z0-9]", str(project)):
            raise ProviderError(f"{project!r} is not a valid project id", "invalid")
        return str(project)

    def _token(self) -> str:
        if self._creds is None:
            key = self._key_info()
            try:
                self._creds = service_account.Credentials.from_service_account_info(key, scopes=SCOPES)
            except (ValueError, gauth_exceptions.GoogleAuthError) as e:
                raise ProviderError(f"the service account private key cannot be used: {e}", "invalid") from e
        if not self._creds.valid:
            try:
                netsafe.check_url(self._key_info()["token_uri"])  # the key file is user input: its token endpoint is judged like any outbound host
            except netsafe.UnsafeTarget as e:
                raise ProviderError(f"the key's token_uri is refused: {e}", "invalid") from e
            try:
                self._creds.refresh(_token_transport)
            except gauth_exceptions.TransportError as e:
                raise ProviderError(f"cannot reach the token endpoint {self._key_info()['token_uri']}: {e}", "network") from e
            except gauth_exceptions.RefreshError as e:
                raise ProviderError(f"Google rejected the service account key: {_refresh_reason(e)}", "auth") from e
        return self._creds.token

    # ------------------------------------------------------------------ HTTP

    def _send(self, method: str, path: str, *, params: dict[str, Any] | None = None, body: Any = None) -> Any:
        headers = {"Authorization": f"Bearer {self._token()}"}
        try:
            with _rest.client(self.endpoint, headers) as c:
                r = c.request(method, path, params=params, json=body)
        except httpx.TransportError as e:
            raise ProviderError(f"cannot reach {httpx.URL(self.endpoint).host}: {e}", "network") from e
        try:
            data = r.json() if r.content else None
        except ValueError:
            data = None
        if r.is_success:
            return data
        raise _api_error(r.status_code, data, r.text, r.reason_phrase)

    def _pages(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            q = {"maxResults": PAGE_SIZE, **(params or {})}
            if token:
                q["pageToken"] = token
            page = self._send("GET", path, params=q) or {}
            out.append(page)
            token = page.get("nextPageToken")
            if not token:
                return out

    def _wait(self, op: dict[str, Any], zone: str | None, seconds: float) -> dict[str, Any]:
        """Poll an operation until it is DONE or `seconds` pass. A finished operation with an error raises it; one still
        running is returned as is (the request was accepted, the cloud is still working)."""
        p = self._project()
        scope = f"zones/{zone}" if zone else "global"
        deadline = time.monotonic() + seconds
        while True:
            if op.get("status") == "DONE":
                if op.get("error"):
                    raise _operation_error(op)
                return op
            if time.monotonic() >= deadline:
                return op
            time.sleep(POLL_SECONDS)
            op = self._send("GET", f"/projects/{p}/{scope}/operations/{op['name']}")

    # ------------------------------------------------------------------ validation and catalogs

    def validate(self) -> Validation:
        try:
            project = self._project()
            self._send("GET", f"/projects/{project}")
            email = self._key_info()["client_email"]
        except ProviderError as e:
            return Validation(ok=False, identity=None, detail=str(e), code=e.code)
        return Validation(ok=True, identity=f"{email} @ {project}", detail=f"Compute Engine API reachable for project {project}")

    def regions(self) -> list[Region]:
        p = self._project()
        zones = [z for page in self._pages(f"/projects/{p}/zones") for z in page.get("items", []) if z.get("status") == "UP"]
        return sorted((Region(id=z["name"], name=z["name"], location=_tail(z.get("region"))) for z in zones), key=lambda r: r.id)

    def machine_types(self, region: str) -> list[MachineType]:
        """Machine types of one zone. Price is always None: the Compute Engine API publishes no prices (they live in the
        Cloud Billing Catalog), so none are invented here."""
        zone, p = self._zone(region), self._project()
        out = []
        for page in self._pages(f"/projects/{p}/zones/{zone}/machineTypes"):
            for t in page.get("items", []):
                if t.get("deprecated"):
                    continue
                out.append(MachineType(
                    id=t["name"], name=t["name"], vcpus=float(t.get("guestCpus", 0)), memory_gb=round(t.get("memoryMb", 0) / 1024, 3),
                    price_hourly=None, arch="arm64" if t.get("architecture") == "ARM64" else "x86_64", description=t.get("description", "")))
        return sorted(out, key=lambda t: (t.vcpus, t.memory_gb, t.id))

    def price_hourly(self, region: str, machine_type: str) -> float | None:
        return None

    def images(self, region: str) -> list[Image]:
        self._zone(region)
        out: list[Image] = []
        for family, version, arch in IMAGE_FAMILIES:
            try:
                img = self._send("GET", f"/projects/{IMAGE_PROJECT}/global/images/family/{family}")
            except ProviderError as e:
                if e.code == "not_found":
                    continue  # this family does not exist (some arm64 families)
                raise
            link = img.get("selfLink") or f"projects/{IMAGE_PROJECT}/global/images/{img['name']}"
            size = img.get("diskSizeGb")
            out.append(Image(id=link, name=f"Ubuntu {version} LTS ({arch})", description=img.get("description") or img["name"],
                             version=version, default=family == DEFAULT_FAMILY, min_disk_gb=int(size) if size else None))
        if not out:
            raise ProviderError(f"none of the Ubuntu image families {', '.join(f for f, _, _ in IMAGE_FAMILIES)} exist in project {IMAGE_PROJECT}", "not_found")
        if not any(i.default for i in out):
            next(i for i in out if "x86_64" in i.name).default = True
        return out

    # ------------------------------------------------------------------ instances

    def list_instances(self, region: str | None = None, managed_only: bool = False) -> list[Instance]:
        p = self._project()
        if region == "*":
            items = [inst for page in self._pages(f"/projects/{p}/aggregated/instances")
                     for scoped in (page.get("items") or {}).values() for inst in scoped.get("instances", [])]
            found = [self._instance(i) for i in items]
        else:
            zone = self._zone(region or self.values.get("zone"))
            found = [self._instance(i, zone) for page in self._pages(f"/projects/{p}/zones/{zone}/instances") for i in page.get("items", [])]
        found = [i for i in found if i.managed] if managed_only else found
        return sorted(found, key=lambda i: (i.region, i.name))

    def get_instance(self, region: str, instance_id: str) -> Instance:
        zone = self._zone(region)
        return self._instance(self._raw_instance(zone, instance_id), zone)

    def _raw_instance(self, zone: str, name: str) -> dict[str, Any]:
        return self._send("GET", f"/projects/{self._project()}/zones/{zone}/instances/{self._instance_name(name)}")

    def launch(self, spec: LaunchSpec) -> Instance:
        p, zone = self._project(), self._zone(spec.region)
        name = self._instance_name(spec.name)
        fw_name, tag = f"lakehouse-{name}", f"lh-{name}"
        if len(fw_name) > 63:
            raise ProviderError(f"instance name {name!r} is too long: the firewall rule name {fw_name!r} would exceed 63 characters", "invalid")
        labels = _labels(spec.tags)
        key = " ".join(spec.ssh_public_key.split())
        if not key:
            raise ProviderError("no SSH public key to install", "invalid")
        image = spec.image or self._default_image(zone, spec.machine_type)
        ports = ["22"] + [str(x) for x in sorted({x for x in spec.extra_ports if x != 22})]
        firewall = {
            "name": fw_name,
            "description": f"Lakehouse Studio: SSH and chosen ports for {name}",
            "network": "global/networks/default",
            "direction": "INGRESS",
            "priority": 1000,
            "allowed": [{"IPProtocol": "tcp", "ports": ports}],
            "sourceRanges": [spec.allowed_cidr],
            "targetTags": [tag],
        }
        self._wait(self._send("POST", f"/projects/{p}/global/firewalls", body=firewall), None, FIREWALL_WAIT)
        body = {
            "name": name,
            "machineType": f"zones/{zone}/machineTypes/{spec.machine_type}",
            "disks": [{
                "boot": True, "autoDelete": True, "type": "PERSISTENT", "mode": "READ_WRITE",
                "initializeParams": {"sourceImage": image, "diskSizeGb": str(spec.disk_gb), "diskType": f"zones/{zone}/diskTypes/pd-balanced"},
            }],
            "networkInterfaces": [{
                "network": "global/networks/default",
                "accessConfigs": [{"type": "ONE_TO_ONE_NAT", "name": "External NAT"}],
            }],
            "metadata": {"items": [
                {"key": "ssh-keys", "value": f"{SSH_USER}:{key}"},
                {"key": "block-project-ssh-keys", "value": "true"},
            ]},
            "labels": labels,
            "tags": {"items": [tag]},
            "shieldedInstanceConfig": {"enableSecureBoot": False, "enableVtpm": True, "enableIntegrityMonitoring": True},
        }
        try:
            self._wait(self._send("POST", f"/projects/{p}/zones/{zone}/instances", body=body), zone, INSERT_WAIT)
        except ProviderError as e:
            leftover = self._drop_firewall(fw_name)
            raise ProviderError(f"{e}{leftover}", e.code) from e
        try:
            inst = self.get_instance(zone, name)
        except ProviderError as e:
            if e.code != "not_found":
                raise
            inst = self._instance({**body, "status": "PROVISIONING"}, zone)  # accepted, not yet listed
        inst.image = image
        return inst

    def _drop_firewall(self, fw_name: str) -> str:
        """Best effort removal after a failed launch. Returns text to append to the error, empty when it was removed."""
        try:
            self._remove_firewall(fw_name)
        except ProviderError as e:
            return f" (the firewall rule {fw_name} was created and could not be removed: {e}; delete it in the Google Cloud console)"
        return ""

    def _remove_firewall(self, fw_name: str) -> None:
        try:
            op = self._send("DELETE", f"/projects/{self._project()}/global/firewalls/{fw_name}")
        except ProviderError as e:
            if e.code == "not_found":
                return
            raise
        self._wait(op, None, FIREWALL_WAIT)

    def _default_image(self, zone: str, machine_type: str) -> str:
        p = self._project()
        mt = self._send("GET", f"/projects/{p}/zones/{zone}/machineTypes/{machine_type}")
        family = DEFAULT_ARM_FAMILY if mt.get("architecture") == "ARM64" else DEFAULT_FAMILY
        img = self._send("GET", f"/projects/{IMAGE_PROJECT}/global/images/family/{family}")
        return img.get("selfLink") or f"projects/{IMAGE_PROJECT}/global/images/{img['name']}"

    def _power(self, region: str, instance_id: str, verb: str) -> None:
        zone, name = self._zone(region), self._instance_name(instance_id)
        op = self._send("POST", f"/projects/{self._project()}/zones/{zone}/instances/{name}/{verb}")
        self._wait(op, zone, POWER_WAIT)

    def start(self, region: str, instance_id: str) -> None:
        self._power(region, instance_id, "start")

    def stop(self, region: str, instance_id: str) -> None:
        self._power(region, instance_id, "stop")

    def reboot(self, region: str, instance_id: str) -> None:
        self._power(region, instance_id, "reset")  # a hard reset: the Compute API has no graceful reboot call

    def terminate(self, region: str, instance_id: str) -> None:
        """instances.delete (boot disks are autoDelete), then the per-instance firewall rule.

        The rule is removed once the delete operation finished or DELETE_WAIT elapsed. If the instance is still being
        deleted at that point the rule goes anyway: it only grants access and the instance is already on its way out."""
        zone, name, p = self._zone(region), self._instance_name(instance_id), self._project()
        raw = self._raw_instance(zone, name)
        ours = (raw.get("labels") or {}).get(MANAGED_TAG[0]) == MANAGED_TAG[1] and f"lh-{name}" in (raw.get("tags") or {}).get("items", [])
        self._wait(self._send("DELETE", f"/projects/{p}/zones/{zone}/instances/{name}"), zone, DELETE_WAIT)
        if ours:
            try:
                self._remove_firewall(f"lakehouse-{name}")
            except ProviderError as e:
                raise ProviderError(f"instance {name} was deleted but its firewall rule lakehouse-{name} could not be removed: {e}; "
                                    "delete it in the Google Cloud console", e.code) from e

    # ------------------------------------------------------------------ helpers

    def _zone(self, zone: str | None) -> str:
        if not zone or not _NAME.match(zone):
            raise ProviderError(f"{zone!r} is not a valid zone id (for example us-central1-a)", "invalid")
        return zone

    def _instance_name(self, name: str) -> str:
        if not isinstance(name, str) or not _NAME.match(name) or len(name) > 63:
            raise ProviderError(
                f"{name!r} is not a valid Compute Engine instance name: use 1-63 lowercase letters, digits and dashes, "
                "starting with a letter and not ending with a dash", "invalid")
        return name

    def _instance(self, item: dict[str, Any], zone: str | None = None) -> Instance:
        nics = item.get("networkInterfaces") or [{}]
        access = nics[0].get("accessConfigs") or [{}]
        boot = next((d for d in item.get("disks", []) if d.get("boot")), {})
        size = boot.get("diskSizeGb") or (boot.get("initializeParams") or {}).get("diskSizeGb")
        labels = dict(item.get("labels") or {})
        return Instance(
            id=item["name"], name=item["name"], state=_STATE.get(item.get("status", ""), "unknown"),
            region=_tail(item.get("zone")) or zone or "", machine_type=_tail(item.get("machineType")) or "",
            public_ip=access[0].get("natIP"), private_ip=nics[0].get("networkIP"),
            created_at=_iso(item.get("creationTimestamp")), tags=labels, disk_gb=int(size) if size else None,
            ssh_user=SSH_USER if labels.get(MANAGED_TAG[0]) == MANAGED_TAG[1] else None)


# ---------------------------------------------------------------------- module helpers

_requests = gauth_requests.Request()  # builds a requests.Session only; no network until a token is requested


def _token_transport(url: str, method: str = "GET", body: Any = None, headers: Any = None, timeout: Any = None, **kwargs: Any):
    """google-auth transport with a bounded timeout (the default is two minutes)."""
    return _requests(url, method, body, headers, timeout=TOKEN_TIMEOUT, **kwargs)


def _refresh_reason(e: gauth_exceptions.RefreshError) -> str:
    detail = e.args[1] if len(e.args) > 1 and isinstance(e.args[1], dict) else {}
    if detail.get("error"):
        return f"{detail['error']}: {detail.get('error_description') or 'no description'}"
    return str(e.args[0]) if e.args else str(e)


def _tail(url: str | None) -> str | None:
    return url.rstrip("/").rsplit("/", 1)[-1] if url else None


def _iso(ts: str | None) -> str | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts).astimezone(timezone.utc).isoformat()
    except ValueError:
        return ts


def _labels(tags: dict[str, str]) -> dict[str, str]:
    labels = {MANAGED_TAG[0]: MANAGED_TAG[1], **tags}
    if len(labels) > 64:
        raise ProviderError("Compute Engine allows at most 64 labels per instance", "invalid")
    for k, v in labels.items():
        if not _LABEL_KEY.match(k) or not _LABEL_VALUE.match(v):
            raise ProviderError(
                f"label {k}={v!r} is not valid for Compute Engine: keys start with a lowercase letter, keys and values use "
                "only lowercase letters, digits, '-' and '_' (max 63 characters)", "invalid")
    return labels


def _api_error(status: int, body: Any, text: str, reason_phrase: str) -> ProviderError:
    err = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else {}
    reasons = [e.get("reason") for e in err.get("errors", []) if isinstance(e, dict) and e.get("reason")]
    message = err.get("message") or text[:300].strip() or reason_phrase
    reason = reasons[0] if reasons else err.get("status")
    if status == 403 and (_QUOTA_REASONS & set(reasons)):
        code = "quota"
    else:
        code = {400: "invalid", 401: "auth", 403: "permission", 404: "not_found", 409: "invalid", 412: "invalid", 429: "quota"}.get(status, "api")
    return ProviderError(f"Compute Engine answered {status}{f' ({reason})' if reason else ''}: {message}", code)


def _operation_error(op: dict[str, Any]) -> ProviderError:
    errors = (op.get("error") or {}).get("errors") or []
    text = "; ".join(f"{e.get('code', 'ERROR')}: {e.get('message', '')}".strip() for e in errors) or "the operation failed"
    status = op.get("httpErrorStatusCode")
    codes = " ".join(str(e.get("code", "")) for e in errors)
    if status == 429 or "QUOTA" in codes or "EXHAUSTED" in codes:  # quota errors also arrive with HTTP 403
        code = "quota"
    elif status == 403 or "PERMISSION" in codes:
        code = "permission"
    elif status == 404 or "NOT_FOUND" in codes:
        code = "not_found"
    elif status in (400, 409):
        code = "invalid"
    else:
        code = "api"
    what = " ".join(x for x in ("Compute Engine operation", op.get("operationType"), op.get("name")) if x)
    return ProviderError(f"{what} failed: {text}", code)


PROVIDER = GcpProvider
