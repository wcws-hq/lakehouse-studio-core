# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who may read: recipient IP allow-lists and the data policies a shared table must not have."""
import ipaddress
from typing import Any

from app.auth import rbac
from app.governance import data_policy
from app.stores import policies
from app.stores import settings as settings_store


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    ip = ipaddress.ip_address(text.split("%")[0])
    return getattr(ip, "ipv4_mapped", None) or ip


def _network(text: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    """The entry as a network. An IPv4-mapped IPv6 entry (`::ffff:10.0.0.1`) becomes the IPv4 network it names: client addresses are mapped the same way (`_address`)."""
    net = ipaddress.ip_network(text, strict=False)
    mapped = getattr(net.network_address, "ipv4_mapped", None)
    return ipaddress.ip_network((mapped, net.prefixlen - 96), strict=False) if mapped is not None and net.prefixlen >= 96 else net


def normalize_allow_list(entries: list[str]) -> list[str]:
    """Validated entries (single addresses or CIDR ranges), duplicates removed; ValueError names the first bad one."""
    out: list[str] = []
    for raw in entries:
        text = raw.strip()
        if not text:
            continue
        try:
            net = _network(text)
        except ValueError:
            raise ValueError(f"'{text}' is not an IP address or CIDR range") from None
        shown = str(net.network_address) if net.num_addresses == 1 else str(net)
        if shown not in out:
            out.append(shown)
    return out


def ip_allowed(client: str | None, allow: list[str]) -> bool:
    """An empty list admits everyone; otherwise the client address must fall in an entry."""
    if not allow:
        return True
    if not client:
        return False
    try:
        ip = _address(client)
    except ValueError:
        return False
    return any(ip in _network(entry) for entry in allow)


def policy_block(row: dict[str, Any]) -> str | None:
    """Why a table cannot be shared: recipients receive the raw data files, so a row filter or a column mask (by column or by tag) on the table would not apply."""
    fqn = f"{row['catalog']}.{row['source_schema']}.{row['source_table']}"
    blocked = any(f["enabled"] for f in policies.list_row_filters(fqn)) or any(m["enabled"] for m in policies.list_column_masks(fqn))
    if not blocked:
        tag_masks = [m for m in policies.list_column_masks() if m["enabled"] and m["target"] == "tag"]
        columns = data_policy.tagged_columns().get(fqn.lower(), {}) if tag_masks else {}
        blocked = any(data_policy.tag_matches(m, tags) for tags in columns.values() for m in tag_masks)
    if blocked:
        return (f"{fqn} has a row filter or column mask, or a column carrying a tag that a mask covers. Shared files are the raw table files, so those policies would not apply to recipients. "
                "Remove the policy or share a table that has none.")
    return None


def adder_block(row: dict[str, Any]) -> str | None:
    """Why a table is no longer served: the person who added it no longer holds SELECT on it. Databricks keeps a table in a share only while the share owner holds SELECT on it
    ("you must keep that privilege in order for the asset to continue to be shared"). An adder whose account is gone or deactivated cannot be judged, so such a table is
    served until an administrator removes it from the share."""
    person = settings_store.principal_by_username(row["added_by"])
    fqn = f"{row['catalog']}.{row['source_schema']}.{row['source_table']}"
    if person is not None and not rbac.can_object(person["id"], "table", fqn, "CAN_READ"):
        return f"{row['added_by']}, who added {fqn} to the share, no longer has SELECT on it, so it is not served. Ask the provider."
    return None
