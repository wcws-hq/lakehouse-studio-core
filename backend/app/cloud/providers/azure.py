# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Microsoft Azure virtual machines through the Azure Resource Manager (ARM) REST API.

Design notes
- Transport: ARM REST over httpx, not azure-mgmt-compute/network/resource. The SDK hides api-versions, long-running
  operation polling and request bodies behind models; here every URL, api-version and JSON body is visible in this
  file, which is what the offline request-shape proof (app/cloud/verify/azure_requests.py) asserts. Auth is the OAuth2
  client-credentials grant against login.microsoftonline.com (scope https://management.azure.com/.default).
  The constructor never touches the network; the token is fetched on the first call and kept for the provider's life.
- Instance id = VM name (unique inside the configured resource group), region = the VM's location (eastus, ...).
- Launch creates, in this order: the resource group (tag owner=lakehouse, only when absent), the shared virtual network
  `lakehouse-vnet` with subnet `default` (only when absent; a network that lives in another location gets a
  `-<location>` suffixed sibling, because a NIC must sit in its subnet's region), then per instance a network security
  group `<name>-nsg` (inbound tcp 22 + spec.extra_ports from spec.allowed_cidr; Azure's default DenyAllInBound rule
  blocks everything else), a Standard static public IP `<name>-ip`, a NIC `<name>-nic` and the VM. Network PUTs are
  long-running operations whose dependants need `provisioningState: Succeeded`, so they are polled; the VM PUT is not:
  launch returns the moment ARM accepted it (state pending). A rejected launch removes the NSG/IP/NIC it created.
  The OS disk is the managed disk `<name>-osdisk` (StandardSSD_LRS, accepted by every VM size) with deleteOption
  Delete, and the NIC is attached with deleteOption Delete, so deleting the VM removes both.
- stop() is `deallocate`, not `powerOff`: a powered-off Azure VM keeps its compute allocation and is still billed,
  a deallocated one is not. Disk and the static public IP are billed in both states, and the IP address survives.
- Terminate deletes the VM and waits for it to disappear for at most SYNC_BUDGET (90 s) in total, so the HTTP request that
  called it never hangs on a slow Azure delete. Inside that budget it also waits for the NIC and OS disk to cascade away,
  then deletes the public IP and NSG (only when they carry owner=lakehouse); a failure inside the budget is raised naming
  what is left. When the budget runs out first (VM still `Deleting`, leftovers still draining) terminate returns normally,
  the instance reads `terminating`, and a daemon thread waits for the VM to be gone and finishes the cleanup. The NSG,
  public IP and NIC of every launch are tagged owner=lakehouse + lakehouse:instance=<vm>: a listing sweeps those whose VM
  no longer exists (the process died before the thread finished), except names this process is launching or cleaning up
  right now, so it assumes one Lakehouse deployment per resource group. A leftover the cleanup could not remove is logged
  (secrets redacted) and tagged lakehouse:cleanup-error=<reason>, and the sweep leaves it alone from then on.
- Prices come from the public Azure Retail Prices API (no credentials): Linux pay-as-you-go rows only (no Windows, Spot
  or Low Priority), cached for an hour per location. A failed price lookup leaves prices None, it never fails a listing.
- Arm64 sizes (the `p` sub-feature letter, e.g. Standard_D2ps_v5) are not listed: the offered Ubuntu images are x64.
"""
import logging
import re
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterator
from urllib.parse import quote, urlsplit

import httpx

from app.cloud.providers import _rest
from app.cloud.providers.base import (
    MANAGED_TAG, FieldSpec, Image, Instance, LaunchSpec, MachineType, Provider, ProviderError, ProviderInfo, Region,
    Validation,
)
from app.cloud.vault import redact

log = logging.getLogger("lakehouse.cloud")

LOGIN_URL = "https://login.microsoftonline.com"
ARM_URL = "https://management.azure.com"
PRICES_URL = "https://prices.azure.com/api/retail/prices"
SCOPE = "https://management.azure.com/.default"
SUBSCRIPTIONS_API = "2022-12-01"
RESOURCES_API = "2024-03-01"
COMPUTE_API = "2024-07-01"
DISKS_API = "2024-03-02"
NETWORK_API = "2024-05-01"
PRICES_API = "2023-01-01-preview"

ADMIN_USER = "ubuntu"
VNET = "lakehouse-vnet"
SUBNET = "default"
VNET_CIDR = "10.42.0.0/16"
SUBNET_CIDR = "10.42.0.0/24"
OS_DISK_TYPE = "StandardSSD_LRS"
# Canonical's marketplace images, id = publisher:offer:sku:version (see images()).
UBUNTU_2404 = "Canonical:ubuntu-24_04-lts:server:latest"
UBUNTU_2204 = "Canonical:0001-com-ubuntu-server-jammy:22_04-lts-gen2:latest"
UBUNTU_OS_DISK_GB = 30

POLL_SECONDS = 2.0
PROVISION_TIMEOUT = 180.0  # network PUT -> provisioningState Succeeded
VM_DELETE_TIMEOUT = 900.0  # how long the cleanup thread waits for a VM that is still deleting
CASCADE_TIMEOUT = 90.0  # NIC and OS disk removed by the VM's deleteOption
CLEANUP_TIMEOUT = 120.0  # explicit deletes that wait for "in use" to clear
PRICE_TTL = 3600.0
PRICE_MAX_PAGES = 40
LIST_WORKERS = 8
SYNC_BUDGET = 90.0  # terminate() blocks its caller at most this long; a daemon thread finishes what is left
REAP_SECONDS = 300.0  # the cleanup thread's budget for removing leftovers once the VM is gone
INSTANCE_TAG = "lakehouse:instance"  # on the per-instance NSG, public IP and NIC: the VM they were created for
CLEANUP_ERROR_TAG = "lakehouse:cleanup-error"  # on a leftover the cleanup could not remove, with the reason

_GUID = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
_TENANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*$")
_LOCATION = re.compile(r"^[a-z0-9]+$")
_VM_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,62}[A-Za-z0-9_])?$")
_ARM_SIZE = re.compile(r"^Standard_[A-Za-z]+\d+(?:-\d+)?[a-z]*p[a-z]*(?:_|$)")  # Arm64 families carry a `p` sub-feature

_POWER = {"running": "running", "starting": "pending", "stopping": "stopping", "stopped": "stopped",
          "deallocating": "stopping", "deallocated": "stopped"}
_PROVISIONING = {"creating": "pending", "updating": "pending", "migrating": "pending"}

# AADSTS codes users hit with a service principal -> (what it means for them, ProviderError code).
# Meanings: https://learn.microsoft.com/entra/identity-platform/reference-error-codes
_AAD = {
    "7000215": ("The client secret is wrong. Use the secret Value from the app registration, not the secret ID.", "auth"),
    "7000222": ("The client secret has expired. Create a new one in the app registration.", "auth"),
    "7000218": ("No client secret was sent. Fill in the client secret.", "auth"),
    "700016": ("The client (application) ID was not found in this tenant.", "auth"),
    "90002": ("The tenant was not found. Check the tenant ID.", "auth"),
    "900023": ("The tenant ID is not valid. Use the tenant GUID or a verified domain name.", "auth"),
    "70011": ("Azure AD rejected the requested scope.", "invalid"),
}
_ARM_HINTS = {
    "AuthorizationFailed": "Grant the app registration the roles listed for Azure: Reader on the subscription and "
                           "Virtual Machine Contributor plus Network Contributor on the resource group.",
    "SubscriptionNotFound": "Check the subscription ID, and that the tenant ID is the tenant that owns the subscription.",
    "InvalidAuthenticationTokenTenant": "The tenant ID is not the tenant that owns this subscription.",
}
_QUOTA_CODES = {"QuotaExceeded", "SkuNotAvailable", "AllocationFailed", "ZonalAllocationFailed",
                "OverconstrainedAllocationRequest", "TooManyRequests", "SubscriptionRequestsThrottled"}

_price_cache: dict[str, tuple[float, dict[str, float]]] = {}
_price_lock = threading.Lock()
# Names being launched or cleaned up by this process, as (subscription, resource group, VM name): the sweep skips them.
_busy: set[tuple[str, str, str]] = set()
_busy_lock = threading.Lock()
# What deleting a VM can leave behind: (resource path, api-version, label, leaves with the VM, delete only if tagged ours).
Leftover = tuple[str, str, str, bool, bool]


class _ArmError(ProviderError):
    """An ARM error response: the ProviderError text is `<code>: <message>`, the HTTP status and ARM code stay readable."""

    def __init__(self, message: str, code: str, status: int, arm_code: str):
        super().__init__(message, code)
        self.status = status
        self.arm_code = arm_code


def _on_host(url: str, host: str) -> bool:
    """True for an https URL on `host`; paging links from the price API carry an explicit :443."""
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname == host and parts.port in (None, 443)


def _json(r: httpx.Response) -> Any:
    if not r.content:
        return None
    try:
        return r.json()
    except ValueError:
        return None


def _norm(location: Any) -> str:
    return re.sub(r"\s+", "", str(location or "")).lower()


def _kind(status: int, arm_code: str, message: str) -> str:
    if status == 401:
        return "auth"
    if status == 403:
        return "permission"
    if status == 429 or arm_code in _QUOTA_CODES or "quota" in message.lower():
        return "quota"
    if status == 404:
        return "not_found"
    if status in (400, 409, 412, 422):
        return "invalid"
    return "api"


def _arm_error(r: httpx.Response) -> _ArmError:
    """ARM error body: {"error": {"code", "message", "details": [{"code", "message"}]}} (a bare {"code","message"} also occurs)."""
    body = _json(r)
    err: dict[str, Any] = {}
    if isinstance(body, dict):
        err = body["error"] if isinstance(body.get("error"), dict) else body
        if isinstance(body.get("error"), str):
            err = {"code": body["error"], "message": body.get("error_description")}
    code = str(err.get("code") or "")
    message = str(err.get("message") or "")
    details = err.get("details")
    if isinstance(details, list) and details and isinstance(details[0], dict):
        inner = str(details[0].get("message") or "")
        if inner and inner != message:
            message = f"{message} ({details[0].get('code') or 'detail'}: {inner})" if message else inner
    if not code and not message:
        message = r.text[:300].strip() or r.reason_phrase
    text = f"{code}: {message}" if code and message else (code or message)
    if code in _ARM_HINTS:
        text = f"{text} {_ARM_HINTS[code]}"
    return _ArmError(text, _kind(r.status_code, code, message), r.status_code, code)


def _aad_error(r: httpx.Response) -> ProviderError:
    """Token endpoint error: {"error": "invalid_client", "error_description": "AADSTS7000215: ... Trace ID: ..."}."""
    body = _json(r)
    body = body if isinstance(body, dict) else {}
    description = str(body.get("error_description") or "")
    match = re.search(r"AADSTS(\d+)", description)
    number = match.group(1) if match else ""
    said = re.split(r"\s*Trace ID:", description, maxsplit=1)[0].strip() or str(body.get("error") or r.text[:300].strip() or r.reason_phrase)
    if number in _AAD:
        meaning, code = _AAD[number]
        return ProviderError(f"Azure AD refused to issue a token (AADSTS{number}). {meaning} Azure AD said: {said}", code)
    if number:
        return ProviderError(f"Azure AD refused to issue a token (AADSTS{number}). Azure AD said: {said}", "auth")
    return ProviderError(f"Azure AD answered {r.status_code} instead of a token: {said}", "auth" if r.status_code in (400, 401) else "api")


class AzureProvider(Provider):
    info = ProviderInfo(
        id="azure",
        label="Microsoft Azure",
        service="Virtual Machines",
        kind="cloud",
        description="Launch and manage Azure virtual machines with a service principal. Each launch gets its own network "
                    "security group and public IP inside the resource group you choose.",
        docs="https://learn.microsoft.com/entra/identity-platform/howto-create-service-principal-portal",
        fields=[
            FieldSpec("tenant_id", "Tenant ID", help="Directory (tenant) ID of the app registration.",
                      placeholder="00000000-0000-0000-0000-000000000000"),
            FieldSpec("client_id", "Client ID", help="Application (client) ID of the app registration.",
                      placeholder="00000000-0000-0000-0000-000000000000"),
            FieldSpec("client_secret", "Client secret", type="password", secret=True,
                      help="The secret Value (not the secret ID) from Certificates & secrets."),
            FieldSpec("subscription_id", "Subscription ID", placeholder="00000000-0000-0000-0000-000000000000"),
            FieldSpec("resource_group", "Resource group", help="Resource group; created if it does not exist",
                      placeholder="lakehouse"),
            FieldSpec("location", "Location", default="eastus", help="Default region", placeholder="eastus"),
        ],
        permissions=[
            "Microsoft.Resources/subscriptions/read",
            "Microsoft.Resources/subscriptions/locations/read",
            "Microsoft.Resources/subscriptions/resourceGroups/read",
            "Microsoft.Resources/subscriptions/resourceGroups/write",
            "Microsoft.Compute/locations/vmSizes/read",
            "Microsoft.Compute/virtualMachines/*",
            "Microsoft.Compute/virtualMachines/start/action",
            "Microsoft.Compute/virtualMachines/restart/action",
            "Microsoft.Compute/virtualMachines/deallocate/action",
            "Microsoft.Compute/virtualMachines/delete",
            "Microsoft.Compute/disks/read",
            "Microsoft.Compute/disks/write",
            "Microsoft.Compute/disks/delete",
            "Microsoft.Network/virtualNetworks/*",
            "Microsoft.Network/networkSecurityGroups/*",
            "Microsoft.Network/publicIPAddresses/*",
            "Microsoft.Network/networkInterfaces/*",
            "Microsoft.Network/virtualNetworks/subnets/join/action",
            "Microsoft.Network/networkSecurityGroups/join/action",
            "Microsoft.Network/publicIPAddresses/join/action",
            "Built-in roles: Virtual Machine Contributor and Network Contributor scoped to the resource group, plus Reader "
            "on the subscription (regions and VM sizes are subscription-level reads). Contributor on the subscription also "
            "lets the integration create the resource group.",
        ],
        location_label="Region",
    )

    def __init__(self, values: dict[str, Any], *, transport: httpx.BaseTransport | None = None):
        """`transport` swaps the HTTP layer (the offline request-shape proof injects one); it is never set in production."""
        super().__init__(values)
        self._transport = transport
        self._http: httpx.Client | None = None
        self._lock = threading.RLock()
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._sizes: dict[str, list[dict[str, Any]]] = {}

    # ------------------------------------------------------------------ configuration

    def _v(self, key: str) -> str:
        return str(self.values.get(key) or "").strip()

    def _need(self, *keys: str) -> None:
        labels = {f.key: f.label for f in self.info.fields}
        for key in keys:
            if not self._v(key):
                raise ProviderError(f"{labels[key]} is required", "invalid")

    @property
    def _sub(self) -> str:
        self._need("subscription_id")
        sub = self._v("subscription_id")
        if not _GUID.match(sub):
            raise ProviderError("Subscription ID must be a GUID such as 00000000-0000-0000-0000-000000000000", "invalid")
        return sub

    @property
    def _group(self) -> str:
        self._need("resource_group")
        return self._v("resource_group")

    @property
    def _group_path(self) -> str:
        return f"/subscriptions/{self._sub}/resourceGroups/{quote(self._group, safe='')}"

    @property
    def _default_location(self) -> str:
        return self._loc(self._v("location") or "eastus")

    @staticmethod
    def _loc(region: str | None) -> str:
        loc = _norm(region)
        if not _LOCATION.match(loc):
            raise ProviderError(f"'{region}' is not an Azure location name such as eastus or westeurope", "invalid")
        return loc

    @staticmethod
    def _vm_name(instance_id: str) -> str:
        if not _VM_NAME.match(instance_id or ""):
            raise ProviderError(f"'{instance_id}' is not a valid virtual machine name", "invalid")
        return instance_id

    def _vm_path(self, instance_id: str) -> str:
        return f"{self._group_path}/providers/Microsoft.Compute/virtualMachines/{self._vm_name(instance_id)}"

    def _net_path(self, kind: str, name: str) -> str:
        return f"{self._group_path}/providers/Microsoft.Network/{kind}/{name}"

    # ------------------------------------------------------------------ HTTP

    def _client(self) -> httpx.Client:
        with self._lock:
            if self._http is None:
                self._http = httpx.Client(transport=self._transport, timeout=_rest.TIMEOUT)
                weakref.finalize(self, self._http.close)
            return self._http

    def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return self._client().request(method, url, **kwargs)
        except httpx.TransportError as e:
            raise ProviderError(f"cannot reach {urlsplit(url).hostname}: {e}", "network") from e

    def _token(self) -> str:
        """Client-credentials grant: https://learn.microsoft.com/entra/identity-platform/v2-oauth2-client-creds-grant-flow"""
        with self._lock:
            if self._access_token and time.monotonic() < self._expires_at - 60:
                return self._access_token
            self._need("tenant_id", "client_id", "client_secret")
            tenant = self._v("tenant_id")
            if not _TENANT.match(tenant):
                raise ProviderError("Tenant ID must be a GUID or a verified domain name", "invalid")
            r = self._send("POST", f"{LOGIN_URL}/{tenant}/oauth2/v2.0/token", headers={"Accept": "application/json"},
                           data={"grant_type": "client_credentials", "client_id": self._v("client_id"),
                                 "client_secret": self._v("client_secret"), "scope": SCOPE})
            if not r.is_success:
                raise _aad_error(r)
            body = _json(r)
            token = body.get("access_token") if isinstance(body, dict) else None
            if not token:
                raise ProviderError("Azure AD answered without an access token", "api")
            self._access_token = str(token)
            self._expires_at = time.monotonic() + float(body.get("expires_in") or 3600)
            return self._access_token

    def _arm(self, method: str, path: str, api: str | None = None, *, body: Any = None, params: dict[str, str] | None = None) -> httpx.Response:
        """One ARM call. `path` is /subscriptions/... or an absolute nextLink (which already carries its api-version)."""
        if path.startswith("https://"):
            if not _on_host(path, "management.azure.com"):
                raise ProviderError(f"refusing to follow {path}: not an Azure Resource Manager address", "invalid")
            url, query = path, params
        elif path.startswith("/"):
            url, query = ARM_URL + path, {"api-version": api or "", **(params or {})}
        else:
            raise ProviderError(f"refusing to call {path}: not an Azure Resource Manager path", "invalid")
        r = self._send(method, url, params=query, json=body, headers={"Authorization": f"Bearer {self._token()}", "Accept": "application/json"})
        if r.is_success:
            return r
        raise _arm_error(r)

    def _get(self, path: str, api: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        body = _json(self._arm("GET", path, api, params=params))
        return body if isinstance(body, dict) else {}

    def _find(self, path: str, api: str) -> dict[str, Any] | None:
        """GET that maps a 404 (resource, or its resource group, does not exist) to None. Everything else raises."""
        try:
            return self._get(path, api)
        except _ArmError as e:
            if e.status == 404 and e.arm_code != "SubscriptionNotFound":
                return None
            raise

    def _list(self, path: str, api: str, params: dict[str, str] | None = None) -> Iterator[dict[str, Any]]:
        next_path, next_params = path, params
        while next_path:
            body = _json(self._arm("GET", next_path, api, params=next_params))
            body = body if isinstance(body, dict) else {}
            yield from (v for v in body.get("value") or [] if isinstance(v, dict))
            next_path, next_params = str(body.get("nextLink") or ""), None

    def _put(self, path: str, api: str, body: dict[str, Any]) -> dict[str, Any]:
        out = _json(self._arm("PUT", path, api, body=body))
        return out if isinstance(out, dict) else {}

    def _put_ready(self, path: str, api: str, body: dict[str, Any], label: str) -> dict[str, Any]:
        """PUT a network resource and wait until ARM reports it Succeeded: dependants refuse a resource still Updating."""
        resource = self._put(path, api, body)
        deadline = time.monotonic() + PROVISION_TIMEOUT
        while True:
            state = str((resource.get("properties") or {}).get("provisioningState") or "Succeeded")
            if state.lower() == "succeeded":
                return resource
            if state.lower() in ("failed", "canceled"):
                raise ProviderError(f"{label} provisioning {state.lower()}", "api")
            if time.monotonic() > deadline:
                raise ProviderError(f"{label} is still {state} after {PROVISION_TIMEOUT:.0f} s", "api")
            time.sleep(POLL_SECONDS)
            resource = self._get(path, api)

    def _gone(self, path: str, api: str, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while self._find(path, api) is not None:
            if time.monotonic() > deadline:
                return False
            time.sleep(POLL_SECONDS)
        return True

    def _delete(self, path: str, api: str, label: str, *, owned_only: bool, until: float | None = None) -> str | None:
        """Delete a resource and wait for it to vanish, for at most CLEANUP_TIMEOUT or until the monotonic time `until`.
        Returns a problem description, or None when it is gone. 'In use' answers (400/409) are retried: a NIC that is
        still being removed keeps its IP and NSG busy."""
        try:
            resource = self._find(path, api)
            if resource is None:
                return None
            if owned_only and (resource.get("tags") or {}).get(MANAGED_TAG[0]) != MANAGED_TAG[1]:
                return None
            start = time.monotonic()
            deadline = min(start + CLEANUP_TIMEOUT, until if until is not None else float("inf"))
            while True:
                try:
                    self._arm("DELETE", path, api)
                    break
                except _ArmError as e:
                    if e.status == 404:
                        return None
                    if e.status not in (400, 409) or time.monotonic() > deadline:
                        return f"{label} ({e})"
                    time.sleep(POLL_SECONDS)
            if not self._gone(path, api, max(0.0, deadline - time.monotonic())):
                return f"{label} (still present after {time.monotonic() - start:.0f} s)"
            return None
        except ProviderError as e:
            return f"{label} ({e})"

    # ------------------------------------------------------------------ validation and catalogs

    def validate(self) -> Validation:
        try:
            self._need("tenant_id", "client_id", "client_secret")
            sub = self._sub
            self._token()
            warnings: list[str] = []
            group_path = f"/subscriptions/{sub}/resourcegroups/{quote(self._group, safe='')}"
            try:
                subscription = self._get(f"/subscriptions/{sub}", SUBSCRIPTIONS_API)
            except _ArmError as e:
                if e.arm_code != "AuthorizationFailed":
                    raise
                # A role scoped to the resource group cannot read the subscription itself. That is enough to run VMs
                # when the group exists, so accept it if the group is readable and say what is missing.
                try:
                    self._get(group_path, RESOURCES_API)
                except ProviderError:
                    raise e from None
                warnings.append("The app registration cannot read the subscription itself (its roles are scoped to the resource "
                                "group). Listing regions and VM sizes needs Reader on the subscription.")
                return Validation(True, sub, f"Signed in as application {self._v('client_id')}; resource group "
                                  f"'{self._group}' is readable.", warnings)
            name = str(subscription.get("displayName") or "")
            state = str(subscription.get("state") or "")
            identity = f"{name} ({sub})" if name else sub
            if state and state.lower() not in ("enabled", "warned"):
                warnings.append(f"The subscription is {state}; Azure will refuse to create or start virtual machines in it.")
            elif state.lower() == "warned":
                warnings.append("The subscription is in the Warned state: Azure has flagged it and may disable it soon.")
            try:
                if self._find(group_path, RESOURCES_API) is None:
                    warnings.append(f"Resource group '{self._group}' does not exist yet; it is created in "
                                    f"{self._default_location} on the first launch.")
            except ProviderError as e:
                warnings.append(f"Could not read resource group '{self._group}': {e}")
            return Validation(True, identity, f"Signed in as application {self._v('client_id')}; subscription {name or sub} "
                              f"is {state or 'reachable'}.", warnings)
        except ProviderError as e:
            return Validation(False, None, str(e), code=e.code)

    def regions(self) -> list[Region]:
        out = []
        for loc in self._list(f"/subscriptions/{self._sub}/locations", SUBSCRIPTIONS_API):
            meta = loc.get("metadata") or {}
            if meta.get("regionType") != "Physical" or not loc.get("name"):
                continue
            out.append(Region(id=str(loc["name"]), name=str(loc.get("displayName") or loc["name"]),
                              location=meta.get("physicalLocation") or meta.get("geographyGroup") or None))
        return sorted(out, key=lambda r: r.name.lower())

    def _vm_sizes(self, loc: str) -> list[dict[str, Any]]:
        if loc not in self._sizes:
            body = self._get(f"/subscriptions/{self._sub}/providers/Microsoft.Compute/locations/{loc}/vmSizes", COMPUTE_API)
            self._sizes[loc] = [s for s in body.get("value") or [] if isinstance(s, dict) and s.get("name")]
        return self._sizes[loc]

    def machine_types(self, region: str) -> list[MachineType]:
        loc = self._loc(region)
        prices = self._prices(loc)
        out = []
        for s in self._vm_sizes(loc):
            name = str(s["name"])
            if not name.startswith("Standard_") or _ARM_SIZE.match(name):
                continue
            temp = float(s.get("resourceDiskSizeInMB") or 0) / 1024
            out.append(MachineType(id=name, name=name, vcpus=float(s.get("numberOfCores") or 0),
                                   memory_gb=round(float(s.get("memoryInMB") or 0) / 1024, 2), price_hourly=prices.get(name),
                                   currency="USD", arch="x86_64", description=f"{temp:g} GB temporary disk" if temp else "No temporary disk"))
        return sorted(out, key=lambda t: (t.vcpus, t.memory_gb, t.id))

    def price_hourly(self, region: str, machine_type: str) -> float | None:
        return self._prices(self._loc(region)).get(machine_type)

    def _prices(self, loc: str) -> dict[str, float]:
        """armSkuName -> USD per hour (Linux, pay-as-you-go). Empty when the public price API cannot be read."""
        with _price_lock:
            hit = _price_cache.get(loc)
            if hit and time.monotonic() - hit[0] < PRICE_TTL:
                return hit[1]
        try:
            prices = self._fetch_prices(loc)
        except (ProviderError, ValueError, TypeError) as e:
            log.warning("Azure retail price lookup for %s failed: %s", loc, e)
            return {}
        with _price_lock:
            _price_cache[loc] = (time.monotonic(), prices)
        return prices

    def _fetch_prices(self, loc: str) -> dict[str, float]:
        """https://learn.microsoft.com/rest/api/cost-management/retail-prices/azure-retail-prices"""
        prices: dict[str, float] = {}
        url: str = PRICES_URL
        params: dict[str, str] | None = {"api-version": PRICES_API,
                                         "$filter": f"serviceName eq 'Virtual Machines' and armRegionName eq '{loc}' and priceType eq 'Consumption'"}
        for _ in range(PRICE_MAX_PAGES):
            r = self._send("GET", url, params=params, headers={"Accept": "application/json"})
            if not r.is_success:
                raise ProviderError(f"prices.azure.com answered {r.status_code}: {r.text[:200].strip() or r.reason_phrase}", "api")
            body = _json(r)
            if not isinstance(body, dict):
                raise ProviderError("prices.azure.com answered with something that is not JSON", "api")
            for item in body.get("Items") or []:
                sku, price = _linux_price(item)
                if sku and (sku not in prices or price < prices[sku]):
                    prices[sku] = price
            url, params = str(body.get("NextPageLink") or ""), None
            if not url:
                return prices
            if not _on_host(url, "prices.azure.com"):
                raise ProviderError(f"prices.azure.com paged to an unexpected address: {url}", "api")
        raise ProviderError(f"the price list for {loc} has more than {PRICE_MAX_PAGES} pages", "api")

    def images(self, region: str) -> list[Image]:
        return [
            Image(id=UBUNTU_2404, name="Ubuntu Server 24.04 LTS", description="Canonical ubuntu-24_04-lts server, Gen2, x64",
                  version="24.04", default=True, min_disk_gb=UBUNTU_OS_DISK_GB),
            Image(id=UBUNTU_2204, name="Ubuntu Server 22.04 LTS", description="Canonical 0001-com-ubuntu-server-jammy 22_04-lts-gen2, x64",
                  version="22.04", min_disk_gb=UBUNTU_OS_DISK_GB),
        ]

    # ------------------------------------------------------------------ instances

    def list_instances(self, region: str | None = None, managed_only: bool = False) -> list[Instance]:
        loc = None if region == "*" else self._loc(region) if region else self._default_location
        net = f"{self._group_path}/providers/Microsoft.Network"
        try:
            all_vms = list(self._list(f"{self._group_path}/providers/Microsoft.Compute/virtualMachines", COMPUTE_API))
        except _ArmError as e:
            if e.arm_code == "ResourceGroupNotFound":
                return []  # nothing was launched yet, so the group was never created
            raise
        pips = {str(p["id"]).lower(): p for p in self._list(f"{net}/publicIPAddresses", NETWORK_API)}
        self._sweep({str(vm["name"]).lower() for vm in all_vms}, list(self._list(f"{net}/networkSecurityGroups", NETWORK_API)), list(pips.values()))
        vms = [vm for vm in all_vms if (loc is None or _norm(vm.get("location")) == loc)
               and (not managed_only or (vm.get("tags") or {}).get(MANAGED_TAG[0]) == MANAGED_TAG[1])]
        if not vms:
            return []
        self._token()  # fetched once here, not raced by the worker threads
        with ThreadPoolExecutor(max_workers=min(LIST_WORKERS, len(vms))) as pool:
            views = list(pool.map(lambda vm: self._instance_view(str(vm["id"])), vms))
        live = [(vm, v) for vm, v in zip(vms, views) if v is not None]  # None: deleted since the list call
        nics = {str(n["id"]).lower(): n for n in self._list(f"{net}/networkInterfaces", NETWORK_API)}
        catalog: dict[str, tuple[dict[str, dict[str, Any]], dict[str, float]]] = {}
        out = []
        for vm, view in live:
            where = _norm(vm.get("location"))
            if where not in catalog:
                catalog[where] = self._catalog(where)
            out.append(self._instance(vm, view.get("statuses"), nics, pips, *catalog[where]))
        return sorted(out, key=lambda i: i.name.lower())

    def _instance_view(self, vm_id: str) -> dict[str, Any] | None:
        try:
            return self._get(f"{vm_id}/instanceView", COMPUTE_API)
        except _ArmError as e:
            if e.status == 404:
                return None
            raise

    def _catalog(self, loc: str) -> tuple[dict[str, dict[str, Any]], dict[str, float]]:
        """vCPU/memory and prices for a location, as decoration only: a failure leaves the columns empty."""
        try:
            sizes = {str(s["name"]): s for s in self._vm_sizes(loc)}
        except ProviderError as e:
            log.warning("Azure VM size lookup for %s failed: %s", loc, e)
            sizes = {}
        return sizes, self._prices(loc)

    def get_instance(self, region: str, instance_id: str) -> Instance:
        vm = self._get(self._vm_path(instance_id), COMPUTE_API, {"$expand": "instanceView"})
        statuses = ((vm.get("properties") or {}).get("instanceView") or {}).get("statuses")
        nics: dict[str, dict[str, Any]] = {}
        pips: dict[str, dict[str, Any]] = {}
        for ref in ((vm.get("properties") or {}).get("networkProfile") or {}).get("networkInterfaces") or []:
            nic = self._get(str(ref["id"]), NETWORK_API)
            nics[str(ref["id"]).lower()] = nic
            for pip_id in _public_ip_ids(nic):
                pips[pip_id.lower()] = self._get(pip_id, NETWORK_API)
        return self._instance(vm, statuses, nics, pips, *self._catalog(_norm(vm.get("location"))))

    @staticmethod
    def _instance(vm: dict[str, Any], statuses: Any, nics: dict[str, dict[str, Any]], pips: dict[str, dict[str, Any]],
                  sizes: dict[str, dict[str, Any]], prices: dict[str, float]) -> Instance:
        props = vm.get("properties") or {}
        size = str((props.get("hardwareProfile") or {}).get("vmSize") or "")
        private = public = None
        for ref in (props.get("networkProfile") or {}).get("networkInterfaces") or []:
            nic = nics.get(str(ref.get("id")).lower())
            if not nic:
                continue
            ip_configs = (nic.get("properties") or {}).get("ipConfigurations") or []
            private = private or next((c["properties"].get("privateIPAddress") for c in ip_configs if (c.get("properties") or {}).get("privateIPAddress")), None)
            for pip_id in _public_ip_ids(nic):
                public = public or ((pips.get(pip_id.lower()) or {}).get("properties") or {}).get("ipAddress")
        storage = props.get("storageProfile") or {}
        ref = storage.get("imageReference") or {}
        image = ":".join(str(ref.get(k) or "") for k in ("publisher", "offer", "sku", "version")) if ref.get("publisher") else None
        spec = sizes.get(size)
        return Instance(
            id=str(vm["name"]), name=str(vm["name"]), state=_state(props.get("provisioningState"), statuses),
            region=_norm(vm.get("location")), machine_type=size, public_ip=public, private_ip=private,
            created_at=props.get("timeCreated"), tags={str(k): str(v) for k, v in (vm.get("tags") or {}).items()},
            disk_gb=(storage.get("osDisk") or {}).get("diskSizeGB"),
            vcpus=float(spec["numberOfCores"]) if spec and spec.get("numberOfCores") else None,
            memory_gb=round(float(spec["memoryInMB"]) / 1024, 2) if spec and spec.get("memoryInMB") else None,
            price_hourly=prices.get(size), image=image,
            ssh_user=(props.get("osProfile") or {}).get("adminUsername"))

    # ------------------------------------------------------------------ launch

    def launch(self, spec: LaunchSpec) -> Instance:
        name = self._vm_name(spec.name.strip())
        if not self._claim(name):
            raise ProviderError(f"'{name}' is being launched or cleaned up right now", "invalid")
        try:
            return self._launch(spec, name)
        finally:
            self._release(name)

    def _launch(self, spec: LaunchSpec, name: str) -> Instance:
        loc = self._loc(spec.region) if spec.region else self._default_location
        size = spec.machine_type.strip()
        key = spec.ssh_public_key.strip()
        if not size:
            raise ProviderError("a VM size is required", "invalid")
        if not key:
            raise ProviderError("an SSH public key is required", "invalid")
        image_id = spec.image or UBUNTU_2404
        parts = image_id.split(":")
        if len(parts) != 4 or not all(parts):
            raise ProviderError(f"image '{image_id}' must be publisher:offer:sku:version, e.g. {UBUNTU_2404}", "invalid")
        publisher, offer, sku, version = parts
        tags = {**spec.tags, MANAGED_TAG[0]: MANAGED_TAG[1]}
        mine = {**tags, INSTANCE_TAG: name}  # on the per-instance network resources, so a later listing can find orphans
        vm_path = self._vm_path(name)
        if self._find(vm_path, COMPUTE_API) is not None:
            raise ProviderError(f"a virtual machine named '{name}' already exists in resource group '{self._group}'", "invalid")

        self._ensure_group()
        subnet_id = self._ensure_subnet(loc, tags)
        nsg_path, pip_path, nic_path = (self._net_path(k, n) for k, n in (
            ("networkSecurityGroups", f"{name}-nsg"), ("publicIPAddresses", f"{name}-ip"), ("networkInterfaces", f"{name}-nic")))
        created: list[tuple[str, str]] = []
        try:
            created.append((nsg_path, f"network security group {name}-nsg"))
            self._put_ready(nsg_path, NETWORK_API, {"location": loc, "tags": mine, "properties": {"securityRules": _security_rules(spec)}},
                            f"network security group {name}-nsg")
            created.append((pip_path, f"public IP {name}-ip"))
            pip = self._put_ready(pip_path, NETWORK_API, {
                "location": loc, "tags": mine, "sku": {"name": "Standard", "tier": "Regional"},
                "properties": {"publicIPAllocationMethod": "Static", "publicIPAddressVersion": "IPv4"}}, f"public IP {name}-ip")
            created.append((nic_path, f"network interface {name}-nic"))
            nic = self._put_ready(nic_path, NETWORK_API, {
                "location": loc, "tags": mine,
                "properties": {"networkSecurityGroup": {"id": nsg_path},
                               "ipConfigurations": [{"name": "ipconfig1", "properties": {
                                   "primary": True, "privateIPAllocationMethod": "Dynamic",
                                   "subnet": {"id": subnet_id}, "publicIPAddress": {"id": pip_path}}}]}}, f"network interface {name}-nic")
            vm = self._put(vm_path, COMPUTE_API, {
                "location": loc, "tags": tags,
                "properties": {
                    "hardwareProfile": {"vmSize": size},
                    "storageProfile": {
                        "imageReference": {"publisher": publisher, "offer": offer, "sku": sku, "version": version},
                        "osDisk": {"name": f"{name}-osdisk", "createOption": "FromImage", "diskSizeGB": spec.disk_gb,
                                   "deleteOption": "Delete", "managedDisk": {"storageAccountType": OS_DISK_TYPE}}},
                    "osProfile": {
                        "computerName": re.sub(r"[^A-Za-z0-9-]", "-", name).strip("-")[:63] or "lakehouse",
                        "adminUsername": ADMIN_USER,
                        "linuxConfiguration": {"disablePasswordAuthentication": True, "ssh": {"publicKeys": [
                            {"path": f"/home/{ADMIN_USER}/.ssh/authorized_keys", "keyData": key}]}}},
                    "networkProfile": {"networkInterfaces": [
                        {"id": nic_path, "properties": {"primary": True, "deleteOption": "Delete"}}]}}})
        except ProviderError as e:
            problems = [p for path, label in reversed(created) if (p := self._delete(path, NETWORK_API, label, owned_only=False))]
            note = f"Could not remove what it had created: {'; '.join(problems)}." if problems else "The network resources it had created were removed."
            raise ProviderError(f"{e} {note}", e.code) from e

        sizes, prices = self._catalog(loc)
        ip_config = ((nic.get("properties") or {}).get("ipConfigurations") or [{}])[0].get("properties") or {}
        shape = sizes.get(size)
        return Instance(
            id=name, name=name, state="pending", region=loc, machine_type=size,
            public_ip=(pip.get("properties") or {}).get("ipAddress"), private_ip=ip_config.get("privateIPAddress"),
            created_at=(vm.get("properties") or {}).get("timeCreated"), tags=tags, disk_gb=spec.disk_gb,
            vcpus=float(shape["numberOfCores"]) if shape and shape.get("numberOfCores") else None,
            memory_gb=round(float(shape["memoryInMB"]) / 1024, 2) if shape and shape.get("memoryInMB") else None,
            price_hourly=prices.get(size), image=image_id, ssh_user=ADMIN_USER)

    def _ensure_group(self) -> None:
        path = f"/subscriptions/{self._sub}/resourcegroups/{quote(self._group, safe='')}"
        if self._find(path, RESOURCES_API) is None:
            self._put(path, RESOURCES_API, {"location": self._default_location, "tags": {MANAGED_TAG[0]: MANAGED_TAG[1]}})

    def _ensure_subnet(self, loc: str, tags: dict[str, str]) -> str:
        """Id of the shared subnet in `loc`. An existing network is only reused, never re-PUT: a PUT with a subnet list
        replaces the subnets of a network that already has VMs in it."""
        for vnet in (VNET, f"{VNET}-{loc}"):
            path = self._net_path("virtualNetworks", vnet)
            found = self._find(path, NETWORK_API)
            if found is None:
                self._put_ready(path, NETWORK_API, {
                    "location": loc, "tags": tags,
                    "properties": {"addressSpace": {"addressPrefixes": [VNET_CIDR]},
                                   "subnets": [{"name": SUBNET, "properties": {"addressPrefix": SUBNET_CIDR}}]}}, f"virtual network {vnet}")
                return f"{path}/subnets/{SUBNET}"
            if _norm(found.get("location")) != loc:
                continue
            if any(s.get("name") == SUBNET for s in (found.get("properties") or {}).get("subnets") or []):
                return f"{path}/subnets/{SUBNET}"
            raise ProviderError(f"virtual network '{vnet}' in resource group '{self._group}' has no subnet named '{SUBNET}', "
                                f"which is the subnet this integration launches into", "invalid")
        raise ProviderError(f"virtual networks '{VNET}' and '{VNET}-{loc}' exist in resource group '{self._group}' but not in {loc}", "invalid")

    # ------------------------------------------------------------------ power and teardown

    def start(self, region: str, instance_id: str) -> None:
        self._arm("POST", f"{self._vm_path(instance_id)}/start", COMPUTE_API)

    def stop(self, region: str, instance_id: str) -> None:
        self._arm("POST", f"{self._vm_path(instance_id)}/deallocate", COMPUTE_API)

    def reboot(self, region: str, instance_id: str) -> None:
        self._arm("POST", f"{self._vm_path(instance_id)}/restart", COMPUTE_API)

    def terminate(self, region: str, instance_id: str) -> None:
        until = time.monotonic() + SYNC_BUDGET
        vm_path = self._vm_path(instance_id)
        plan = self._plan(self._get(vm_path, COMPUTE_API))
        self._arm("DELETE", vm_path, COMPUTE_API)
        gone = self._gone(vm_path, COMPUTE_API, max(0.0, until - time.monotonic()))
        problems = self._reap(plan, until) if gone else []
        if gone and not problems:
            return
        if gone and time.monotonic() < until:
            raise ProviderError(f"virtual machine '{instance_id}' was deleted, but these could not be removed: "
                                f"{'; '.join(text for _, text in problems)}", "api")
        self._spawn(instance_id, lambda: self._cleanup_later(instance_id, vm_path, plan))

    def _plan(self, vm: dict[str, Any]) -> list[Leftover]:
        """What deleting `vm` leaves for this integration to remove, read before the VM disappears: its NICs (and their
        public IPs and NSG) and OS disk. The NIC and OS disk go with the VM when deleteOption is Delete; the rest never do."""
        props = vm.get("properties") or {}
        nics = [self._get(str(ref["id"]), NETWORK_API) for ref in (props.get("networkProfile") or {}).get("networkInterfaces") or []
                if (ref.get("properties") or {}).get("deleteOption") == "Delete"]
        plan: list[Leftover] = [(str(n["id"]), NETWORK_API, "network interface", True, False) for n in nics]
        os_disk = (props.get("storageProfile") or {}).get("osDisk") or {}
        disk_id = (os_disk.get("managedDisk") or {}).get("id")
        if disk_id and os_disk.get("deleteOption") == "Delete":
            plan.append((str(disk_id), DISKS_API, "OS disk", True, False))
        for nic in nics:  # only what this integration tagged owner=lakehouse; a shared NSG or IP stays
            plan += [(pip_id, NETWORK_API, "public IP", False, True) for pip_id in _public_ip_ids(nic)]
            nsg_id = ((nic.get("properties") or {}).get("networkSecurityGroup") or {}).get("id")
            if nsg_id:
                plan.append((str(nsg_id), NETWORK_API, "network security group", False, True))
        return plan

    def _reap(self, plan: list[Leftover], until: float) -> list[tuple[str, str]]:
        """Remove every leftover in `plan` (idempotent: what is already gone is skipped) within the monotonic time `until`.
        Returns (path, problem) for each one that is still there, whether it failed or ran out of time."""
        problems = []
        for path, api, label, with_vm, owned_only in plan:
            if with_vm and self._gone(path, api, min(CASCADE_TIMEOUT, max(0.0, until - time.monotonic()))):
                continue
            if problem := self._delete(path, api, f"{label} {path.rsplit('/', 1)[-1]}", owned_only=owned_only, until=until):
                problems.append((path, problem))
        return problems

    def _cleanup_later(self, name: str, vm_path: str, plan: list[Leftover]) -> None:
        """Body of the daemon thread of a terminate that outran SYNC_BUDGET: wait for the VM to be gone, then finish."""
        if self._gone(vm_path, COMPUTE_API, VM_DELETE_TIMEOUT):
            self._finish(name, plan)
        else:
            log.warning("Azure VM %s is still deleting after %.0f s; its leftovers wait for a later listing to sweep them", name, VM_DELETE_TIMEOUT)

    def _finish(self, name: str, plan: list[Leftover]) -> None:
        """Reap `plan` with the cleanup thread's budget. Whatever stays is logged and tagged lakehouse:cleanup-error."""
        for path, problem in self._reap(plan, time.monotonic() + REAP_SECONDS):
            reason = self._scrub(problem)
            log.warning("Azure cleanup for %s left %s", name, reason)
            if "/providers/Microsoft.Network/" in path:
                self._tag_error(path, reason)

    def _tag_error(self, path: str, reason: str) -> None:
        try:
            found = self._find(path, NETWORK_API)
            if found is not None:
                self._arm("PATCH", path, NETWORK_API, body={"tags": {**(found.get("tags") or {}), CLEANUP_ERROR_TAG: reason[:250]}})
        except ProviderError as e:
            log.warning("could not tag %s with its cleanup error: %s", path.rsplit("/", 1)[-1], self._scrub(str(e)))

    def _scrub(self, text: str) -> str:
        """Single-line `text` with the client secret removed, for logs and tag values."""
        return redact(" ".join(text.split()), {"client_secret": self._v("client_secret")})

    def _sweep(self, vm_names: set[str], nsgs: list[dict[str, Any]], pips: list[dict[str, Any]]) -> None:
        """Remove the public IP and NSG of instances that no longer exist (the process died before a terminate's cleanup
        thread finished). Only resources tagged owner=lakehouse + lakehouse:instance=<vm> whose VM is not in `vm_names`,
        that carry no cleanup error, and whose name this process is not launching or cleaning up right now."""
        orphans: dict[str, list[Leftover]] = {}
        for label, items in (("public IP", pips), ("network security group", nsgs)):
            for res in items:
                tags = res.get("tags") or {}
                name = tags.get(INSTANCE_TAG)
                if tags.get(MANAGED_TAG[0]) == MANAGED_TAG[1] and name and name.lower() not in vm_names and CLEANUP_ERROR_TAG not in tags:
                    orphans.setdefault(name, []).append((str(res["id"]), NETWORK_API, label, False, True))

        def sweep(name: str, plan: list[Leftover]) -> None:
            if self._find(self._vm_path(name), COMPUTE_API) is None:  # not created again since the listing
                self._finish(name, plan)

        for name, plan in orphans.items():
            self._spawn(name, lambda n=name, p=plan: sweep(n, p))

    def _busy_key(self, name: str) -> tuple[str, str, str]:
        return (self._sub, self._group.lower(), name.lower())

    def _claim(self, name: str) -> bool:
        with _busy_lock:
            if self._busy_key(name) in _busy:
                return False
            _busy.add(self._busy_key(name))
            return True

    def _release(self, name: str) -> None:
        with _busy_lock:
            _busy.discard(self._busy_key(name))

    def _spawn(self, name: str, work: Callable[[], None]) -> None:
        """Run `work` on a daemon thread, unless this VM name is already being launched or cleaned up."""
        if not self._claim(name):
            return

        def run() -> None:
            try:
                work()
            except Exception as e:  # noqa: BLE001 - a background thread has nobody to raise to
                log.error("Azure cleanup for %s failed: %s", name, self._scrub(f"{type(e).__name__}: {e}"))
            finally:
                self._release(name)

        threading.Thread(target=run, name=f"azure-cleanup-{name}", daemon=True).start()


def _state(provisioning: Any, statuses: Any) -> str:
    prov = str(provisioning or "").lower()
    if prov == "deleting":
        return "terminating"
    for s in statuses or []:
        code = str(s.get("code") or "")
        if code.startswith("PowerState/"):
            return _POWER.get(code.split("/", 1)[1].lower(), "unknown")
    return _PROVISIONING.get(prov, "unknown")


def _public_ip_ids(nic: dict[str, Any]) -> list[str]:
    configs = (nic.get("properties") or {}).get("ipConfigurations") or []
    return [str(c["properties"]["publicIPAddress"]["id"]) for c in configs
            if ((c.get("properties") or {}).get("publicIPAddress") or {}).get("id")]


def _security_rules(spec: LaunchSpec) -> list[dict[str, Any]]:
    """Inbound allow rules from spec.allowed_cidr; everything else falls to Azure's default DenyAllInBound (65500)."""
    ports = [22] + sorted({p for p in spec.extra_ports if p != 22})
    return [{"name": "allow-ssh" if port == 22 else f"allow-tcp-{port}",
             "properties": {"priority": 1000 + i, "direction": "Inbound", "access": "Allow", "protocol": "Tcp",
                            "sourcePortRange": "*", "destinationPortRange": str(port),
                            "sourceAddressPrefix": spec.allowed_cidr, "destinationAddressPrefix": "*"}}
            for i, port in enumerate(ports)]


def _linux_price(item: Any) -> tuple[str | None, float]:
    """(armSkuName, USD per hour) for a Linux pay-as-you-go row of the retail price list, else (None, 0)."""
    if not isinstance(item, dict) or item.get("type") != "Consumption" or item.get("unitOfMeasure") != "1 Hour":
        return None, 0.0
    sku = item.get("armSkuName")
    price = item.get("retailPrice")
    if not sku or not isinstance(price, (int, float)) or price <= 0 or item.get("currencyCode") != "USD":
        return None, 0.0
    text = f"{item.get('productName') or ''} {item.get('skuName') or ''} {item.get('meterName') or ''}".lower()
    if "windows" in text or "spot" in text or "low priority" in text:
        return None, 0.0
    return str(sku), float(price)


PROVIDER = AzureProvider
