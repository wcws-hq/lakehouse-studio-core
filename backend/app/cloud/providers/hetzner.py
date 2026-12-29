# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Hetzner Cloud servers through the public REST API (https://docs.hetzner.cloud/).

Design notes
- The API is global per project (one token = one project). Servers list has no location filter, so
  `list_instances(location)` filters client-side on `server.location.name`; `None` and "*" both mean every location.
- Launch creates, in this order: an SSH key record (or reuses the one already holding the same public key), a firewall
  and the server, which gets the firewall attached at creation (`firewalls`) so it never boots unfiltered. Firewall,
  key and server carry the label `lh-instance=<name>-<id>` that terminate uses to find what this launch created. A
  failed launch deletes what it created. Terminate deletes the server, waits for the deletion action (a firewall that
  is still applied cannot be deleted), then removes the labelled firewall and key and names anything it could not.
- Hetzner firewalls only restrict a direction once a rule exists for it, so the firewall carries inbound rules only
  (tcp 22 plus spec.extra_ports from spec.allowed_cidr); outbound stays unrestricted.
- stop() is the `poweroff` action (hard, like pulling the plug). A powered off server is still billed by Hetzner.
  reboot() is the soft `reboot` action (ACPI).
- Prices are `price_hourly.net`: the list price without VAT, comparable to other providers. They are in the project
  owner's currency (GET /pricing reports it), which is set on every MachineType.
- The root disk is fixed by the server type, so spec.disk_gb is ignored (`custom_disk=False`).
- Images: only x86 system images are listed; the `ubuntu-24.04` / `ubuntu-22.04` names resolve to the matching
  architecture for arm server types at create time.
"""
import base64
import hashlib
import re
import secrets
import time
from typing import Any

import httpx

from app.cloud.providers import _rest
from app.cloud.providers.base import (
    MANAGED_TAG, FieldSpec, Image, Instance, LaunchSpec, MachineType, Provider, ProviderError, ProviderInfo, Region,
    Validation,
)

BASE_URL = "https://api.hetzner.cloud/v1"
PAGE_SIZE = 50
LABEL = "lh-instance"
FW_PREFIX = "lh-fw-"
KEY_PREFIX = "lh-key-"
DEFAULT_IMAGE = "ubuntu-24.04"
UBUNTU = {"ubuntu-24.04": "24.04", "ubuntu-22.04": "22.04"}
STATES = {"initializing": "pending", "starting": "pending", "migrating": "pending", "rebuilding": "pending",
          "running": "running", "stopping": "stopping", "off": "stopped", "deleting": "terminating"}
ARCH = {"x86": "x86_64", "arm": "aarch64"}
ACTION_TIMEOUT = 90.0
ACTION_POLL = 2.0


def _message(body: Any) -> str | None:
    """Hetzner error body: {"error": {"code": "unauthorized", "message": "...", "details": ...}}."""
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict) or not err.get("message"):
        return None
    return f"{err['message']} ({err['code']})" if err.get("code") else str(err["message"])


def _fingerprint(public_key: str) -> str:
    """MD5 fingerprint in the colon form Hetzner reports for SSH keys."""
    parts = public_key.split()
    if len(parts) < 2:
        raise ProviderError("the SSH public key is not an OpenSSH public key line", "invalid")
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except ValueError as e:
        raise ProviderError(f"the SSH public key is not valid base64: {e}", "invalid") from e
    digest = hashlib.md5(blob).hexdigest()  # noqa: S324 - the fingerprint format is defined by Hetzner
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "host"


def _numeric(instance_id: str) -> str:
    if not str(instance_id).isdigit():
        raise ProviderError(f"'{instance_id}' is not a server id", "invalid")
    return str(instance_id)


def _price(server_type: dict[str, Any], location: str) -> float | None:
    for p in server_type.get("prices") or []:
        if p.get("location") == location:
            return float(p["price_hourly"]["net"])
    return None


def _instance(s: dict[str, Any]) -> Instance:
    st = s.get("server_type") or {}
    location = (s.get("location") or {}).get("name", "")
    net = s.get("public_net") or {}
    private = s.get("private_net") or []
    return Instance(
        id=str(s["id"]), name=s["name"], state=STATES.get(s.get("status", ""), "unknown"), region=location,
        machine_type=st.get("name", ""), public_ip=(net.get("ipv4") or {}).get("ip"),
        private_ip=private[0]["ip"] if private else None, created_at=s.get("created"), tags=dict(s.get("labels") or {}),
        disk_gb=int(s.get("primary_disk_size") or st.get("disk") or 0) or None, vcpus=st.get("cores"),
        memory_gb=st.get("memory"), price_hourly=_price(st, location), image=(s.get("image") or {}).get("name"), ssh_user="root")


class HetznerProvider(Provider):
    info = ProviderInfo(
        id="hetzner", label="Hetzner Cloud", service="Cloud servers", kind="vps",
        description="Launch and manage Hetzner Cloud servers with a project API token. Each launch gets its own firewall.",
        docs="https://docs.hetzner.cloud/",
        fields=[FieldSpec(
            key="token", label="Project API token", type="password", required=True, secret=True,
            help="Create it in the Hetzner Cloud console under Security > API tokens with Read & Write permission. A token belongs to one project.")],
        permissions=["Read & Write project API token covering servers, SSH keys, firewalls, images, server types, locations and actions"],
        location_label="Location", custom_disk=False)

    def _client(self) -> httpx.Client:
        return _rest.client(BASE_URL, {"Authorization": f"Bearer {self.values['token']}"})

    @staticmethod
    def _call(c: httpx.Client, method: str, path: str, **kw: Any) -> Any:
        return _rest.call(c, method, path, message=_message, **kw)

    def _pages(self, c: httpx.Client, path: str, key: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page: int | None = 1
        while page:
            body = self._call(c, "GET", path, params={**(params or {}), "per_page": PAGE_SIZE, "page": page}) or {}
            out.extend(body.get(key) or [])
            page = ((body.get("meta") or {}).get("pagination") or {}).get("next_page")
        return out

    # ------------------------------------------------------------ catalogs

    def validate(self) -> Validation:
        try:
            with self._client() as c:
                self._call(c, "GET", "/servers", params={"per_page": 1})
        except ProviderError as e:
            return Validation(ok=False, identity=None, detail=str(e), code=e.code)
        return Validation(
            ok=True, identity="Hetzner Cloud project (token accepted)",
            detail="Token accepted: the servers list is readable. Hetzner has no endpoint that names the project.",
            warnings=["Write permission cannot be checked without creating a resource; launching fails with the Hetzner message if the token is read-only."])

    def regions(self) -> list[Region]:
        with self._client() as c:
            items = self._pages(c, "/locations", "locations")
        return [Region(id=loc["name"], name=f"{loc['city']}, {loc['country']}", location=loc.get("network_zone")) for loc in items]

    def _currency(self, c: httpx.Client) -> str:
        return ((self._call(c, "GET", "/pricing") or {}).get("pricing") or {}).get("currency") or "EUR"

    def machine_types(self, region: str) -> list[MachineType]:
        with self._client() as c:
            items = self._pages(c, "/server_types", "server_types")
            currency = self._currency(c)
        out = []
        for t in items:
            if t.get("deprecated") or t.get("deprecation"):
                continue
            here = next((loc for loc in t.get("locations") or [] if loc.get("name") == region), None)
            if not here or not here.get("available") or here.get("deprecation"):
                continue
            out.append(MachineType(
                id=t["name"], name=t["name"], vcpus=t["cores"], memory_gb=t["memory"], price_hourly=_price(t, region),
                currency=currency, arch=ARCH.get(t.get("architecture", ""), t.get("architecture", "")),
                description=f"{t.get('description', t['name'])} ({t.get('cpu_type', 'shared')} CPU)", disk_gb=int(t["disk"])))
        return sorted(out, key=lambda t: (t.price_hourly is None, t.price_hourly or 0, t.id))

    def images(self, region: str) -> list[Image]:
        with self._client() as c:
            items = self._pages(c, "/images", "images", {"type": "system", "os_flavor": "ubuntu", "architecture": "x86", "status": "available"})
        out = [Image(id=i["name"], name=f"Ubuntu {UBUNTU[i['name']]} LTS", description=i.get("description") or "", os="ubuntu",
                     version=UBUNTU[i["name"]], default=i["name"] == DEFAULT_IMAGE, min_disk_gb=int(i["disk_size"]) if i.get("disk_size") else None)
               for i in items if i.get("name") in UBUNTU and not i.get("deprecated")]
        return sorted(out, key=lambda i: i.version, reverse=True)

    def ssh_user(self, image: str | None) -> str:
        return "root"

    # ------------------------------------------------------------ instances

    def list_instances(self, region: str | None = None, managed_only: bool = False) -> list[Instance]:
        params = {"label_selector": f"{MANAGED_TAG[0]}={MANAGED_TAG[1]}"} if managed_only else {}
        with self._client() as c:
            servers = self._pages(c, "/servers", "servers", params)
        if region and region != "*":
            servers = [s for s in servers if (s.get("location") or {}).get("name") == region]
        return [_instance(s) for s in servers]

    def get_instance(self, region: str, instance_id: str) -> Instance:
        with self._client() as c:
            s = (self._call(c, "GET", f"/servers/{_numeric(instance_id)}") or {}).get("server") or {}
        inst = _instance(s)
        if region and region != "*" and inst.region != region:
            raise ProviderError(f"server {instance_id} is in location {inst.region}, not {region}", "not_found")
        return inst

    # ------------------------------------------------------------ launch

    def _ensure_key(self, c: httpx.Client, name: str, public_key: str, labels: dict[str, str]) -> tuple[dict[str, Any], bool]:
        """(key record, created by this call). Reuses the project key that already holds this public key."""
        try:
            key = (self._call(c, "POST", "/ssh_keys", json={"name": name, "public_key": public_key.strip(), "labels": labels}) or {}).get("ssh_key") or {}
            return key, True
        except ProviderError as e:
            if "uniqueness_error" not in str(e):
                raise
            found = (self._call(c, "GET", "/ssh_keys", params={"fingerprint": _fingerprint(public_key)}) or {}).get("ssh_keys") or []
            if not found:
                raise e from None
            return found[0], False

    def launch(self, spec: LaunchSpec) -> Instance:
        uid = f"{_slug(spec.name)}-{secrets.token_hex(3)}"
        labels = {MANAGED_TAG[0]: MANAGED_TAG[1], **{k: v for k, v in spec.tags.items() if k != MANAGED_TAG[0]}, LABEL: uid}
        owned = {MANAGED_TAG[0]: MANAGED_TAG[1], LABEL: uid}
        rules = [{"direction": "in", "protocol": "tcp", "port": str(p), "source_ips": [spec.allowed_cidr]} for p in [22, *spec.extra_ports]]
        made: list[tuple[str, int]] = []
        with self._client() as c:
            key, key_created = self._ensure_key(c, f"{KEY_PREFIX}{uid}", spec.ssh_public_key, owned)
            if key_created:
                made.append(("ssh_keys", key["id"]))
            try:
                fw = (self._call(c, "POST", "/firewalls", json={"name": f"{FW_PREFIX}{uid}", "labels": owned, "rules": rules}) or {}).get("firewall") or {}
                made.append(("firewalls", fw["id"]))
                body = {"name": spec.name, "server_type": spec.machine_type, "image": spec.image or DEFAULT_IMAGE, "location": spec.region,
                        "ssh_keys": [key["name"]], "firewalls": [{"firewall": fw["id"]}], "labels": labels,
                        "start_after_create": True, "public_net": {"enable_ipv4": True, "enable_ipv6": True}}
                server = (self._call(c, "POST", "/servers", json=body) or {}).get("server") or {}
            except ProviderError as e:
                left = self._remove(c, reversed(made))
                note = "; rolled back what this launch had created" if not left else f"; could not remove: {'; '.join(left)}"
                raise ProviderError(f"{e}{note}", e.code) from e
        inst = _instance(server)
        inst.state = "pending"
        return inst

    # ------------------------------------------------------------ power

    def _power(self, instance_id: str, action: str) -> None:
        with self._client() as c:
            self._call(c, "POST", f"/servers/{_numeric(instance_id)}/actions/{action}")

    def start(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "poweron")

    def stop(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "poweroff")

    def reboot(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "reboot")

    # ------------------------------------------------------------ terminate

    def _remove(self, c: httpx.Client, resources: Any) -> list[str]:
        """Delete (collection, id) pairs; a resource that is already gone counts as removed. Returns the failures."""
        left: list[str] = []
        for collection, ident in resources:
            try:
                self._call(c, "DELETE", f"/{collection}/{ident}")
            except ProviderError as e:
                if e.code != "not_found":
                    left.append(f"{collection.removesuffix('s').replace('_', ' ')} {ident} ({e})")
        return left

    def _await_action(self, c: httpx.Client, action_id: int) -> tuple[str, str]:
        """('success' | 'error' | 'timeout', detail)."""
        deadline = time.monotonic() + ACTION_TIMEOUT
        while True:
            action = (self._call(c, "GET", f"/actions/{action_id}") or {}).get("action") or {}
            if action.get("status") == "success":
                return "success", ""
            if action.get("status") == "error":
                err = action.get("error") or {}
                return "error", f"{err.get('message', 'unknown error')} ({err.get('code', 'no code')})"
            if time.monotonic() >= deadline:
                return "timeout", f"still running after {ACTION_TIMEOUT:g} seconds"
            time.sleep(ACTION_POLL)

    def terminate(self, region: str, instance_id: str) -> None:
        sid = _numeric(instance_id)
        with self._client() as c:
            server = (self._call(c, "GET", f"/servers/{sid}") or {}).get("server") or {}
            action = (self._call(c, "DELETE", f"/servers/{sid}") or {}).get("action") or {}
            uid = (server.get("labels") or {}).get(LABEL)
            if not uid:
                return
            status, detail = self._await_action(c, action["id"]) if action.get("id") else ("success", "")
            if status == "error":
                raise ProviderError(f"server {sid} was not deleted: {detail}", "api")
            selector = {"label_selector": f"{LABEL}={uid}"}
            resources = [("firewalls", f["id"]) for f in self._pages(c, "/firewalls", "firewalls", selector)]
            resources += [("ssh_keys", k["id"]) for k in self._pages(c, "/ssh_keys", "ssh_keys", selector)]
            left = self._remove(c, resources)
        if left:
            pending = f" The server deletion was {detail}." if status == "timeout" else ""
            raise ProviderError(f"server {sid} was deleted but these resources remain and need manual cleanup: {'; '.join(left)}.{pending}", "api")


PROVIDER = HetznerProvider
