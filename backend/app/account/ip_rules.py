# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""IP access list rules without any storage: reading an entry, and deciding whether an address passes.

An entry is a single address (`10.0.0.1`, `2001:db8::1`) or a CIDR range (`10.0.0.0/24`, `2001:db8::/32`), as in Databricks, plus IPv6. Entries are
saved in one canonical text form (a range keeps its network address, a range of one address is saved as that address), so the same list written
two ways is the same list. An IPv4-mapped IPv6 entry (`::ffff:10.0.0.1`) is the IPv4 address it names, because client addresses are reduced the
same way (`app/clientip.py`).

How the lists apply (Databricks "IP access lists"):

* the feature is off, or no list is enabled: every address passes;
* an address in any enabled BLOCK list is refused, even when an ALLOW list names it;
* when at least one enabled ALLOW list exists the address must be in one of them;
* an address that cannot be read is refused whenever the lists are in force (it can neither be matched nor excluded).
"""
import ipaddress
from typing import Any, Iterable, NamedTuple

MAX_VALUES = 1000  # Databricks: all allow and block lists together hold at most 1000 IP or CIDR values
MAX_LISTS = 100  # ours: Databricks does not publish a number of lists; every list holds at least one value, so this is a readable ceiling
MAX_LABEL = 100
MAX_ENTRY_CHARS = 64  # the longest valid entry (an IPv6 address with a /128 prefix) has 43
LIST_TYPES = ("ALLOW", "BLOCK")

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class EntryError(ValueError):
    """One entry is not an address or range (the message names it)."""


class QuotaError(ValueError):
    """More values (or lists) than the limit."""


def _shown(raw: Any) -> str:
    text = raw if isinstance(raw, str) else repr(raw)
    return "".join(ch if ch.isprintable() else "?" for ch in text[:40]) + ("..." if len(text) > 40 else "")


def parse_entry(raw: Any, list_type: str = "ALLOW") -> tuple[Network, str]:
    """`(network, canonical text)` of one entry; EntryError when it is not an address or CIDR range, or a BLOCK entry that covers every address."""
    if not isinstance(raw, str):
        raise EntryError("each entry must be text such as 10.0.0.1 or 10.0.0.0/24")
    text = raw.strip()
    if not text:
        raise EntryError("an entry cannot be empty")
    if len(text) > MAX_ENTRY_CHARS or not text.isascii() or any(ch.isspace() or not ch.isprintable() for ch in text):
        raise EntryError(f"'{_shown(raw)}' is not an IP address or CIDR range")
    address, slash, prefix_text = text.partition("/")
    if "%" in address:
        raise EntryError(f"'{_shown(raw)}' names an interface; list the address without the %zone part")
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        raise EntryError(f"'{_shown(raw)}' is not an IP address or CIDR range") from None
    bits = ip.max_prefixlen
    if slash:
        if not prefix_text.isdecimal() or len(prefix_text) > 3 or int(prefix_text) > bits:
            raise EntryError(f"'{_shown(raw)}' has a prefix length outside 0 to {bits}")
        prefix = int(prefix_text)
    else:
        prefix = bits
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None and prefix >= 96:
        ip, prefix = ip.ipv4_mapped, prefix - 96
    network = ipaddress.ip_network((ip, prefix), strict=False)  # host bits are dropped, as Databricks accepts 3.46.85.235/24
    if list_type == "BLOCK" and network.prefixlen == 0:
        raise EntryError(f"'{_shown(raw)}' covers every address, so a block list with it would lock everybody out")
    canonical = str(network.network_address) if network.prefixlen == network.max_prefixlen else str(network)
    return network, canonical


def normalize(entries: Any, list_type: str = "ALLOW") -> list[str]:
    """The canonical entries of a list, in the order given. EntryError for a bad or repeated entry, or for none at all; QuotaError when there are more than MAX_VALUES."""
    if not isinstance(entries, list):
        raise EntryError("ip_addresses must be a list of addresses and CIDR ranges")
    if not entries:
        raise EntryError("add at least one IP address or CIDR range")
    if len(entries) > MAX_VALUES:
        raise QuotaError(f"a list holds at most {MAX_VALUES} addresses or ranges, and all lists together hold at most {MAX_VALUES}")
    out: list[str] = []
    seen: set[str] = set()
    for raw in entries:
        _, canonical = parse_entry(raw, list_type)
        if canonical in seen:
            raise EntryError(f"'{canonical}' is listed twice")
        seen.add(canonical)
        out.append(canonical)
    return out


def parse_client(text: str | None) -> Address | None:
    """The caller's address as `app/clientip.py` hands it over (IPv4-mapped IPv6 reduced to IPv4, an interface zone dropped); None when it is not an address."""
    if not text or len(text) > 64:
        return None
    try:
        ip = ipaddress.ip_address(text.partition("%")[0])
    except ValueError:
        return None
    return ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None else ip


class NetSet:
    """A set of networks that answers `address in set` in one hash lookup per distinct prefix length, however many networks it holds."""

    __slots__ = ("_tables",)

    def __init__(self, networks: Iterable[Network]) -> None:
        tables: dict[int, dict[int, set[int]]] = {4: {}, 6: {}}
        for network in networks:
            tables[network.version].setdefault(network.prefixlen, set()).add(int(network.network_address))
        self._tables = {version: tuple((prefix, nets) for prefix, nets in sorted(table.items())) for version, table in tables.items()}

    def __contains__(self, ip: Address) -> bool:
        bits = ip.max_prefixlen
        value = int(ip)
        for prefix, nets in self._tables[ip.version]:
            shift = bits - prefix
            if (value >> shift) << shift in nets:
                return True
        return False


class Rules(NamedTuple):
    """The lists in force. `active` is False when nothing is enforced at all."""
    active: bool
    has_allow: bool
    allow: NetSet
    block: NetSet


NO_RULES = Rules(False, False, NetSet(()), NetSet(()))


def build(lists: Iterable[dict[str, Any]], enabled: bool = True) -> Rules:
    """The rules of `lists` (dicts with `list_type`, `enabled` and canonical `ip_addresses`); only enabled lists count, and none do while `enabled` is False."""
    if not enabled:
        return NO_RULES
    allow: list[Network] = []
    block: list[Network] = []
    on = False
    has_allow = False
    for item in lists:
        if not item["enabled"]:
            continue
        on = True
        target = allow if item["list_type"] == "ALLOW" else block
        has_allow = has_allow or item["list_type"] == "ALLOW"
        target.extend(parse_entry(entry, item["list_type"])[0] for entry in item["ip_addresses"])
    return Rules(on, has_allow, NetSet(allow), NetSet(block)) if on else NO_RULES


def passes(rules: Rules, client: str | None) -> bool:
    """True when a caller at `client` may use the account under `rules`."""
    if not rules.active:
        return True
    ip = parse_client(client)
    if ip is None or ip in rules.block:
        return False
    return ip in rules.allow if rules.has_allow else True
