# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The one enforcement point for AI governance. Every model call the app makes reaches the LiteLLM proxy through an httpx client built on
`GuardedTransport`, so nothing a feature, an agent or a tool does can skip the policy.

For a POST to `/v1/chat/completions` or `/v1/embeddings` the transport parses the body and, before anything is sent:
  1. resolves the policy for the current scope (`effective.resolve`) and classifies the target model (`modelclass.classify`);
  2. refuses a prompt over `data.max_prompt_chars`, and a model the policy does not allow (mode, approved connections, external gate, per-purpose route
     constraint; the gateway passes the purpose in the `x-lh-purpose` header);
  3. scans the prompt text (`dlp.py`) when the policy asks (`dlp.mode`, `apply_to`; also for the `clean_only` external gate) and then warns, redacts or
     blocks. Redaction rewrites the body and its content-length; placeholders are put back in the answer when the policy says so.
     The scan reads text parts only, so a request with image parts (`image_url`) cannot be scanned: `image_refusal` refuses it for an external model whenever the scan applies
     (redact, block, the clean-only gate); a local model, and the warn and off modes, let it through. The decision counts the images and the sealed audit payload keeps a
     placeholder (type, size, short digest) for each, never the image.
After the model answered it restores placeholders, checks the answer for leaked secrets and card numbers (flag, and mask under redact and block), reads the
token usage, and records one decision (`decisions.py`). Server-sent streams are filtered line by line, so the first token is not delayed by more than the
small hold-back windows of `dlp.StreamRestorer` and `dlp.StreamMasker`; the decision is recorded when the stream ends, is closed or fails.

A refusal is an HTTP 403 response with an OpenAI style error `{error: {message, type: "governance_blocked", code}}`, so callers' existing `status >= 400`
handling shows the message. The guard fails closed: an exception inside it refuses the call with code `governance_error`, except under an `open`
classification, where the call goes through and an audit row says the guard failed.

The preflight of one call is measured (`preflight_ms`) and stored with the decision. Prompt text is never logged.

`check_route` filters a route's models by the policy before the fallback loop, `preflight_text` is the dry run behind "Test a prompt", and `proxy_preflight`
/ `proxy_finish` apply the same checks inside the LiteLLM proxy process for calls made with a virtual key (the app's own calls carry the master key and were
already guarded by the transport, so the proxy hook skips them).
"""
import asyncio
import base64
import binascii
import copy
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

import httpx

from app.ai.governance import decisions, dlp, effective, modelclass, plain, review
from app.ai.governance.model import PolicyBody
from app.ai.governance.scope import AiScope, ai_scope, current_scope

log = logging.getLogger("uvicorn.error")

GUARDED_PATHS = frozenset({"/v1/chat/completions", "/v1/embeddings"})
PURPOSE_HEADER = "x-lh-purpose"
ERROR_TYPE = "governance_blocked"
CODE_ERROR = "governance_error"
IMAGE_CODE = "image_unscannable"  # the reason of a refusal: an image bypasses the text PII scan
IMAGE_INPUT = "image_input"  # the reason of an allowed call that carried images
RESPONSE_TEXT_CAP = 1_000_000  # sealed answer text kept for audit level full_sealed
PROVIDER_CACHE_TTL_S = 2.0
PROXY_PENDING_TTL_S = 900.0
PROXY_PENDING_MAX = 2000
Kind = Literal["chat", "embeddings"]


# ---------------------------------------------------------------- words

def _policy_name(policy: effective.Effective) -> str:
    """`Regulated` for `Regulated (no external AI)`, the whole name for a custom template."""
    return policy.template_name.split(" (")[0]


def _purpose_label(purpose: str | None) -> str:
    from app.ai.routing import PURPOSES

    return PURPOSES.get(purpose or "", {}).get("label") or (purpose or "this feature")


_SINGULAR = {
    "PERSON": "person name", "EMAIL_ADDRESS": "email address", "PHONE_NUMBER": "phone number", "CREDIT_CARD": "credit card number", "IBAN_CODE": "IBAN bank number",
    "US_SSN": "US Social Security number", "IP_ADDRESS": "IP address", "LOCATION": "location", "DATE_TIME": "date or time", "URL": "web address",
    "US_PASSPORT": "US passport number", "US_DRIVER_LICENSE": "US driver license number", "MEDICAL_LICENSE": "medical license number",
    "NRP": "nationality or group", "CRYPTO": "crypto wallet address", "UK_NHS": "UK NHS number"}
_PLURAL = {**plain.ENTITY, "DATE_TIME": "dates or times", "NRP": "nationalities or groups"}


def _count_noun(entity: str, n: int) -> str:
    """`1 email address`, `2 email addresses`. Secret shapes and custom patterns are named from the entity (`AWS_ACCESS_KEY` -> `aws access key`)."""
    if n == 1 and entity in _SINGULAR:
        return f"1 {_SINGULAR[entity]}"
    if entity in _PLURAL and n != 1:
        return f"{n} {_PLURAL[entity]}"
    name = entity.replace("_", " ").lower()
    return f"{n} {name}" if n == 1 else f"{n} {name}s"


def _describe(counts: dict[str, int]) -> str:
    """`2 email addresses and 1 credit card number`: types and counts, never values."""
    items = sorted(counts.items(), key=lambda kv: -kv[1])
    parts = [_count_noun(e, n) for e, n in items[:4]]
    if len(items) > 4:
        parts.append(f"{len(items) - 4} more kind" + ("" if len(items) == 5 else "s"))
    return " and ".join([", ".join(parts[:-1]), parts[-1]]) if len(parts) > 1 else (parts[0] if parts else "sensitive data")


# ---------------------------------------------------------------- model eligibility

_providers: dict[str, tuple[float, str | None]] = {}
_providers_lock = threading.Lock()


def _provider_of(alias: str) -> str | None:
    now = time.monotonic()
    with _providers_lock:
        hit = _providers.get(alias)
    if hit and hit[0] > now:
        return hit[1]
    from app.stores import ai as store

    model = store.get_model_by_alias(alias)
    name = model["provider_name"] if model else None
    with _providers_lock:
        if len(_providers) > 1024:
            _providers.clear()
        _providers[alias] = (now + PROVIDER_CACHE_TTL_S, name)
    return name


def _ending(label: str, explicit: bool, alias: str, what: str) -> str:
    if explicit:
        return f"The model {alias} {what}. Choose another model or ask an administrator for a different policy."
    return f"The route for {label} has no {'local ' if what == 'is not local' else ''}model the policy allows. Add one to the route or ask an administrator for a different policy."


def model_refusal(policy: effective.Effective, alias: str, mclass: str, purpose: str | None, *, explicit: bool = True) -> tuple[str, str] | None:
    """(code, plain message) when the policy does not let `alias` answer for `purpose`, else None. `explicit` is true when the caller named the model, false
    when it is one entry of a route (the message then talks about the route)."""
    body = policy.body
    p, label = _policy_name(policy), _purpose_label(purpose)
    if mclass == "external":
        if body.models.mode == "local_only":
            return "model_not_local", f"The {p} policy allows local models only. " + (
                f"The model {alias} is external. Choose a local model or ask an administrator for a different policy." if explicit else
                f"The route for {label} has no local model. Add a local model to the route or ask an administrator for a different policy.")
        if body.models.external_gate == "deny":
            return "external_denied", f"The {p} policy does not allow external models. " + (
                f"The model {alias} is external. Choose a local model or ask an administrator for a different policy." if explicit else
                f"The route for {label} has no local model. Add a local model to the route or ask an administrator for a different policy.")
        if body.models.mode == "approved_providers":
            provider = _provider_of(alias)
            if provider not in body.models.approved_providers:
                names = ", ".join(body.models.approved_providers)
                scope_text = f"local models and models from these approved connections: {names}" if names else "local models only, because no external connection is approved"
                return "provider_not_approved", f"The {p} policy allows {scope_text}. " + (
                    f"The model {alias} comes from {provider or 'a connection that is not configured'}, which is not approved. Choose another model or ask an administrator for a different policy."
                    if explicit else f"The route for {label} has no model from an approved connection. Add one to the route or ask an administrator for a different policy.")
    rule = body.routing.get(purpose or "")
    if rule is not None:
        if rule.local_only and mclass == "external":
            return "route_local_only", f"The {p} policy allows only local models for {label}. " + _ending(label, explicit, alias, "is not local")
        if rule.allowed_models is not None and alias not in rule.allowed_models:
            names = ", ".join(rule.allowed_models) or "none"
            return "route_model_not_allowed", f"The {p} policy limits {label} to these models: {names}. " + _ending(label, explicit, alias, "is not one of them")
    return None


def size_refusal(policy: effective.Effective, chars: int) -> tuple[str, str] | None:
    cap = policy.body.data.max_prompt_chars
    if cap and chars > cap:
        return "prompt_too_large", (f"The prompt has {chars:,} characters. The {_policy_name(policy)} policy limits a prompt to {cap:,} characters, so nothing was sent. "
                                    "Shorten the prompt or ask an administrator for a different policy.")
    return None


def _is_image(part: Any) -> bool:
    return isinstance(part, dict) and part.get("type") == "image_url"


def image_count(messages: Any) -> int:
    """The images (OpenAI `image_url` content parts) in chat messages."""
    if not isinstance(messages, list):
        return 0
    return sum(1 for m in messages if isinstance(m, dict) and isinstance(m.get("content"), list) for part in m["content"] if _is_image(part))


def image_refusal(policy: effective.Effective, mclass: str, images: int) -> tuple[str, str] | None:
    """(code, plain message) when a request with `images` images may not go to a model of class `mclass`, else None. The PII scan reads text only, so an image would bypass it:
    when the policy scans prompts for an external model (mode redact or block, including the clean-only gate of Confidential) no image may go there. A local model keeps the
    image on this machine, so it may see any; under warn and off the scan is advisory or absent, so images pass (and are counted in the decision)."""
    if not images or mclass != "external":
        return None
    mode, gate = _dlp_mode(policy, mclass)
    if mode not in ("redact", "block"):
        return None
    p = _policy_name(policy)
    what = ("lets only prompts without sensitive data go to an external model" if gate else
            "masks sensitive data in prompts before an external model sees them" if mode == "redact" else "blocks prompts with sensitive data")
    return IMAGE_CODE, (f"The {p} policy {what}, but that check reads text only, so an image would bypass it and nothing was sent. "
                        "Use a local model for images, remove the image, or ask an administrator for a different policy.")


def _image_placeholder(part: dict[str, Any]) -> dict[str, Any]:
    """What an audit record keeps of an image part: its type, size and a short digest, never its content (nor a web address, which could carry a secret)."""
    spec = part.get("image_url")
    url = spec.get("url") if isinstance(spec, dict) else spec
    media = size = digest = None
    if isinstance(url, str) and url[:5].lower() == "data:":
        head, _, payload = url.partition(",")
        media = head[5:].split(";")[0] or None
        try:
            raw = base64.b64decode(payload)
        except (binascii.Error, ValueError):
            raw = None
        if raw is not None:
            size, digest = len(raw), hashlib.sha256(raw).hexdigest()[:16]
    return {"type": "image", "media_type": media, "bytes": size, "sha256": digest}


def _sealed_copy(messages: Any) -> Any:
    """A copy of the chat messages for the sealed audit payload with every image part replaced by its placeholder."""
    if not isinstance(messages, list):
        return copy.deepcopy(messages)
    out = []
    for m in messages:
        if isinstance(m, dict) and isinstance(m.get("content"), list) and any(_is_image(p) for p in m["content"]):
            out.append({**{k: copy.deepcopy(v) for k, v in m.items() if k != "content"}, "content": [_image_placeholder(p) if _is_image(p) else copy.deepcopy(p) for p in m["content"]]})
        else:
            out.append(copy.deepcopy(m))
    return out


def _caller() -> tuple[str | None, str]:
    from app.governance.context import current_principal

    p = current_principal()
    return p.get("id"), p.get("username") or "anonymous"


def check_route(purpose: str, candidates: list[str], *, explicit: bool = False) -> list[str]:
    """The candidates the current policy lets answer for `purpose`, in their order. Raises GatewayError with a plain message when none remains (and records
    a `refused_model` decision). `explicit` is true when the caller named one model instead of using the route."""
    policy = effective.resolve()
    kept: list[str] = []
    first: tuple[str, str] | None = None
    for alias in candidates:
        refusal = model_refusal(policy, alias, modelclass.classify(alias), purpose, explicit=explicit)
        if refusal is None:
            kept.append(alias)
        elif first is None:
            first = refusal
    if kept or first is None:
        return kept
    from app.ai.gateway import GovernanceBlocked

    user_id, username = _caller()
    scope = current_scope()
    decisions.record(decisions.Decision(
        decision="refused_model", user_id=user_id, username=username, source=None, purpose=purpose, model=candidates[0] if candidates else None,
        model_class=modelclass.classify(candidates[0]) if candidates else None, template_id=policy.template_id, template_name=policy.template_name,
        template_version=policy.version, policy_source=policy.source, scope={k: v for k, v in vars(scope).items() if v}, reasons=[first[0]],
        audit_level=policy.body.audit_level, review=policy.body.review == "queue", events=["refused_model"]))
    raise GovernanceBlocked(first[1])  # a policy refusal, like the guard's own: callers must not retry it


def check_images(alias: str, images: int, *, purpose: str | None, source: str) -> None:
    """The statement-level check of a request that carries images for the model `alias` (the SQL functions call it before a file is read): the model rules of the policy, then
    `image_refusal`. A refusal is recorded as a decision (a count of images, no content) and raised as GovernanceBlocked with the policy's own words. The guard applies the same
    two checks to every request it sees, so this one only lets a statement fail once and early."""
    from app.ai.gateway import GovernanceBlocked

    with ai_scope(endpoint=alias) as scope:
        policy = effective.resolve(scope)
    mclass = modelclass.classify(alias)
    decision, refusal = "refused_model", model_refusal(policy, alias, mclass, purpose)
    if refusal is None:
        decision, refusal = "blocked", image_refusal(policy, mclass, images)
    if refusal is None:
        return
    user_id, username = _caller()
    decisions.record(decisions.Decision(
        decision=decision, user_id=user_id, username=username, source=source, purpose=purpose, model=alias, model_class=mclass, template_id=policy.template_id,
        template_name=policy.template_name, template_version=policy.version, policy_source=policy.source, scope={k: v for k, v in vars(scope).items() if v}, reasons=[refusal[0]],
        entity_counts={"images": images}, audit_level=policy.body.audit_level, review=policy.body.review == "queue", events=[decision]))
    raise GovernanceBlocked(refusal[1])


# ---------------------------------------------------------------- request body slots

@dataclass
class _Slots:
    texts: list[str] = field(default_factory=list)
    refs: list[tuple[Any, Any]] = field(default_factory=list)
    finals: list[Callable[[], None]] = field(default_factory=list)

    def add(self, container: Any, key: Any) -> None:
        value = container[key]
        if isinstance(value, str) and value:
            self.texts.append(value)
            self.refs.append((container, key))

    def apply(self, new_texts: list[str]) -> None:
        for (container, key), text in zip(self.refs, new_texts):
            container[key] = text
        for fn in self.finals:
            fn()


def _json_leaves(slots: _Slots, node: Any, container: Any, key: Any) -> None:
    """Every string inside parsed tool-call arguments, so redaction works on values and keeps the JSON valid."""
    if isinstance(node, str):
        slots.add(container, key)
    elif isinstance(node, dict):
        for k in node:
            _json_leaves(slots, node[k], node, k)
    elif isinstance(node, list):
        for i in range(len(node)):
            _json_leaves(slots, node[i], node, i)


def _message_slots(slots: _Slots, message: dict[str, Any]) -> None:
    content = message.get("content")
    if isinstance(content, str):
        slots.add(message, "content")
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                slots.add(part, "text")
    for call in message.get("tool_calls") or []:
        fn = call.get("function") if isinstance(call, dict) else None
        raw = fn.get("arguments") if isinstance(fn, dict) else None
        if isinstance(raw, str) and raw:
            try:
                parsed = json.loads(raw)
            except ValueError:
                slots.add(fn, "arguments")
                continue
            holder = {"v": parsed}
            _json_leaves(slots, parsed, holder, "v")
            slots.finals.append(lambda fn=fn, holder=holder: fn.__setitem__("arguments", json.dumps(holder["v"], ensure_ascii=False)))


def _slots(body: dict[str, Any], kind: Kind) -> _Slots:
    slots = _Slots()
    if kind == "chat":
        for m in body.get("messages") or []:
            if isinstance(m, dict):
                _message_slots(slots, m)
    else:
        value = body.get("input")
        if isinstance(value, str):
            slots.add(body, "input")
        elif isinstance(value, list):
            for i, v in enumerate(value):
                if isinstance(v, str):
                    slots.add(value, i)
    return slots


HASH_IGNORED = frozenset({"model", "metadata", "proxy_server_request", "secret_fields", "litellm_call_id", "litellm_logging_obj"})  # the model, call labels, and what the proxy adds per call


def prompt_hash(body: dict[str, Any]) -> str:
    """sha256 of the body as sent, without the model name, the call metadata and the fields the LiteLLM proxy adds to every call (a call id, the raw headers, its
    logging object): the same prompt sent to another model of the route, by another feature label, or again through the proxy has the same hash (review
    exceptions). A value JSON cannot hold is hashed as its type name, so a field the proxy adds later cannot make a call unguardable."""
    canon = json.dumps({k: v for k, v in body.items() if k not in HASH_IGNORED}, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                       default=lambda o: type(o).__name__)
    return hashlib.sha256(canon.encode()).hexdigest()


# ---------------------------------------------------------------- the verdict of one call

@dataclass
class Verdict:
    decision: str  # allowed | warned | redacted | blocked | refused_model
    code: str | None = None  # the reason code of a refusal
    message: str | None = None
    reasons: list[str] = field(default_factory=list)
    entity_counts: dict[str, int] = field(default_factory=dict)
    mapping: dict[str, str] = field(default_factory=dict)  # placeholder -> original value, kept in memory for this call only
    findings: list[list[dlp.Finding]] = field(default_factory=list)
    new_texts: list[str] | None = None

    @property
    def refused(self) -> bool:
        return self.decision in ("blocked", "refused_model")


def _dlp_mode(policy: effective.Effective, mclass: str) -> tuple[str, bool]:
    """(mode that applies to a prompt for this model class, whether the external clean-only gate forced it to block)."""
    rules = policy.body.dlp
    mode = rules.mode if rules.apply_to == "all" or mclass == "external" else "off"
    if policy.body.models.external_gate == "clean_only" and mclass == "external" and mode in ("off", "warn"):
        return "block", True  # a prompt may only leave when it holds nothing sensitive, and nothing is redacted here
    return mode, False


def _decide_dlp(policy: effective.Effective, mode: str, gate: bool, kind: Kind, texts: list[str], findings: list[list[dlp.Finding]]) -> Verdict:
    flat = [f for fs in findings for f in fs]
    if not flat:
        return Verdict("allowed", findings=findings)
    counts = dlp.count_entities(flat)
    p = _policy_name(policy)
    if mode == "warn":
        return Verdict("warned", reasons=["dlp_warned"], entity_counts=counts, findings=findings)
    if mode == "redact":
        new_texts, mapping = dlp.redact(texts, findings)
        restore = policy.body.dlp.restore_placeholders and kind == "chat"
        return Verdict("redacted", reasons=["dlp_redacted"], entity_counts=counts, findings=findings, new_texts=new_texts, mapping=mapping if restore else {})
    code = "external_clean_only" if gate else "dlp_blocked"
    what = _describe(counts)
    message = (f"The prompt contains {what}. The {p} policy lets only prompts without sensitive data go to an external model, so nothing was sent. Remove it or use a local model."
               if gate else f"The prompt contains {what}. The {p} policy blocks prompts with sensitive data, so nothing was sent to the model. Remove it and try again.")
    return Verdict("blocked", code=code, message=message, reasons=[code], entity_counts=counts, findings=findings)


# ---------------------------------------------------------------- one guarded call

_detectors: dict[tuple[str, int], dlp.Detector] = {}


def _detector(policy: effective.Effective) -> dlp.Detector:
    """The detector of a stored policy version (a version is immutable, so (template, version) names its rules)."""
    key = (policy.template_id, policy.version)
    found = _detectors.get(key)
    if found is None:
        if len(_detectors) >= dlp.DETECTOR_CACHE_SIZE:
            _detectors.clear()
        found = _detectors[key] = dlp.detector_for(policy.body.dlp)
    return found


def prewarm() -> None:
    """At startup, build the detector of the workspace policy so the first call does not pay for loading the PII analyzer. Never raises: a failure here only
    means the first guarded call builds it (and reports the reason itself)."""
    try:
        _detector(effective.resolve(AiScope()))
    except Exception:  # noqa: BLE001 - startup must not depend on the policy store or the analyzer
        log.warning("could not prewarm the AI guard", exc_info=True)


class Guarded:
    """Everything known about one call while it is guarded; `finish()` records its decision exactly once."""

    def __init__(self, body: dict[str, Any], kind: Kind, *, purpose: str | None, scope: AiScope, caller: tuple[str | None, str], started: float,
                 source: str | None = None) -> None:
        self.body, self.kind, self.purpose, self.scope, self.started = body, kind, purpose, scope, started
        self.user_id, self.username = caller
        self.policy = effective.resolve(scope)
        self.alias = str(body.get("model") or "")
        self.mclass = modelclass.classify(self.alias) if self.alias else "external"
        meta = body.get("metadata")
        self.source = source or (meta.get("source") if isinstance(meta, dict) and isinstance(meta.get("source"), str) else None) or ("agent" if scope.agent else "unknown")
        self.slots = _slots(body, kind)
        self.chars = sum(len(t) for t in self.slots.texts)
        rules = self.policy.body.dlp
        self.mode, self.gate = _dlp_mode(self.policy, self.mclass)
        self.detector = _detector(self.policy) if (self.mode != "off" or (rules.scan_responses and (rules.secrets or rules.credit_cards))) else None
        self.verdict = Verdict("allowed")
        self.images = image_count(body.get("messages")) if kind == "chat" else 0
        self.original = (_sealed_copy(body.get("messages")) if kind == "chat" else copy.deepcopy(body.get("input"))) if self.policy.body.audit_level == "full_sealed" else None
        self.incoming_hash: str | None = None
        self.final_hash: str | None = None
        self.preflight_ms = 0.0
        self.tokens: tuple[int | None, int | None] = (None, None)
        self.response_parts: list[str] = []
        self.response_chars = 0
        self.leaks: dict[str, int] = {}
        self.extra_reasons: list[str] = []
        self._known: str | None = None
        self._done = False

    # ---- before the model
    def pre_refusal(self) -> Verdict | None:
        """Model eligibility, images the text scan cannot read, and the size cap: no scan needed."""
        refused = model_refusal(self.policy, self.alias, self.mclass, self.purpose)
        if refused:
            return Verdict("refused_model", refused[0], refused[1], [refused[0]])
        refused = image_refusal(self.policy, self.mclass, self.images)
        if refused:
            return Verdict("blocked", refused[0], refused[1], [refused[0]], entity_counts={"images": self.images})
        refused = size_refusal(self.policy, self.chars)
        if refused:
            return Verdict("blocked", refused[0], refused[1], [refused[0]])
        return None

    @property
    def scans_prompt(self) -> bool:
        return self.mode != "off" and self.detector is not None and bool(self.slots.texts)

    def decide(self, findings: list[list[dlp.Finding]]) -> None:
        self.verdict = _decide_dlp(self.policy, self.mode, self.gate, self.kind, self.slots.texts, findings)

    def try_exception(self) -> bool:
        """A reviewer approved this exact prompt after a block: let it through once. Returns True when the exception was spent."""
        if not (self.verdict.decision == "blocked" and self.policy.body.review == "queue" and self.user_id):
            return False
        self.incoming_hash = self.incoming_hash or prompt_hash(self.body)
        if review.consume_exception(self.incoming_hash, self.user_id):
            self.verdict = Verdict("allowed", reasons=[review.EXCEPTION_REASON], entity_counts=self.verdict.entity_counts)
            return True
        return False

    def rewrite(self) -> bool:
        """Apply a redaction to the body. True when the body changed."""
        if self.verdict.new_texts is None:
            return False
        self.slots.apply(self.verdict.new_texts)
        return True

    # ---- the decision
    def _payload(self) -> dict[str, Any] | None:
        if self.policy.body.audit_level != "full_sealed":
            return None
        return {"prompt": self.original, "response": "".join(self.response_parts) or None}

    def finish(self, *, status: int | None = None, failure: str | None = None) -> None:
        """Record the decision of this call. Safe to call again: only the first call records."""
        if self._done:
            return
        self._done = True
        v = self.verdict
        decision, reasons, counts, events = v.decision, list(v.reasons) + self.extra_reasons, dict(v.entity_counts), []
        if self.images:
            counts["images"] = self.images  # how many images the call carried, never what was in them
            if not v.refused:
                reasons.append(IMAGE_INPUT)
        if decision == "redacted":
            events.append("redacted")
        elif decision in ("blocked", "refused_model"):
            events.append(decision)
        if self.leaks and not v.refused:
            decision = "leak_flagged"
            reasons.append("response_leak")
            counts.update({f"response:{k}": n for k, n in self.leaks.items()})
            events.append("leak_flagged")
        if status is not None and status >= 400 and not v.refused:
            reasons.append(f"upstream_error_{status}")
        if failure:
            reasons.append(failure)
            if failure == "guard_error_fail_open":
                events.append("error")
        scope = {k: val for k, val in vars(self.scope).items() if val}
        h = self.incoming_hash if v.refused else (self.final_hash or self.incoming_hash)
        decisions.record(decisions.Decision(
            decision=decision, user_id=self.user_id, username=self.username, source=self.source, purpose=self.purpose, call=self.kind, model=self.alias or None,
            model_class=self.mclass, template_id=self.policy.template_id, template_name=self.policy.template_name, template_version=self.policy.version,
            policy_source=self.policy.source, scope=scope, reasons=reasons, entity_counts=counts, latency_ms=round((time.perf_counter() - self.started) * 1000),
            preflight_ms=round(self.preflight_ms, 3), tokens_in=self.tokens[0], tokens_out=self.tokens[1], prompt_hash=h, audit_level=self.policy.body.audit_level,
            review=self.policy.body.review == "queue", events=events, payload=self._payload()))

    # ---- after the model
    @property
    def known(self) -> str:
        """The text that was sent to the model: a secret or card number the answer repeats from it is the user's own value, not a leak."""
        if self._known is None:
            self._known = "\n".join(self.verdict.new_texts if self.verdict.new_texts is not None else self.slots.texts)
        return self._known

    def response_rules(self) -> bool:
        return self.detector is not None and self.policy.body.dlp.scan_responses

    def set_usage(self, usage: Any) -> None:
        if isinstance(usage, dict):
            self.tokens = (usage.get("prompt_tokens"), usage.get("completion_tokens"))

    def keep(self, text: str) -> None:
        if self.policy.body.audit_level == "full_sealed" and self.response_chars < RESPONSE_TEXT_CAP:
            self.response_parts.append(text)
            self.response_chars += len(text)


def stage_one(body: dict[str, Any], kind: Kind, *, purpose: str | None, scope: AiScope, caller: tuple[str | None, str], started: float,
              source: str | None = None) -> Guarded:
    g = Guarded(body, kind, purpose=purpose, scope=scope, caller=caller, started=started, source=source)
    refused = g.pre_refusal()
    if refused:
        g.incoming_hash = prompt_hash(body)
        g.verdict = refused
    return g


def _seal_up(g: Guarded) -> bool:
    """After the scan: True when the call may go on (its body may have been rewritten)."""
    if g.verdict.decision == "blocked":
        g.incoming_hash = prompt_hash(g.body)
        return False
    g.rewrite()
    g.final_hash = prompt_hash(g.body)
    return True


# ---------------------------------------------------------------- response post-processing (non-stream)

def _restore_args(fn: dict[str, Any], mapping: dict[str, str]) -> None:
    raw = fn.get("arguments")
    if isinstance(raw, str) and mapping:
        escaped = {k: json.dumps(v)[1:-1] for k, v in mapping.items()}
        fn["arguments"] = dlp.restore(raw, escaped)


def postprocess_chat(g: Guarded, data: dict[str, Any]) -> None:
    """Scan, mask and restore the answer of a non-streaming chat completion in place, and read its usage."""
    g.set_usage(data.get("usage"))
    rules = g.policy.body.dlp
    mapping = g.verdict.mapping if rules.restore_placeholders else {}
    for choice in data.get("choices") or []:
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str) and content:
            if g.response_rules():
                found = g.detector.scan_response(content, g.known)  # type: ignore[union-attr]
                if found:
                    for k, n in dlp.count_entities(found).items():
                        g.leaks[k] = g.leaks.get(k, 0) + n
                    if rules.mode in ("redact", "block"):
                        content = dlp.mask(content, found)
            content = dlp.restore(content, mapping)
            message["content"] = content
            g.keep(content)
        for call in message.get("tool_calls") or []:
            fn = call.get("function") if isinstance(call, dict) else None
            if isinstance(fn, dict):
                _restore_args(fn, mapping)


# ---------------------------------------------------------------- streaming

class _ChoiceState:
    """The per-choice pipeline of a streamed answer: scan or mask the raw text, then restore placeholders."""

    def __init__(self, g: Guarded) -> None:
        rules = g.policy.body.dlp
        self.masker = self.scanner = self.restorer = None
        if g.response_rules():
            if rules.mode in ("redact", "block"):
                self.masker = dlp.StreamMasker(g.detector, g.known)  # type: ignore[arg-type]
            else:
                self.scanner = dlp.StreamScanner(g.detector, g.known)  # type: ignore[arg-type]
        mapping = g.verdict.mapping if rules.restore_placeholders else {}
        self.mapping = mapping
        self.restorer = dlp.StreamRestorer(mapping) if mapping else None
        self.tools: dict[int, dlp.StreamRestorer] = {}

    def feed(self, text: str) -> str:
        if self.masker:
            text = self.masker.feed(text)
        elif self.scanner:
            self.scanner.feed(text)
        return self.restorer.feed(text) if self.restorer else text

    def flush(self) -> str:
        tail = ""
        if self.masker:
            tail = self.masker.flush()
        elif self.scanner:
            self.scanner.flush()
        if self.restorer:
            return self.restorer.feed(tail) + self.restorer.flush()
        return tail

    def tool(self, index: int) -> dlp.StreamRestorer:
        r = self.tools.get(index)
        if r is None:
            r = self.tools[index] = dlp.StreamRestorer(self.mapping, json_escape=True)
        return r

    def findings(self) -> list[dlp.Finding]:
        return list((self.masker or self.scanner).findings) if (self.masker or self.scanner) else []


class _SseGuard(httpx.AsyncByteStream):
    """The body of a streamed chat completion, filtered line by line. Yields decoded bytes (the headers say no content-encoding)."""

    def __init__(self, response: httpx.Response, g: Guarded) -> None:
        self._response = response
        self._g = g
        self._states: dict[int, _ChoiceState] = {}
        self._tail_meta: dict[str, Any] = {}

    def _state(self, index: int) -> _ChoiceState:
        st = self._states.get(index)
        if st is None:
            st = self._states[index] = _ChoiceState(self._g)
        return st

    def _chunk(self, chunk: dict[str, Any]) -> None:
        g = self._g
        if chunk.get("usage"):
            g.set_usage(chunk["usage"])
        for k in ("id", "object", "created", "model"):
            if k in chunk:
                self._tail_meta[k] = chunk[k]
        for choice in chunk.get("choices") or []:
            index = choice.get("index") or 0
            st = self._state(index)
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                delta = choice["delta"] = {}
            finishing = choice.get("finish_reason") is not None
            content = delta.get("content")
            if isinstance(content, str) or finishing:
                out = st.feed(content or "") + (st.flush() if finishing else "")
                if isinstance(content, str) or out:
                    delta["content"] = out
                    g.keep(out)
            pieces = delta.get("tool_calls") or []
            for piece in pieces:
                fn = piece.get("function") if isinstance(piece, dict) else None
                if isinstance(fn, dict) and isinstance(fn.get("arguments"), str) and st.mapping:
                    fn["arguments"] = st.tool(piece.get("index") or 0).feed(fn["arguments"])
            if finishing and st.mapping:
                for tool_index, restorer in st.tools.items():
                    rest = restorer.flush()
                    if rest:
                        pieces.append({"index": tool_index, "function": {"arguments": rest}})
                        delta["tool_calls"] = pieces

    def _flush_all(self) -> bytes:
        """A final chunk with whatever the hold-back windows still hold (a stream that ended without a finish reason)."""
        choices = []
        for index, st in self._states.items():
            tail = st.flush()
            if tail:
                self._g.keep(tail)
                choices.append({"index": index, "delta": {"content": tail}, "finish_reason": None})
        if not choices:
            return b""
        chunk = {"object": "chat.completion.chunk", **self._tail_meta, "choices": choices}
        return b"data: " + json.dumps(chunk, ensure_ascii=False).encode() + b"\n\n"

    def _line(self, line: bytes) -> bytes:
        stripped = line.strip()
        if not stripped.startswith(b"data:"):
            return line
        payload = stripped[5:].strip()
        eol = line[len(line.rstrip(b"\r\n")):]
        if payload == b"[DONE]":
            return self._flush_all() + line
        try:
            chunk = json.loads(payload)
        except ValueError:
            return line
        if not isinstance(chunk, dict):
            return line
        self._chunk(chunk)
        return b"data: " + json.dumps(chunk, ensure_ascii=False).encode() + eol

    async def __aiter__(self):
        buf = b""
        try:
            async for part in self._response.aiter_bytes():
                buf += part
                while (i := buf.find(b"\n")) != -1:
                    line, buf = buf[:i + 1], buf[i + 1:]
                    out = self._line(line)
                    if out:
                        yield out
            if buf:
                yield self._line(buf)
            tail = self._flush_all()
            if tail:
                yield tail
        except httpx.HTTPError:
            self._g.extra_reasons.append("upstream_stream_error")
            raise
        except Exception as e:  # noqa: BLE001 - a bug while filtering: the rest of the answer is not passed on unchecked
            log.error("AI guard failed while filtering a stream: %s", type(e).__name__)
            self._g.extra_reasons.append(CODE_ERROR)
            raise httpx.ReadError("The AI governance check failed while the answer was streaming.") from e
        finally:
            self._finish()

    def _finish(self) -> None:
        g = self._g
        for st in self._states.values():
            for k, n in dlp.count_entities(st.findings()).items():
                g.leaks[k] = g.leaks.get(k, 0) + n
        g.finish()

    async def aclose(self) -> None:
        try:
            await self._response.aclose()
        finally:
            self._finish()


# ---------------------------------------------------------------- the transport

def _refusal_response(request: httpx.Request, message: str, code: str) -> httpx.Response:
    body = json.dumps({"error": {"message": message, "type": ERROR_TYPE, "code": code}}).encode()
    return httpx.Response(403, headers={"content-type": "application/json"}, content=body, request=request)


def _clean_headers(headers: httpx.Headers, *, drop: tuple[str, ...]) -> list[tuple[str, str]]:
    return [(k, v) for k, v in headers.multi_items() if k.lower() not in drop]


class GuardedTransport(httpx.AsyncBaseTransport):
    """An `httpx.AsyncHTTPTransport` that applies the AI governance policy to calls to the model proxy (see the module docstring)."""

    def __init__(self, **kwargs: Any) -> None:
        self._inner = httpx.AsyncHTTPTransport(**kwargs)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST" or request.url.path not in GUARDED_PATHS:
            return await self._inner.handle_async_request(request)
        started = time.perf_counter()
        raw = await request.aread()
        try:
            body = json.loads(raw)
        except ValueError:
            return await self._inner.handle_async_request(request)  # not JSON: the proxy refuses it itself
        if not isinstance(body, dict):
            return await self._inner.handle_async_request(request)
        kind: Kind = "chat" if request.url.path.endswith("/chat/completions") else "embeddings"
        purpose = request.headers.get(PURPOSE_HEADER)
        scope = current_scope()
        g: Guarded | None = None
        try:
            g = stage_one(body, kind, purpose=purpose, scope=scope, caller=_caller(), started=started)
            if not g.verdict.refused and g.scans_prompt:
                findings = await g.detector.ascan(g.slots.texts)  # type: ignore[union-attr]
                g.decide(findings)
                if g.verdict.decision == "blocked" and g.policy.body.review == "queue":
                    await asyncio.to_thread(g.try_exception)
            if g.verdict.refused or not _seal_up(g):
                g.preflight_ms = (time.perf_counter() - started) * 1000
                g.finish()
                return _refusal_response(request, g.verdict.message or "", g.verdict.code or CODE_ERROR)
        except Exception as e:  # noqa: BLE001 - fail closed (see below); only the exception type is logged, never its text, which may hold prompt text
            log.error("AI guard failed: %s", type(e).__name__)
            return await self._on_error(request, raw, body, g, kind, purpose, scope, started)
        g.preflight_ms = (time.perf_counter() - started) * 1000
        forwarded = httpx.Request("POST", request.url, headers=_clean_headers(request.headers, drop=("content-length", PURPOSE_HEADER)),
                                  content=json.dumps(body, ensure_ascii=False).encode() if g.verdict.new_texts is not None else raw, extensions=request.extensions)
        try:
            response = await self._inner.handle_async_request(forwarded)
        except BaseException:
            g.extra_reasons.append("upstream_unreachable")
            g.finish()
            raise
        return await self._after(g, response, forwarded)

    async def _on_error(self, request: httpx.Request, raw: bytes, body: dict[str, Any], g: Guarded | None, kind: Kind, purpose: str | None, scope: AiScope,
                        started: float) -> httpx.Response:
        try:
            policy = g.policy if g else effective.resolve(scope)
            is_open = policy.body.classification == "open"
        except Exception:  # noqa: BLE001
            policy, is_open = None, False
        user_id, username = None, "unknown"
        try:
            user_id, username = _caller()
        except Exception:  # noqa: BLE001
            pass
        reasons = ["guard_error_fail_open" if is_open else CODE_ERROR]
        decisions.record(decisions.Decision(
            decision="warned" if is_open else "blocked", user_id=user_id, username=username, source=g.source if g else None, purpose=purpose, call=kind,
            model=str(body.get("model") or "") or None, template_id=policy.template_id if policy else None, template_name=policy.template_name if policy else None,
            template_version=policy.version if policy else None, policy_source=policy.source if policy else None, scope={k: v for k, v in vars(scope).items() if v},
            reasons=reasons, latency_ms=round((time.perf_counter() - started) * 1000), audit_level="metadata", events=["error"] if is_open else ["blocked"]))
        if is_open:
            fwd = httpx.Request("POST", request.url, headers=_clean_headers(request.headers, drop=("content-length", PURPOSE_HEADER)), content=raw, extensions=request.extensions)
            return await self._inner.handle_async_request(fwd)
        return _refusal_response(request, "The AI governance check failed, so nothing was sent to the model. Try again. If it keeps happening, ask an administrator.", CODE_ERROR)

    async def _after(self, g: Guarded, response: httpx.Response, request: httpx.Request) -> httpx.Response:
        if response.status_code >= 400:
            g.finish(status=response.status_code)
            return response
        try:
            if g.kind == "embeddings":
                raw = await response.aread()
                try:
                    g.set_usage(json.loads(raw).get("usage"))
                except (ValueError, AttributeError):
                    pass
                g.finish()
                return response
            if response.headers.get("content-type", "").startswith("text/event-stream"):
                headers = _clean_headers(response.headers, drop=("content-length", "content-encoding"))
                return httpx.Response(response.status_code, headers=headers, stream=_SseGuard(response, g), extensions=response.extensions, request=request)
            raw = await response.aread()
            try:
                data = json.loads(raw)
            except ValueError:
                g.finish()
                return response
            if isinstance(data, dict):
                if len(raw) > dlp.INLINE_SCAN_CHARS:
                    await asyncio.to_thread(postprocess_chat, g, data)
                else:
                    postprocess_chat(g, data)
            g.finish()
            headers = _clean_headers(response.headers, drop=("content-length", "content-encoding"))
            return httpx.Response(response.status_code, headers=headers, content=json.dumps(data, ensure_ascii=False).encode(), extensions=response.extensions, request=request)
        except Exception as e:  # noqa: BLE001 - an answer that could not be checked is not handed on
            log.error("AI guard failed on a response: %s", type(e).__name__)
            g.extra_reasons.append(CODE_ERROR)
            g.finish()
            if g.policy.body.classification == "open":
                return response
            return _refusal_response(request, "The AI governance check of the answer failed, so the answer was not delivered. Try again. If it keeps happening, ask an administrator.", CODE_ERROR)


# ---------------------------------------------------------------- dry run ("Test a prompt")

def _model_table(policy: effective.Effective, purpose: str | None) -> list[dict[str, Any]]:
    from app.ai import providers
    from app.stores import ai as store

    out = []
    for m in store.list_models():
        if not (m["enabled"] and m["provider_enabled"] and m["kind"] == providers.CHAT):
            continue
        mclass = modelclass.classify(m["alias"])
        refusal = model_refusal(policy, m["alias"], mclass, purpose)
        out.append({"alias": m["alias"], "class": mclass, "provider": m["provider_name"], "eligible": refusal is None, "reason": refusal[1] if refusal else None})
    return out


def preflight_text(texts: list[str], *, policy: effective.Effective | None = None, model: str | None = None, purpose: str | None = None) -> dict[str, Any]:
    """What the guard would do with a prompt, without calling a model. `decision` is allow, warn, redact or block. Findings carry spans and scores only;
    the redacted texts show the prompt as the model would receive it. With no `model` the prompt is judged as if it went to an external model."""
    policy = policy or effective.resolve()
    mclass = modelclass.classify(model) if model else "external"
    reasons: list[str] = []
    messages: list[str] = []
    decision = "allow"
    refused = model_refusal(policy, model, mclass, purpose) if model else None
    if refused:
        reasons.append(refused[0])
        messages.append(refused[1])
        decision = "block"
    size = size_refusal(policy, sum(len(t) for t in texts))
    if size:
        reasons.append(size[0])
        messages.append(size[1])
        decision = "block"
    mode, gate = _dlp_mode(policy, mclass)
    findings: list[list[dlp.Finding]] = [[] for _ in texts]
    redacted: list[str] | None = None
    if mode != "off" and any(texts):
        findings = dlp.detector_for(policy.body.dlp).scan_all(texts)
        verdict = _decide_dlp(policy, mode, gate, "chat", texts, findings)
        if verdict.decision != "allowed":
            reasons += verdict.reasons
            if verdict.message:
                messages.append(verdict.message)
            decision = {"warned": "warn", "redacted": "redact", "blocked": "block"}[verdict.decision] if decision != "block" else decision
            redacted = verdict.new_texts
    counts = dlp.count_entities(f for fs in findings for f in fs)
    return {
        "decision": decision, "reasons": reasons, "messages": messages, "model": model, "model_class": mclass if model else None,
        "findings": [{"text_index": i, "entity": f.entity, "start": f.start, "end": f.end, "score": f.score} for i, fs in enumerate(findings) for f in fs],
        "entity_counts": counts, "redacted_texts": redacted if redacted is not None else (texts if decision != "block" else None),
        "models": _model_table(policy, purpose),
        "policy": {"template_id": policy.template_id, "template": policy.template_name, "version": policy.version, "source": policy.source,
                   "classification": policy.body.classification, "summary": plain.summarize(policy.body)}}


# ---------------------------------------------------------------- inside the LiteLLM proxy (virtual keys)

@dataclass
class ProxyOutcome:
    refusal: tuple[str, str] | None = None  # (code, message)
    token: str | None = None  # key of the pending call, for `proxy_finish`


_pending: dict[str, tuple[float, Guarded]] = {}
_pending_lock = threading.Lock()


def proxy_preflight(data: dict[str, Any], *, kind: Kind, user_id: str | None, username: str, token: str) -> ProxyOutcome:
    """The same checks as the transport, for a call made with a virtual key inside the proxy process. Synchronous (the hook runs it on a worker thread).
    Redaction rewrites `data` in place. `token` is a random id the hook also stores in the request metadata, to find the call again when the answer is there."""
    started = time.perf_counter()
    alias = str(data.get("model") or "")
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    g: Guarded | None = None
    try:
        g = stage_one(data, kind, purpose=None, scope=AiScope(endpoint=alias or None), caller=(user_id, username), started=started)
        if not g.verdict.refused and g.scans_prompt:
            g.decide(g.detector.scan_all(g.slots.texts))  # type: ignore[union-attr]
            g.try_exception()
        if g.verdict.refused or not _seal_up(g):
            g.preflight_ms = (time.perf_counter() - started) * 1000
            g.finish()
            return ProxyOutcome(refusal=(g.verdict.code or CODE_ERROR, g.verdict.message or ""))
    except Exception as e:  # noqa: BLE001 - fail closed, as in the transport
        log.error("AI guard failed in the proxy: %s", type(e).__name__)
        if g is not None and g.policy.body.classification == "open":
            return ProxyOutcome()
        return ProxyOutcome(refusal=(CODE_ERROR, "The AI governance check failed, so nothing was sent to the model. Try again. If it keeps happening, ask an administrator."))
    g.preflight_ms = (time.perf_counter() - started) * 1000
    g.source = (meta or {}).get("source") or "api-key"
    with _pending_lock:
        now = time.monotonic()
        for k in [k for k, (t, _) in _pending.items() if t < now - PROXY_PENDING_TTL_S]:
            _pending.pop(k)
        if len(_pending) >= PROXY_PENDING_MAX:
            _pending.pop(next(iter(_pending)))
        _pending[token] = (now, g)
    return ProxyOutcome(token=token)


def proxy_finish(token: str, response: dict[str, Any] | None) -> None:
    """After the proxy answered: restore placeholders and scan the answer (a non-streaming chat completion as a dict, `response` mutated in place), then
    record the decision. `None` records the decision without an answer (a failed call)."""
    with _pending_lock:
        found = _pending.pop(token, None)
    if found is None:
        return
    g = found[1]
    try:
        if response is not None and g.kind == "chat":
            postprocess_chat(g, response)
        elif response is not None:
            g.set_usage(response.get("usage"))
    except Exception as e:  # noqa: BLE001
        log.error("AI guard failed on a proxy response: %s", type(e).__name__)
        g.extra_reasons.append(CODE_ERROR)
    g.finish()


def proxy_stream_state(token: str) -> Guarded | None:
    with _pending_lock:
        found = _pending.get(token)
    return found[1] if found else None


def proxy_stream_filter(token: str) -> "ProxyStream | None":
    """A stateful filter for the chunks of a streamed answer of a pending call, or None when the call is not guarded."""
    g = proxy_stream_state(token)
    return ProxyStream(token, g) if g is not None else None


class ProxyStream:
    """Chunk by chunk restore and scan for a streamed answer inside the proxy. `feed(index, text)` returns the text to pass on; `finish(index)` returns the
    tail still held for that choice at the end; `close()` records the decision."""

    def __init__(self, token: str, g: Guarded) -> None:
        self._token, self._g = token, g
        self._states: dict[int, _ChoiceState] = {}

    def _state(self, index: int) -> _ChoiceState:
        st = self._states.get(index)
        if st is None:
            st = self._states[index] = _ChoiceState(self._g)
        return st

    def feed(self, index: int, text: str) -> str:
        out = self._state(index).feed(text)
        self._g.keep(out)
        return out

    def finish(self, index: int) -> str:
        out = self._state(index).flush()
        self._g.keep(out)
        return out

    def usage(self, usage: Any) -> None:
        self._g.set_usage(usage)

    def close(self) -> None:
        for st in self._states.values():
            for k, n in dlp.count_entities(st.findings()).items():
                self._g.leaks[k] = self._g.leaks.get(k, 0) + n
        with _pending_lock:
            _pending.pop(self._token, None)
        self._g.finish()
