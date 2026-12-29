# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Vultr provider (API v2, https://www.vultr.com/api/).

Vultr is a single global API: instance ids are account-wide, so region arguments are only used to filter and to pick plans,
and `list_instances(None)` behaves like `list_instances("*")` (there is no configured default region).

Prices: `/v2/plans` exposes `monthly_cost` (and `hourly_cost` on plans that carry it). When there is no hourly figure the
price is `monthly_cost / 730`, the same 730 hours per month the estimate endpoint uses, so it is an approximation of
Vultr's hourly billing and is never presented as an exact vendor hourly rate.

Per instance we create one firewall group (`lakehouse-<name>`) with rules for tcp 22 and the requested ports from the
allowed CIDR (a Vultr firewall group drops everything that has no rule) and attach it with `firewall_group_id`.
Terminate deletes the instance and then that group. The SSH key is registered once per key on the account and reused.
"""
import hashlib
import ipaddress
import re
import time
from typing import Any

from app.cloud.providers import _rest
from app.cloud.providers.base import (
    MANAGED_TAG, FieldSpec, Image, Instance, LaunchSpec, MachineType, Provider, ProviderError, ProviderInfo, Region, Validation,
)

BASE_URL = "https://api.vultr.com/v2"
PER_PAGE = 500  # API maximum
HOURS_PER_MONTH = 730
GROUP_PREFIX = "lakehouse-"
GROUP_DELETE_RETRY_DELAYS = (2.0, 5.0, 10.0)  # seconds; a group cannot be removed until the deleted instance has left it
UBUNTU = (("24.04", re.compile(r"^Ubuntu 24\.04\b")), ("22.04", re.compile(r"^Ubuntu 22\.04\b")))
PLAN_TYPES = {"vc2": "Cloud Compute", "vhf": "High Frequency", "vdc": "Dedicated Cloud", "vcg": "Cloud GPU", "voc": "Optimized Cloud"}
_TAG_RE = re.compile(r"^([^:=]+)[:=](.*)$")
ACCESS_HINT = "Vultr only accepts API calls from addresses allowed under Account, API, Access control."


def _message(body: Any) -> str | None:
    """Vultr errors: {"error": "Invalid API key.", "status": 401}."""
    return body["error"] if isinstance(body, dict) and isinstance(body.get("error"), str) else None


def _encode_tags(tags: dict[str, str]) -> list[str]:
    merged = {**tags, MANAGED_TAG[0]: MANAGED_TAG[1]}
    return [f"{k}:{v}" for k, v in merged.items()]


def _decode_tags(raw: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for t in raw or []:
        m = _TAG_RE.match(t)
        if m:
            out[m.group(1)] = m.group(2)
        else:
            out[t] = ""
    return out


def _state(raw: dict[str, Any]) -> str:
    """status (active|pending|suspended|resizing) x power_status (running|stopped) x server_status (none|locked|installingbooting|ok)."""
    status, power, server = raw.get("status"), raw.get("power_status"), raw.get("server_status")
    if status in ("pending", "resizing"):
        return "pending"
    if status == "active":
        if power == "stopped":
            return "stopped"
        if power == "running":
            return {"ok": "running", "none": "pending", "installingbooting": "pending"}.get(server or "", "unknown")
    return "unknown"


def _address(value: str | None, unset: tuple[str, ...] = ("", "0.0.0.0")) -> str | None:
    return None if value in unset or value is None else value


def _hourly(plan: dict[str, Any]) -> float | None:
    if isinstance(plan.get("hourly_cost"), (int, float)):
        return float(plan["hourly_cost"])
    if isinstance(plan.get("monthly_cost"), (int, float)):
        return round(float(plan["monthly_cost"]) / HOURS_PER_MONTH, 6)
    return None


def _key_material(line: str) -> str:
    return " ".join(line.split()[:2])


def _hostname(name: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:63] or "lakehouse"


def _scrub(e: ProviderError, secret_values: list[str]) -> str:
    text = str(e)
    for s in secret_values:
        if s:
            text = text.replace(s, "***")
    return text


class VultrProvider(Provider):
    info = ProviderInfo(
        id="vultr",
        label="Vultr",
        service="Cloud Compute",
        kind="vps",
        description="Vultr cloud compute instances. Each launched instance gets its own firewall group and your SSH key.",
        docs="https://www.vultr.com/api/",
        fields=[FieldSpec(
            key="token", label="API key", type="password", secret=True, required=True,
            help="Enable the API under Account, API. Vultr rejects calls from addresses that are not in the API access control "
                 "list, so add the public IP of the machine that runs this server there (or allow all IPv4).")],
        permissions=["Instances: list, create, start, halt, reboot, delete", "Firewall groups and rules: create, delete",
                     "SSH keys: list, create", "Account: read", "Regions, plans, operating systems: read"],
        location_label="Region",
        custom_disk=False,
    )

    def _c(self):
        token = str(self.values.get("token") or "").strip()
        if not token:
            raise ProviderError("API key is required", "invalid")
        return _rest.client(BASE_URL, {"Authorization": f"Bearer {token}"})

    def ssh_user(self, image: str | None) -> str:
        return "root"

    # ------------------------------------------------------------------ helpers

    def _get_all(self, c, path: str, key: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Cursor pagination: follow meta.links.next until it is empty."""
        out: list[dict[str, Any]] = []
        cursor = ""
        while True:
            q = {**(params or {}), "per_page": PER_PAGE, **({"cursor": cursor} if cursor else {})}
            body = _rest.call(c, "GET", path, params=q, message=_message) or {}
            out.extend(body.get(key) or [])
            cursor = ((body.get("meta") or {}).get("links") or {}).get("next") or ""
            if not cursor:
                return out

    def _plans(self, c) -> list[dict[str, Any]]:
        return self._get_all(c, "/plans", "plans", {"type": "all"})

    def _instance(self, raw: dict[str, Any], prices: dict[str, float | None] | None = None) -> Instance:
        # raw may carry default_password (returned once at creation); it is deliberately never copied anywhere.
        return Instance(
            id=str(raw["id"]), name=raw.get("label") or raw.get("hostname") or str(raw["id"]), state=_state(raw),
            region=raw.get("region") or "", machine_type=raw.get("plan") or "",
            public_ip=_address(raw.get("main_ip")), private_ip=_address(raw.get("internal_ip")),
            created_at=raw.get("date_created"), tags=_decode_tags(raw.get("tags")),
            disk_gb=raw.get("disk"), vcpus=raw.get("vcpu_count"),
            memory_gb=raw["ram"] / 1024 if raw.get("ram") is not None else None,
            price_hourly=(prices or {}).get(raw.get("plan") or ""),
            image=str(raw["os_id"]) if raw.get("os_id") else raw.get("os"), ssh_user="root",
        )

    # ------------------------------------------------------------------ catalog

    def validate(self) -> Validation:
        try:
            with self._c() as c:
                body = _rest.call(c, "GET", "/account", message=_message) or {}
        except ProviderError as e:
            hint = f" {ACCESS_HINT}" if e.code == "permission" else ""
            return Validation(ok=False, identity=None, detail=f"{e}.{hint}" if hint else str(e), code=e.code)
        acct = body.get("account") or {}
        email, name = acct.get("email"), acct.get("name")
        identity = f"{email} ({name})" if email and name else email or name
        return Validation(ok=True, identity=identity, detail=f"Authenticated as {identity or 'unknown account'} on api.vultr.com.")

    def regions(self) -> list[Region]:
        with self._c() as c:
            rows = self._get_all(c, "/regions", "regions")
        return [Region(id=r["id"], name=r.get("city") or r["id"],
                       location=", ".join(x for x in (r.get("continent"), r.get("country")) if x) or None) for r in rows]

    def machine_types(self, region: str) -> list[MachineType]:
        with self._c() as c:
            plans = self._plans(c)
        out = []
        for p in plans:
            if region not in (p.get("locations") or []):
                continue
            disk = p.get("disk")
            label = PLAN_TYPES.get(p.get("type") or "", p.get("type") or "")
            out.append(MachineType(
                id=p["id"], name=p["id"], vcpus=p.get("vcpu_count") or 0, memory_gb=(p.get("ram") or 0) / 1024,
                price_hourly=_hourly(p), description=f"{label}, {disk} GB disk" if disk else label, disk_gb=disk))
        return out

    def images(self, region: str) -> list[Image]:
        with self._c() as c:
            rows = self._get_all(c, "/os", "os")
        out: list[Image] = []
        for version, pattern in UBUNTU:
            match = next((o for o in rows if o.get("arch") == "x64" and pattern.match(o.get("name") or "")), None)
            if match:
                out.append(Image(id=str(match["id"]), name=match["name"], os="ubuntu", version=version))
        if out:
            out[0].default = True
        return out

    # ------------------------------------------------------------------ instances

    def list_instances(self, region: str | None = None, managed_only: bool = False) -> list[Instance]:
        with self._c() as c:
            rows = self._get_all(c, "/instances", "instances")
            prices = {p["id"]: _hourly(p) for p in self._plans(c)} if rows else {}
        out = [self._instance(r, prices) for r in rows if region in (None, "*") or r.get("region") == region]
        return [i for i in out if i.managed] if managed_only else out

    def get_instance(self, region: str, instance_id: str) -> Instance:
        with self._c() as c:
            raw = (_rest.call(c, "GET", f"/instances/{instance_id}", message=_message) or {}).get("instance") or {}
            prices = {p["id"]: _hourly(p) for p in self._plans(c)} if raw else {}
        if not raw:
            raise ProviderError(f"api.vultr.com returned no instance for {instance_id}", "not_found")
        return self._instance(raw, prices)

    def _ssh_key_id(self, c, public_key: str) -> str:
        """Reuse the account's SSH key entry with the same key material, else register it."""
        material = _key_material(public_key)
        for k in self._get_all(c, "/ssh-keys", "ssh_keys"):
            if _key_material(k.get("ssh_key") or "") == material:
                return k["id"]
        name = GROUP_PREFIX + hashlib.sha256(material.encode()).hexdigest()[:12]
        body = _rest.call(c, "POST", "/ssh-keys", message=_message, json={"name": name, "ssh_key": public_key.strip()}) or {}
        return body["ssh_key"]["id"]

    def _os_id(self, c, image: str | None) -> int:
        if image:
            if not image.isdigit():
                raise ProviderError(f"image must be a Vultr operating system id (a number), got {image!r}", "invalid")
            return int(image)
        rows = self._get_all(c, "/os", "os")
        for version, pattern in UBUNTU:
            match = next((o for o in rows if o.get("arch") == "x64" and pattern.match(o.get("name") or "")), None)
            if match:
                return int(match["id"])
        raise ProviderError("no Ubuntu 24.04 or 22.04 x64 image is offered by Vultr", "not_found")

    def launch(self, spec: LaunchSpec) -> Instance:
        try:
            net = ipaddress.ip_network(spec.allowed_cidr.strip(), strict=False)
        except ValueError as e:
            raise ProviderError(f"allowed source range is not a valid CIDR: {e}", "invalid") from e
        if net.version != 4:
            raise ProviderError("allowed source range must be an IPv4 address or CIDR", "invalid")
        ports = [22, *sorted({p for p in spec.extra_ports if p != 22})]
        token = str(self.values.get("token") or "")
        with self._c() as c:
            os_id = self._os_id(c, spec.image)
            key_id = self._ssh_key_id(c, spec.ssh_public_key)
            group_name = GROUP_PREFIX + spec.name
            group = ((_rest.call(c, "POST", "/firewalls", message=_message, json={"description": group_name}) or {})
                     .get("firewall_group") or {})
            gid = group.get("id")
            if not gid:
                raise ProviderError("Vultr created a firewall group but returned no id for it", "api")
            try:
                for p in ports:
                    _rest.call(c, "POST", f"/firewalls/{gid}/rules", message=_message, json={
                        "ip_type": "v4", "protocol": "tcp", "subnet": str(net.network_address), "subnet_size": net.prefixlen,
                        "port": str(p), "notes": f"lakehouse tcp {p}"})
                raw = ((_rest.call(c, "POST", "/instances", message=_message, json={
                    "region": spec.region, "plan": spec.machine_type, "label": spec.name, "hostname": _hostname(spec.name),
                    "os_id": os_id, "sshkey_id": [key_id], "tags": _encode_tags(spec.tags), "firewall_group_id": gid,
                    "backups": "disabled",
                }) or {}).get("instance")) or {}
            except ProviderError as e:
                reason = _scrub(e, [token])
                if e.code == "network":
                    raise ProviderError(f"{reason}. The outcome of the request is unknown, so firewall group {group_name} (id {gid}) "
                                        "was left in place; check the instances list before retrying.", e.code) from None
                try:
                    _rest.call(c, "DELETE", f"/firewalls/{gid}", message=_message)
                except ProviderError as cleanup:
                    raise ProviderError(f"{reason}. The firewall group {group_name} (id {gid}) created for it could not be removed: "
                                        f"{_scrub(cleanup, [token])}", e.code) from None
                raise ProviderError(reason, e.code) from None
        return self._instance(raw)

    def _power(self, instance_id: str, action: str) -> None:
        with self._c() as c:
            _rest.call(c, "POST", f"/instances/{instance_id}/{action}", message=_message)

    def start(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "start")

    def stop(self, region: str, instance_id: str) -> None:
        """Vultr's `halt` is a power-off, not a guest-initiated shutdown."""
        self._power(instance_id, "halt")

    def reboot(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "reboot")

    def terminate(self, region: str, instance_id: str) -> None:
        with self._c() as c:
            raw = (_rest.call(c, "GET", f"/instances/{instance_id}", message=_message) or {}).get("instance") or {}
            gid = raw.get("firewall_group_id") or ""
            ours = False
            if gid:
                group = (_rest.call(c, "GET", f"/firewalls/{gid}", message=_message) or {}).get("firewall_group") or {}
                ours = (group.get("description") or "").startswith(GROUP_PREFIX) and int(group.get("instance_count") or 0) <= 1
            _rest.call(c, "DELETE", f"/instances/{instance_id}", message=_message)
            if ours:
                self._delete_group(c, instance_id, gid)

    def _delete_group(self, c, instance_id: str, gid: str) -> None:
        delays = iter(GROUP_DELETE_RETRY_DELAYS)
        while True:
            try:
                _rest.call(c, "DELETE", f"/firewalls/{gid}", message=_message)
                return
            except ProviderError as e:
                if e.code == "not_found":
                    return
                delay = next(delays, None)
                if delay is None or e.code in ("auth", "permission", "network"):
                    raise ProviderError(f"Instance {instance_id} was deleted but its firewall group (id {gid}) could not be removed: {e}", e.code) from None
                time.sleep(delay)


PROVIDER = VultrProvider
