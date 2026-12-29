# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""DigitalOcean Droplets through the public REST API (https://docs.digitalocean.com/reference/api/).

Design notes
- The API is global: no region is configured on the connection and droplet ids are unique account wide. The list API
  has no region filter, so `list_instances(region)` filters client-side on `region.slug`; `None` and "*" both mean
  every region.
- Launch creates, in this order: an account SSH key record (or reuses the one already registered for the same public
  key), a tag `lh-fw-<name>-<id>`, a cloud firewall of the same name that targets that tag, and the droplet carrying
  the tag. The firewall exists before the droplet so the droplet never boots unfiltered. A failed launch deletes what
  it created. Terminate deletes the droplet, then the firewall, the tag and (only when this integration created it
  for this instance) the SSH key record, and names anything it could not remove.
- DO firewalls are default-deny in both directions once they exist, so outbound is opened explicitly (tcp, udp, icmp
  to anywhere). Inbound is tcp 22 plus spec.extra_ports from spec.allowed_cidr only.
- stop() is `power_off` (hard, like pulling the plug; a graceful `shutdown` needs a cooperating guest). A powered off
  droplet is still billed by DigitalOcean. reboot() is the soft `reboot` action.
- The root disk is fixed by the size slug, so spec.disk_gb is ignored (`custom_disk=False`).
"""
import base64
import hashlib
import re
import secrets
from typing import Any

import httpx

from app.cloud.providers import _rest
from app.cloud.providers.base import (
    MANAGED_TAG, FieldSpec, Image, Instance, LaunchSpec, MachineType, Provider, ProviderError, ProviderInfo, Region,
    Validation,
)

BASE_URL = "https://api.digitalocean.com/v2"
PAGE_SIZE = 200
FW_PREFIX = "lh-fw-"
KEY_PREFIX = "lh-key-"
DEFAULT_IMAGE = "ubuntu-24-04-x64"
UBUNTU = {"ubuntu-24-04-x64": "24.04", "ubuntu-22-04-x64": "22.04"}
STATES = {"new": "pending", "active": "running", "off": "stopped", "archive": "terminated"}


def _message(body: Any) -> str | None:
    """DigitalOcean error body: {"id": "unauthorized", "message": "Unable to authenticate you", "request_id": ...}."""
    if not isinstance(body, dict) or not body.get("message"):
        return None
    return f"{body['message']} ({body['id']})" if body.get("id") else str(body["message"])


def _fingerprint(public_key: str) -> str:
    """MD5 fingerprint in the colon form DigitalOcean uses to address account keys."""
    parts = public_key.split()
    if len(parts) < 2:
        raise ProviderError("the SSH public key is not an OpenSSH public key line", "invalid")
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except ValueError as e:
        raise ProviderError(f"the SSH public key is not valid base64: {e}", "invalid") from e
    digest = hashlib.md5(blob).hexdigest()  # noqa: S324 - the fingerprint format is defined by DigitalOcean
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "host"


def _numeric(instance_id: str) -> str:
    if not str(instance_id).isdigit():
        raise ProviderError(f"'{instance_id}' is not a droplet id", "invalid")
    return str(instance_id)


def _decode_tags(tags: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for tag in tags or []:
        key, sep, value = tag.partition(":")
        out[key] = value if sep else ""
    return out


def _encode_tag(key: str, value: str) -> str:
    return f"{key}:{value}" if value else key


def _public_v4(droplet: dict[str, Any], kind: str) -> str | None:
    return next((n["ip_address"] for n in (droplet.get("networks") or {}).get("v4", []) if n.get("type") == kind), None)


def _instance(d: dict[str, Any]) -> Instance:
    size = d.get("size") or {}
    image = d.get("image") or {}
    return Instance(
        id=str(d["id"]), name=d["name"], state=STATES.get(d.get("status", ""), "unknown"),
        region=(d.get("region") or {}).get("slug", ""), machine_type=d.get("size_slug") or size.get("slug", ""),
        public_ip=_public_v4(d, "public"), private_ip=_public_v4(d, "private"), created_at=d.get("created_at"),
        tags=_decode_tags(d.get("tags") or []), disk_gb=d.get("disk"), vcpus=d.get("vcpus"),
        memory_gb=round(d["memory"] / 1024, 3) if d.get("memory") is not None else None,
        price_hourly=size.get("price_hourly"), image=image.get("slug") or image.get("name"), ssh_user="root")


class DigitalOceanProvider(Provider):
    info = ProviderInfo(
        id="digitalocean", label="DigitalOcean", service="Droplets", kind="vps",
        description="Launch and manage Droplets with a personal access token. Each launch gets its own cloud firewall.",
        docs="https://docs.digitalocean.com/reference/api/",
        fields=[FieldSpec(
            key="token", label="Personal access token", type="password", required=True, secret=True,
            help="Create it under API > Tokens with read and write scope (or the custom scopes listed below).",
            placeholder="dop_v1_...")],
        permissions=["account:read", "regions:read", "sizes:read", "image:read",
                     "droplet:create", "droplet:read", "droplet:update", "droplet:delete",
                     "ssh_key:create", "ssh_key:read", "ssh_key:delete",
                     "firewall:create", "firewall:read", "firewall:delete",
                     "tag:create", "tag:delete"],
        location_label="Region", custom_disk=False)

    def _client(self) -> httpx.Client:
        return _rest.client(BASE_URL, {"Authorization": f"Bearer {self.values['token']}"})

    @staticmethod
    def _call(c: httpx.Client, method: str, path: str, **kw: Any) -> Any:
        return _rest.call(c, method, path, message=_message, **kw)

    def _pages(self, c: httpx.Client, path: str, key: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            body = self._call(c, "GET", path, params={**(params or {}), "per_page": PAGE_SIZE, "page": page}) or {}
            out.extend(body.get(key) or [])
            if not ((body.get("links") or {}).get("pages") or {}).get("next"):
                return out
            page += 1

    # ------------------------------------------------------------ catalogs

    def validate(self) -> Validation:
        try:
            with self._client() as c:
                account = (self._call(c, "GET", "/account") or {}).get("account") or {}
        except ProviderError as e:
            return Validation(ok=False, identity=None, detail=str(e), code=e.code)
        team = (account.get("team") or {}).get("name")
        identity = f"{account.get('email')} (team {team})" if team else str(account.get("email"))
        warnings = ["Write scope cannot be checked without creating a resource; launching fails with the DigitalOcean message if the token is read-only."]
        if account.get("status") != "active":
            warnings.append(f"DigitalOcean reports the account status as '{account.get('status')}': {account.get('status_message') or 'no message'}")
        if account.get("email_verified") is False:
            warnings.append("The account email is not verified; DigitalOcean refuses to create droplets until it is.")
        return Validation(ok=True, identity=identity, detail=f"Token accepted. Droplet limit {account.get('droplet_limit')}.", warnings=warnings)

    def regions(self) -> list[Region]:
        with self._client() as c:
            items = self._pages(c, "/regions", "regions")
        return [Region(id=r["slug"], name=r["name"]) for r in items if r.get("available")]

    def machine_types(self, region: str) -> list[MachineType]:
        with self._client() as c:
            items = self._pages(c, "/sizes", "sizes")
        out = []
        for s in items:
            if not s.get("available") or region not in (s.get("regions") or []):
                continue
            gpu = s.get("gpu_info") or {}
            note = f"{gpu['count']}x {gpu['model']}" if gpu.get("count") else ""
            out.append(MachineType(
                id=s["slug"], name=s["slug"], vcpus=s["vcpus"], memory_gb=round(s["memory"] / 1024, 3),
                price_hourly=s.get("price_hourly"), currency="USD", arch="x86_64",
                description=", ".join(x for x in (s.get("description"), note) if x), disk_gb=s["disk"]))
        return sorted(out, key=lambda t: (t.price_hourly is None, t.price_hourly or 0, t.id))

    def images(self, region: str) -> list[Image]:
        with self._client() as c:
            items = self._pages(c, "/images", "images", {"type": "distribution"})
        out = []
        for i in items:
            version = UBUNTU.get(i.get("slug") or "")
            if not version or i.get("distribution") != "Ubuntu" or i.get("status") != "available":
                continue
            if i.get("regions") and region not in i["regions"]:
                continue
            out.append(Image(id=i["slug"], name=f"Ubuntu {version} LTS", description=i.get("name") or "", os="ubuntu",
                             version=version, default=i["slug"] == DEFAULT_IMAGE, min_disk_gb=i.get("min_disk_size")))
        return sorted(out, key=lambda i: i.version, reverse=True)

    def ssh_user(self, image: str | None) -> str:
        return "root"

    # ------------------------------------------------------------ instances

    def list_instances(self, region: str | None = None, managed_only: bool = False) -> list[Instance]:
        params = {"tag_name": _encode_tag(*MANAGED_TAG)} if managed_only else {}
        with self._client() as c:
            droplets = self._pages(c, "/droplets", "droplets", params)
        if region and region != "*":
            droplets = [d for d in droplets if (d.get("region") or {}).get("slug") == region]
        return [_instance(d) for d in droplets]

    def get_instance(self, region: str, instance_id: str) -> Instance:
        with self._client() as c:
            d = (self._call(c, "GET", f"/droplets/{_numeric(instance_id)}") or {}).get("droplet") or {}
        inst = _instance(d)
        if region and region != "*" and inst.region != region:
            raise ProviderError(f"droplet {instance_id} is in region {inst.region}, not {region}", "not_found")
        return inst

    # ------------------------------------------------------------ launch

    def _ensure_key(self, c: httpx.Client, name: str, public_key: str) -> tuple[int, bool]:
        """(key id, created by this call). Reuses the account key that already holds this public key."""
        try:
            key = (self._call(c, "POST", "/account/keys", json={"name": name, "public_key": public_key.strip()}) or {}).get("ssh_key") or {}
            return key["id"], True
        except ProviderError as e:
            if e.code != "invalid" or "already" not in str(e).lower():
                raise
            try:
                key = (self._call(c, "GET", f"/account/keys/{_fingerprint(public_key)}") or {}).get("ssh_key") or {}
            except ProviderError as lookup:
                if lookup.code != "not_found":
                    raise
                raise e from None
            return key["id"], False

    @staticmethod
    def _rules(spec: LaunchSpec) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        everywhere = {"addresses": ["0.0.0.0/0", "::/0"]}
        inbound = [{"protocol": "tcp", "ports": str(p), "sources": {"addresses": [spec.allowed_cidr]}} for p in [22, *spec.extra_ports]]
        outbound = [{"protocol": proto, "ports": "0", "destinations": everywhere} for proto in ("tcp", "udp", "icmp")]
        return inbound, outbound

    def launch(self, spec: LaunchSpec) -> Instance:
        uid = f"{_slug(spec.name)}-{secrets.token_hex(3)}"
        fw_name, key_name = f"{FW_PREFIX}{uid}", f"{KEY_PREFIX}{uid}"
        labels = {MANAGED_TAG[0]: MANAGED_TAG[1], **{k: v for k, v in spec.tags.items() if k != MANAGED_TAG[0]}}
        tags = [_encode_tag(k, v) for k, v in labels.items()] + [fw_name]
        inbound, outbound = self._rules(spec)
        made: list[tuple[str, str]] = []  # (kind, identifier) created by this launch, for rollback
        with self._client() as c:
            key_id, key_created = self._ensure_key(c, key_name, spec.ssh_public_key)
            if key_created:
                made.append(("ssh key", str(key_id)))
            try:
                self._call(c, "POST", "/tags", json={"name": fw_name})
                made.append(("tag", fw_name))
                fw = (self._call(c, "POST", "/firewalls", json={
                    "name": fw_name, "inbound_rules": inbound, "outbound_rules": outbound, "tags": [fw_name]}) or {}).get("firewall") or {}
                made.append(("firewall", fw["id"]))
                body = {"name": spec.name, "region": spec.region, "size": spec.machine_type, "image": spec.image or DEFAULT_IMAGE,
                        "ssh_keys": [key_id], "tags": tags}
                droplet = (self._call(c, "POST", "/droplets", json=body) or {}).get("droplet") or {}
            except ProviderError as e:
                left = self._remove(c, reversed(made))
                note = "; rolled back what this launch had created" if not left else f"; could not remove: {'; '.join(left)}"
                raise ProviderError(f"{e}{note}", e.code) from e
        inst = _instance(droplet)
        inst.state = "pending"
        return inst

    # ------------------------------------------------------------ power

    def _power(self, instance_id: str, action: str) -> None:
        with self._client() as c:
            self._call(c, "POST", f"/droplets/{_numeric(instance_id)}/actions", json={"type": action})

    def start(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "power_on")

    def stop(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "power_off")

    def reboot(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "reboot")

    # ------------------------------------------------------------ terminate

    def _remove(self, c: httpx.Client, resources: Any) -> list[str]:
        """Delete (kind, identifier) pairs; a resource that is already gone counts as removed. Returns the failures."""
        left: list[str] = []
        for kind, ident in resources:
            path = {"firewall": f"/firewalls/{ident}", "tag": f"/tags/{ident}", "ssh key": f"/account/keys/{ident}"}[kind]
            try:
                self._call(c, "DELETE", path)
            except ProviderError as e:
                if e.code != "not_found":
                    left.append(f"{kind} {ident} ({e})")
        return left

    def terminate(self, region: str, instance_id: str) -> None:
        did = _numeric(instance_id)
        with self._client() as c:
            droplet = (self._call(c, "GET", f"/droplets/{did}") or {}).get("droplet") or {}
            self._call(c, "DELETE", f"/droplets/{did}")
            left: list[str] = []
            for tag in [t for t in droplet.get("tags") or [] if t.startswith(FW_PREFIX)]:
                resources: list[tuple[str, str]] = []
                shared = [d for d in (self._call(c, "GET", "/droplets", params={"tag_name": tag, "per_page": 2}) or {}).get("droplets") or []
                          if str(d["id"]) != did]
                if shared:
                    left.append(f"firewall {tag} and its tag (still used by droplet {shared[0]['id']})")
                else:
                    resources += [("firewall", fw["id"]) for fw in self._pages(c, "/firewalls", "firewalls") if fw.get("name") == tag]
                    resources.append(("tag", tag))
                key_name = KEY_PREFIX + tag[len(FW_PREFIX):]
                resources += [("ssh key", str(k["id"])) for k in self._pages(c, "/account/keys", "ssh_keys") if k.get("name") == key_name]
                left += self._remove(c, resources)
        if left:
            raise ProviderError(f"droplet {did} was deleted but these resources remain and need manual cleanup: {'; '.join(left)}", "api")


PROVIDER = DigitalOceanProvider
