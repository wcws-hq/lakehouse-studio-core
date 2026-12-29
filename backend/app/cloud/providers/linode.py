# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Akamai Linode provider (API v4, https://techdocs.akamai.com/linode-api/reference/api).

Linode is a single global API: instance ids are account-wide, so every operation that takes a region ignores it for
addressing, and `list_instances(None)` behaves like `list_instances("*")` (there is no configured default region).
`/linode/types` does not say which type is orderable in which region; the region only changes the price
(`region_prices`), and a type that is not offered in the chosen region is rejected by the API at launch with its own message.

Per instance we create one firewall (`lakehouse-<name>`, inbound DROP except SSH and the requested ports from the
allowed CIDR, outbound ACCEPT) and attach it with `firewall_id`. Terminate deletes the instance and then that firewall.
"""
import ipaddress
import re
import secrets
import string
from typing import Any

from app.cloud.providers import _rest
from app.cloud.providers.base import (
    MANAGED_TAG, Image, Instance, LaunchSpec, MachineType, Provider, ProviderError, ProviderInfo, FieldSpec, Region, Validation,
)

BASE_URL = "https://api.linode.com/v4"
PAGE_SIZE = 500  # API maximum
DEFAULT_IMAGE = "linode/ubuntu24.04"
UBUNTU = (("linode/ubuntu24.04", "24.04"), ("linode/ubuntu22.04", "22.04"))
FIREWALL_PREFIX = "lakehouse-"
FIREWALL_LABEL_MAX = 32  # Linode firewall label limit
LABEL_RE = re.compile(r"^[a-zA-Z]((?!--|__|\.\.)[a-zA-Z0-9\-_.])+$")  # instance label pattern from the API reference
_STATES = {
    "running": "running", "provisioning": "pending", "booting": "pending", "rebooting": "pending", "rebuilding": "pending",
    "migrating": "pending", "cloning": "pending", "restoring": "pending", "shutting_down": "stopping", "offline": "stopped",
    "stopped": "stopped", "deleting": "terminating",
}  # busy and billing_suspension have no honest equivalent and map to "unknown"
_TAG_RE = re.compile(r"^([^:=]+)[:=](.*)$")
_PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def _message(body: Any) -> str | None:
    """Linode errors: {"errors": [{"field": "root_pass", "reason": "..."}]}."""
    if not isinstance(body, dict):
        return None
    errors = body.get("errors")
    if isinstance(errors, list):
        parts = []
        for e in errors:
            if isinstance(e, dict) and e.get("reason"):
                parts.append(f"{e['field']}: {e['reason']}" if e.get("field") else str(e["reason"]))
        if parts:
            return "; ".join(parts)
    return body["error"] if isinstance(body.get("error"), str) else None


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


def _iso(ts: str | None) -> str | None:
    """Linode timestamps are UTC without a zone suffix."""
    if not ts:
        return None
    return ts if ts.endswith("Z") or re.search(r"[+-]\d\d:\d\d$", ts) else ts + "Z"


def _is_private(addr: str) -> bool:
    """Linode private addresses are RFC 1918 (192.168.128.0/17); everything else in `ipv4` is public."""
    try:
        return any(ipaddress.ip_address(addr) in net for net in _PRIVATE_NETS)
    except ValueError:
        return False


def _hourly(t: dict[str, Any], region: str | None) -> float | None:
    """Hourly USD price of a type; `region_prices` overrides the base price for the regions that have one."""
    for rp in t.get("region_prices") or []:
        if region and rp.get("id") == region and rp.get("hourly") is not None:
            return float(rp["hourly"])
    price = (t.get("price") or {}).get("hourly")
    return float(price) if price is not None else None


def _root_password() -> str:
    """Random per-instance root password. The API requires one when deploying an image; it is sent once, never stored,
    logged or returned (SSH key login is the way in)."""
    groups = (string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#%^*-_=+")
    chars = [secrets.choice(g) for g in groups] + [secrets.choice("".join(groups)) for _ in range(28)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _firewall_label(name: str) -> str:
    label = FIREWALL_PREFIX + name
    if len(label) > FIREWALL_LABEL_MAX:
        label = f"{FIREWALL_PREFIX}{name[:FIREWALL_LABEL_MAX - len(FIREWALL_PREFIX) - 7]}-{secrets.token_hex(3)}"
    return re.sub(r"[^A-Za-z0-9]+$", "", label)


def _scrub(e: ProviderError, secret_values: list[str]) -> str:
    text = str(e)
    for s in secret_values:
        if s:
            text = text.replace(s, "***")
    return text


class LinodeProvider(Provider):
    info = ProviderInfo(
        id="linode",
        label="Akamai Linode",
        service="Linodes",
        kind="vps",
        description="Linode virtual machines on Akamai cloud. Each launched instance gets its own firewall and your SSH key.",
        docs="https://techdocs.akamai.com/linode-api/reference/get-started",
        fields=[FieldSpec(
            key="token", label="Personal access token", type="password", secret=True, required=True,
            help="Create one in Cloud Manager under Profile, API tokens. Scopes: Linodes read/write, Firewalls read/write, "
                 "Images read only, Account read only.")],
        permissions=["linodes:read_write", "firewall:read_write", "images:read_only", "account:read_only"],
        location_label="Region",
        custom_disk=False,
    )

    def _c(self):
        token = str(self.values.get("token") or "").strip()
        if not token:
            raise ProviderError("Personal access token is required", "invalid")
        return _rest.client(BASE_URL, {"Authorization": f"Bearer {token}"})

    def ssh_user(self, image: str | None) -> str:
        return "root"

    # ------------------------------------------------------------------ helpers

    def _get_all(self, c, path: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            body = _rest.call(c, "GET", path, params={"page": page, "page_size": PAGE_SIZE}, message=_message) or {}
            out.extend(body.get("data") or [])
            if page >= int(body.get("pages") or 1):
                return out
            page += 1

    def _instance(self, raw: dict[str, Any], types: dict[str, dict[str, Any]] | None = None) -> Instance:
        specs = raw.get("specs") or {}
        addrs = [a for a in raw.get("ipv4") or [] if isinstance(a, str)]
        region = raw.get("region") or ""
        t = (types or {}).get(raw.get("type") or "")
        return Instance(
            id=str(raw["id"]), name=raw.get("label") or str(raw["id"]), state=_STATES.get(raw.get("status") or "", "unknown"),
            region=region, machine_type=raw.get("type") or "",
            public_ip=next((a for a in addrs if not _is_private(a)), None),
            private_ip=next((a for a in addrs if _is_private(a)), None),
            created_at=_iso(raw.get("created")), tags=_decode_tags(raw.get("tags")),
            disk_gb=int(specs["disk"]) // 1024 if specs.get("disk") is not None else None,
            vcpus=specs.get("vcpus"),
            memory_gb=specs["memory"] / 1024 if specs.get("memory") is not None else None,
            price_hourly=_hourly(t, region) if t else None,
            image=raw.get("image"), ssh_user="root",
        )

    # ------------------------------------------------------------------ catalog

    def validate(self) -> Validation:
        try:
            with self._c() as c:
                me = _rest.call(c, "GET", "/profile", message=_message) or {}
        except ProviderError as e:
            return Validation(ok=False, identity=None, detail=str(e), code=e.code)
        username, email = me.get("username"), me.get("email")
        identity = f"{username} ({email})" if username and email else username or email
        warnings = ["This is a restricted Linode user: it can only manage the resources its grants allow."] if me.get("restricted") else []
        return Validation(ok=True, identity=identity, detail=f"Authenticated as {identity or 'unknown user'} on api.linode.com.", warnings=warnings)

    def regions(self) -> list[Region]:
        with self._c() as c:
            rows = self._get_all(c, "/regions")
        return [Region(id=r["id"], name=r.get("label") or r["id"], location=(r.get("country") or "").upper() or None)
                for r in rows if r.get("status") == "ok"]

    def machine_types(self, region: str) -> list[MachineType]:
        with self._c() as c:
            rows = self._get_all(c, "/linode/types")
        return [self._type(t, region) for t in rows]

    @staticmethod
    def _type(t: dict[str, Any], region: str | None) -> MachineType:
        disk_gb = int(t["disk"]) // 1024 if t.get("disk") is not None else None
        cls = (t.get("class") or "").capitalize()
        return MachineType(
            id=t["id"], name=t.get("label") or t["id"], vcpus=t.get("vcpus") or 0, memory_gb=(t.get("memory") or 0) / 1024,
            price_hourly=_hourly(t, region), description=f"{cls}, {disk_gb} GB disk" if disk_gb else cls, disk_gb=disk_gb,
        )

    def price_hourly(self, region: str, machine_type: str) -> float | None:
        with self._c() as c:
            t = _rest.call(c, "GET", f"/linode/types/{machine_type}", message=_message) or {}
        return _hourly(t, region)

    def images(self, region: str) -> list[Image]:
        with self._c() as c:
            rows = self._get_all(c, "/images")
        by_id = {r["id"]: r for r in rows}
        out: list[Image] = []
        for image_id, version in UBUNTU:
            r = by_id.get(image_id)
            if not r:
                continue
            offered = [x.get("region") for x in r.get("regions") or [] if x.get("status") == "available"]
            if region and r.get("regions") and region not in offered:
                continue
            out.append(Image(id=image_id, name=r.get("label") or f"Ubuntu {version} LTS", description=r.get("description") or "",
                             os="ubuntu", version=version, default=False,
                             min_disk_gb=-(-int(r["size"]) // 1024) if r.get("size") else None))
        if out:
            out[0].default = True
        return out

    # ------------------------------------------------------------------ instances

    def _types_by_id(self, c) -> dict[str, dict[str, Any]]:
        return {t["id"]: t for t in self._get_all(c, "/linode/types")}

    def list_instances(self, region: str | None = None, managed_only: bool = False) -> list[Instance]:
        with self._c() as c:
            rows = self._get_all(c, "/linode/instances")
            types = self._types_by_id(c) if rows else {}
        out = [self._instance(r, types) for r in rows if region in (None, "*") or r.get("region") == region]
        return [i for i in out if i.managed] if managed_only else out

    def get_instance(self, region: str, instance_id: str) -> Instance:
        with self._c() as c:
            raw = _rest.call(c, "GET", f"/linode/instances/{instance_id}", message=_message) or {}
            t = _rest.call(c, "GET", f"/linode/types/{raw['type']}", message=_message) if raw.get("type") else None
        return self._instance(raw, {raw["type"]: t} if t else None)

    def launch(self, spec: LaunchSpec) -> Instance:
        if not LABEL_RE.match(spec.name) or len(spec.name) > 64:
            raise ProviderError("Linode labels must be 3-64 characters, start with a letter, use only letters, digits, '-', '_' and '.', "
                                "and never repeat '-', '_' or '.' twice in a row", "invalid")
        try:
            net = ipaddress.ip_network(spec.allowed_cidr.strip(), strict=False)
        except ValueError as e:
            raise ProviderError(f"allowed source range is not a valid CIDR: {e}", "invalid") from e
        if net.version != 4:
            raise ProviderError("allowed source range must be an IPv4 address or CIDR", "invalid")
        ports = [22, *sorted({p for p in spec.extra_ports if p != 22})]
        password = _root_password()
        token = str(self.values.get("token") or "")
        with self._c() as c:
            # https://techdocs.akamai.com/linode-api/reference/post-add-firewall
            fw_label = _firewall_label(spec.name)
            fw = _rest.call(c, "POST", "/networking/firewalls", message=_message, json={
                "label": fw_label,
                "rules": {
                    "inbound": [{"label": f"allow-tcp-{p}", "action": "ACCEPT", "protocol": "TCP", "ports": str(p),
                                 "addresses": {"ipv4": [str(net)]}} for p in ports],
                    "inbound_policy": "DROP", "outbound_policy": "ACCEPT",
                },
                "tags": [f"{MANAGED_TAG[0]}:{MANAGED_TAG[1]}"],
            }) or {}
            try:
                # https://techdocs.akamai.com/linode-api/reference/post-linode-instance
                raw = _rest.call(c, "POST", "/linode/instances", message=_message, json={
                    "label": spec.name, "region": spec.region, "type": spec.machine_type, "image": spec.image or DEFAULT_IMAGE,
                    "authorized_keys": [spec.ssh_public_key.strip()], "root_pass": password,
                    "tags": _encode_tags(spec.tags), "booted": True, "firewall_id": fw["id"],
                }) or {}
            except ProviderError as e:
                reason = _scrub(e, [password, token])
                if e.code == "network":
                    raise ProviderError(f"{reason}. The outcome of the create request is unknown, so firewall {fw_label} (id {fw['id']}) "
                                        "was left in place; check the Linodes list before retrying.", e.code) from None
                try:
                    _rest.call(c, "DELETE", f"/networking/firewalls/{fw['id']}", message=_message)
                except ProviderError as cleanup:
                    raise ProviderError(f"{reason}. The firewall {fw_label} (id {fw['id']}) created for it could not be removed: "
                                        f"{_scrub(cleanup, [password, token])}", e.code) from None
                raise ProviderError(reason, e.code) from None
        return self._instance(raw)

    def _power(self, instance_id: str, action: str) -> None:
        with self._c() as c:
            _rest.call(c, "POST", f"/linode/instances/{instance_id}/{action}", message=_message, json={})

    def start(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "boot")

    def stop(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "shutdown")

    def reboot(self, region: str, instance_id: str) -> None:
        self._power(instance_id, "reboot")

    def terminate(self, region: str, instance_id: str) -> None:
        with self._c() as c:
            attached = self._get_all(c, f"/linode/instances/{instance_id}/firewalls")
            ours = [f for f in attached if self._ours(f, instance_id)]
            _rest.call(c, "DELETE", f"/linode/instances/{instance_id}", message=_message)
            leftovers: list[str] = []
            code = "api"
            for f in ours:
                try:
                    _rest.call(c, "DELETE", f"/networking/firewalls/{f['id']}", message=_message)
                except ProviderError as e:
                    leftovers.append(f"firewall {f.get('label')} (id {f['id']}): {e}")
                    code = e.code
            if leftovers:
                raise ProviderError(f"Linode {instance_id} was deleted but these resources could not be removed: " + "; ".join(leftovers), code)

    @staticmethod
    def _ours(fw: dict[str, Any], instance_id: str) -> bool:
        """The per-instance firewall this integration created: our label and tag, assigned to this Linode only."""
        entities = fw.get("entities") or []
        return ((fw.get("label") or "").startswith(FIREWALL_PREFIX) and f"{MANAGED_TAG[0]}:{MANAGED_TAG[1]}" in (fw.get("tags") or [])
                and bool(entities) and all(e.get("type") == "linode" and str(e.get("id")) == str(instance_id) for e in entities))


PROVIDER = LinodeProvider
