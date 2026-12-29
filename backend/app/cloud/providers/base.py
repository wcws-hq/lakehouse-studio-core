# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Contract every compute provider implements.

A provider is built from one saved connection: `Provider(values)` where `values` is the merged mapping of the
connection's non-secret config and its decrypted secrets, keyed by the field keys declared in `info.fields`.
Providers are short-lived (built per request) and must be safe to construct without network access.
"""
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar

MANAGED_TAG = ("owner", "lakehouse")  # every instance we launch carries owner=lakehouse
STATES = ("pending", "running", "stopping", "stopped", "terminating", "terminated", "unknown")


class ProviderError(Exception):
    """A truthful, user-visible failure from a provider API.

    `code` is one of: auth (bad or expired credentials), permission (credentials valid, action not allowed),
    not_found, invalid (bad request or parameters), quota, network (endpoint unreachable), unsupported, api.
    """

    def __init__(self, message: str, code: str = "api"):
        super().__init__(message)
        self.code = code


@dataclass
class FieldSpec:
    key: str
    label: str
    type: str = "string"  # string | password | textarea | select | int | bool
    required: bool = True
    secret: bool = False  # stored encrypted, masked in responses, blank on edit = keep
    help: str = ""
    placeholder: str = ""
    default: Any = None
    options: list[dict[str, str]] | None = None  # [{"value","label"}] for select
    when: dict[str, Any] | None = None  # show only when values[when["key"]] == when["equals"]
    advanced: bool = False


@dataclass
class ProviderInfo:
    id: str  # aws | gcp | azure | digitalocean | hetzner | linode | vultr | custom
    label: str
    service: str  # e.g. "EC2", "Compute Engine"
    kind: str  # cloud | vps | ssh
    description: str
    docs: str
    fields: list[FieldSpec]
    permissions: list[str]  # IAM actions / token scopes this integration needs
    location_label: str = "Region"  # what the UI calls the placement unit: Region, Zone or Location
    supports_instances: bool = True
    custom_disk: bool = True  # False when the root disk size is fixed by the plan (VPS providers); launch ignores disk_gb then

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Region:
    id: str
    name: str
    location: str | None = None


@dataclass
class MachineType:
    id: str
    name: str
    vcpus: float
    memory_gb: float
    price_hourly: float | None = None  # per hour in `currency` for the instance alone, None when the API does not provide prices
    currency: str = "USD"
    arch: str = "x86_64"
    description: str = ""
    disk_gb: int | None = None  # root disk included in the plan, when the provider fixes it per plan


@dataclass
class Image:
    id: str
    name: str
    description: str = ""
    os: str = "ubuntu"
    version: str = ""  # "24.04"
    default: bool = False  # preselected in the launch dialog (Ubuntu 24.04, else 22.04)
    min_disk_gb: int | None = None


@dataclass
class Instance:
    id: str  # unique together with `region` within one connection
    name: str
    state: str  # one of STATES
    region: str
    machine_type: str
    public_ip: str | None = None
    private_ip: str | None = None
    created_at: str | None = None  # ISO 8601
    tags: dict[str, str] = field(default_factory=dict)
    disk_gb: int | None = None
    vcpus: float | None = None
    memory_gb: float | None = None
    price_hourly: float | None = None
    image: str | None = None
    ssh_user: str | None = None  # default login user for the image it was launched from, when known

    @property
    def managed(self) -> bool:
        return self.tags.get(MANAGED_TAG[0]) == MANAGED_TAG[1]

    def dict(self) -> dict[str, Any]:
        return {**asdict(self), "managed": self.managed}


@dataclass
class LaunchSpec:
    name: str
    region: str
    machine_type: str
    image: str | None  # provider image id; None selects the default Ubuntu image
    disk_gb: int
    ssh_public_key: str  # OpenSSH public key line to inject for ssh_user
    allowed_cidr: str  # source range allowed to reach the firewall ports, e.g. "203.0.113.7/32"
    extra_ports: list[int] = field(default_factory=list)  # TCP ports opened in addition to 22
    tags: dict[str, str] = field(default_factory=lambda: {MANAGED_TAG[0]: MANAGED_TAG[1]})


@dataclass
class Validation:
    ok: bool
    identity: str | None  # who the credentials belong to, e.g. an ARN, project id or account email
    detail: str  # truthful success note or failure reason
    warnings: list[str] = field(default_factory=list)
    verified: bool = True  # False: reachable and well-formed but credentials not exercised yet (custom hosts before the host key is pinned)
    code: str | None = None  # failure kind (a ProviderError code: auth, permission, network, invalid, ...) when the provider reported one


class Provider(ABC):
    info: ClassVar[ProviderInfo]

    def __init__(self, values: dict[str, Any]):
        self.values = values

    @abstractmethod
    def validate(self) -> Validation:
        """Make a real, read-only API call that proves the credentials work. Never raise for bad credentials:
        return Validation(ok=False, detail=<the provider's actual reason>)."""

    @abstractmethod
    def regions(self) -> list[Region]: ...

    @abstractmethod
    def machine_types(self, region: str) -> list[MachineType]: ...

    @abstractmethod
    def images(self, region: str) -> list[Image]:
        """Ubuntu 24.04 and 22.04 LTS images for `region`, newest first, with the 24.04 one marked default."""

    @abstractmethod
    def list_instances(self, region: str | None = None, managed_only: bool = False) -> list[Instance]:
        """Instances in `region`. None means the connection's configured default region/zone/location and "*" means
        every region/zone the credentials can see (providers run those calls concurrently)."""

    @abstractmethod
    def get_instance(self, region: str, instance_id: str) -> Instance: ...

    @abstractmethod
    def launch(self, spec: LaunchSpec) -> Instance:
        """Create firewall rules (SSH plus spec.extra_ports from spec.allowed_cidr only), inject the SSH key, tag the
        instance owner=lakehouse and start it. Return as soon as the provider accepted the request."""

    @abstractmethod
    def start(self, region: str, instance_id: str) -> None: ...

    @abstractmethod
    def stop(self, region: str, instance_id: str) -> None: ...

    @abstractmethod
    def reboot(self, region: str, instance_id: str) -> None: ...

    @abstractmethod
    def terminate(self, region: str, instance_id: str) -> None:
        """Delete the instance and any firewall/disk/IP resources this integration created for it."""

    def price_hourly(self, region: str, machine_type: str) -> float | None:
        """Hourly price (in the type's `currency`) for one instance type, or None if the provider offers no price API. Providers whose
        machine_types() already carries prices need not override this."""
        return next((t.price_hourly for t in self.machine_types(region) if t.id == machine_type), None)

    def ssh_user(self, image: str | None) -> str:
        """Login user for the default Ubuntu image of this provider."""
        return "ubuntu"
