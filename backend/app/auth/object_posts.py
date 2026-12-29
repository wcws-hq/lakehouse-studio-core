# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The requests a read-only role may send because an object's access list lets the person ask, query or comment on it.

The coarse request gate (`rbac.route_denial`) refuses every change to a person who holds neither `catalog.write` nor `sql.execute`. Databricks has levels below "edit" that
are still a POST: CAN QUERY on a serving endpoint (send requests to it), CAN RUN on a Vyx space (Genie: ask questions), CAN READ on a notebook (comment). This list is the
explicit allow-list for those requests. A request passes the gate only when it matches an entry here AND the resolver (`rbac.can_object`, the same one every route asks)
grants the entry's level on the object the request names. A person with no grant, or a grant on another object, keeps the 403 "Your role is read-only"; the route then asks
again, as it always did, so a token's scope ceiling and the 404 for an object a person cannot see still apply.

An entry never makes a route more open for someone who could already send it: it is consulted only after the gate refused. It does not cover anything that changes the
object: only asking, invoking and the caller's own chat history or comments. `scripts/check_ml_ownership.py` and `scripts/check_token_scopes.py` prove every entry.
"""
import re
from dataclasses import dataclass
from typing import Callable

from app.auth import rbac

_SEG = r"[^/]+"


@dataclass(frozen=True)
class ObjectPost:
    methods: tuple[str, ...]
    pattern: re.Pattern[str]
    kind: str
    level: str
    locate: Callable[[re.Match[str]], list[str]]  # the objects the request names; one grant of `level` on any of them lets it through (a chat names its model in the body)


def _chat_aliases(_: re.Match[str]) -> list[str]:
    """The Playground names its models in the request body, which the gate does not read: a grant on any chat endpoint lets the request reach the route, which then
    checks each model it was given."""
    from app.ai import providers
    from app.stores import ai as ai_store
    return [m["alias"] for m in ai_store.list_models() if m["kind"] == providers.CHAT and m["enabled"] and m["provider_enabled"]]


def _gateway_alias(m: re.Match[str]) -> list[str]:
    from app.stores import ai as ai_store
    row = ai_store.get_model(m.group(1))
    return [row["alias"]] if row else []


def _space(m: re.Match[str]) -> list[str]:
    """A space that exists: an unrestricted one is open to everybody at its shared level, so an id nobody made must not pass on that default."""
    from app.stores import vyx as vyx_store
    return [m.group(1)] if vyx_store.get_space(m.group(1)) else []


def _space_of_conversation(m: re.Match[str]) -> list[str]:
    from app.stores import vyx as vyx_store
    conv = vyx_store.get_conversation(m.group(1))
    return [conv["space_id"]] if conv else []


def _first(m: re.Match[str]) -> list[str]:
    return [m.group(1)]


def _p(body: str) -> re.Pattern[str]:
    return re.compile(f"^{body}$")


POSTS: tuple[ObjectPost, ...] = (
    # Playground: chat with the gateway endpoints the person may query. Conversations are private to their owner (the route enforces it); deleting one is the owner's own cleanup.
    ObjectPost(("POST",), _p(r"/api/playground/conversations"), "gateway-endpoint", "CAN_QUERY", _chat_aliases),
    ObjectPost(("POST",), _p(rf"/api/playground/conversations/{_SEG}/send"), "gateway-endpoint", "CAN_QUERY", _chat_aliases),
    ObjectPost(("DELETE",), _p(rf"/api/playground/conversations/{_SEG}"), "gateway-endpoint", "CAN_QUERY", _chat_aliases),
    ObjectPost(("DELETE",), _p(rf"/api/playground/conversations/{_SEG}/panels/\d+"), "gateway-endpoint", "CAN_QUERY", _chat_aliases),
    ObjectPost(("DELETE",), _p(rf"/api/playground/conversations/{_SEG}/panels/\d+/messages"), "gateway-endpoint", "CAN_QUERY", _chat_aliases),
    # The Query dialog of one AI Gateway endpoint (a real call through the proxy).
    ObjectPost(("POST",), _p(rf"/api/gateway/models/({_SEG})/query"), "gateway-endpoint", "CAN_QUERY", _gateway_alias),
    # Serving: the invocation URL of one endpoint.
    ObjectPost(("POST",), _p(rf"/api/serving/({_SEG})/invocations"), "serving-endpoint", "CAN_QUERY", _first),
    # Vyx: ask a question in a space and stop the answer being written. Running SQL the person typed (`/run`) is not here: it is not a question.
    ObjectPost(("POST",), _p(rf"/api/vyx/spaces/({_SEG})/chat"), "vyx-space", "CAN_RUN", _space),
    ObjectPost(("POST",), _p(rf"/api/vyx/conversations/({_SEG})/stop"), "vyx-space", "CAN_RUN", _space_of_conversation),
    # Notebooks: anyone who can read one may comment on it (Databricks: CAN READ); the author, or CAN_MANAGE, deletes a comment (the route checks which).
    ObjectPost(("POST",), _p(rf"/api/workspace/notebooks/({_SEG})/comments"), "notebook", "CAN_VIEW", _first),
    ObjectPost(("POST",), _p(rf"/api/workspace/notebooks/({_SEG})/comments/{_SEG}/resolve"), "notebook", "CAN_VIEW", _first),
    ObjectPost(("DELETE",), _p(rf"/api/workspace/notebooks/({_SEG})/comments/{_SEG}"), "notebook", "CAN_VIEW", _first),
)


def allows(pid: str, method: str, path: str) -> bool:
    """True when `method path` is on the allow-list and `pid` holds the entry's level on an object it names."""
    for entry in POSTS:
        if method not in entry.methods:
            continue
        found = entry.pattern.match(path)
        if found and any(rbac.can_object(pid, entry.kind, obj, entry.level) for obj in entry.locate(found)):
            return True
    return False
