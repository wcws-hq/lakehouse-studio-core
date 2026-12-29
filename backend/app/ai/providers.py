# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Server-side provider registry: the one table that says which providers exist, what a connection to each needs,
how it maps to LiteLLM, how it is validated and how its models are discovered.

The UI renders its forms from `public_registry()`, the gateway builds LiteLLM params through `litellm_params()`,
and the connection test and model discovery live here too, so a new provider is one entry in `PROVIDERS`.
"""
import ipaddress
import re
import socket
from dataclasses import dataclass, field, replace
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

OLLAMA_URL = "http://127.0.0.1:11434"
CHAT, EMBEDDING = "chat", "embedding"


@dataclass(frozen=True)
class Fld:
    name: str
    label: str
    type: str = "text"  # text | password | textarea | select | url
    required: bool = False
    secret: bool = False
    default: str | None = None
    help: str = ""
    param: str | None = None  # LiteLLM litellm_params key this value feeds
    placeholder: str = ""
    choices: tuple[tuple[str, str], ...] = ()
    show_if: tuple[str, tuple[str, ...]] | None = None  # (other field, values that show this one)
    advanced: bool = False


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    group: str
    prefix: str
    fields: tuple[Fld, ...]
    discovery: str  # openai | anthropic | gemini | cohere | together | ollama | bedrock | databricks | none
    description: str = ""
    embed_prefix: str | None = None
    discovery_base: str | None = None
    chat_models: tuple[str, ...] = ()  # curated list, used when the provider has no list endpoint
    embed_models: tuple[str, ...] = ()  # curated embeddings models, used when the list endpoint does not mark them
    manual_models: bool = False  # models are named by the user (Azure deployments)
    test_hint: str = ""
    finish: Callable[[dict[str, Any], dict[str, Any]], None] | None = field(default=None, compare=False)


def _key(required: bool = True, help: str = "", placeholder: str = "sk-...") -> Fld:
    return Fld("api_key", "API key", "password", required=required, secret=True, param="api_key", help=help, placeholder=placeholder)


def _base(default: str | None = None, required: bool = False, help: str = "", label: str = "Base URL", placeholder: str = "https://host/v1") -> Fld:
    return Fld("api_base", label if required or default is None else f"{label} (optional)", "url", required=required, default=default, param="api_base",
               help=help, placeholder=placeholder, advanced=not required)


def _finish_databricks(params: dict[str, Any], config: dict[str, Any]) -> None:
    params["api_base"] = config["host"].rstrip("/") + "/serving-endpoints"


def _finish_no_key(placeholder: str) -> Callable[[dict[str, Any], dict[str, Any]], None]:
    def finish(params: dict[str, Any], _config: dict[str, Any]) -> None:
        params.setdefault("api_key", placeholder)  # the OpenAI client refuses an empty key; local servers ignore the value
    return finish


_AZURE_API = "2024-10-21"

_BASE: tuple[Provider, ...] = (
    Provider(
        "azure_openai", "Azure OpenAI", "Cloud", "azure",
        (Fld("api_base", "Endpoint", "url", required=True, param="api_base", placeholder="https://my-resource.openai.azure.com",
             help="The resource endpoint from the Azure portal (Keys and Endpoint)."),
         Fld("api_version", "API version", required=True, default=_AZURE_API, param="api_version", help="Azure OpenAI data-plane API version."),
         Fld("auth_mode", "Authentication", "select", required=True, default="api_key",
             choices=(("api_key", "API key"), ("entra_client_secret", "Entra ID client credentials"), ("managed_identity", "Managed identity / default Azure credential"))),
         Fld("api_key", "API key", "password", required=True, secret=True, param="api_key", show_if=("auth_mode", ("api_key",))),
         Fld("tenant_id", "Tenant ID", required=True, param="tenant_id", show_if=("auth_mode", ("entra_client_secret",))),
         Fld("client_id", "Client ID", required=True, param="client_id", show_if=("auth_mode", ("entra_client_secret",))),
         Fld("client_secret", "Client secret", "password", required=True, secret=True, param="client_secret", show_if=("auth_mode", ("entra_client_secret",)))),
        "none", "GPT models served from your own Azure OpenAI resource. Each model is a deployment name you created in Azure.",
        manual_models=True,
        test_hint="Azure has no key-authenticated deployment listing, so a test sends one real message to the deployment you name."),
    Provider(
        "openai", "OpenAI", "Hosted API", "openai", (_key(), _base()), "openai", "GPT, o-series and embeddings models.",
        discovery_base="https://api.openai.com/v1"),
    Provider(
        "anthropic", "Anthropic", "Hosted API", "anthropic", (_key(placeholder="sk-ant-..."), _base()), "anthropic", "Claude models.",
        embed_models=()),
    Provider(
        "gemini", "Google Gemini (AI Studio)", "Hosted API", "gemini", (_key(placeholder="AIza..."), _base()), "gemini",
        "Gemini models with an AI Studio API key."),
    Provider(
        "vertex_ai", "Google Vertex AI", "Cloud", "vertex_ai",
        (Fld("vertex_project", "Project ID", required=True, param="vertex_project", placeholder="my-gcp-project"),
         Fld("vertex_location", "Location", required=True, default="us-central1", param="vertex_location", help="Region of the Vertex AI endpoint, for example us-central1 or global."),
         Fld("service_account_json", "Service account JSON", "textarea", secret=True, param="vertex_credentials",
             help="Paste the key file contents. Leave empty to use the server's application default credentials."),
         _base(help="Override the Vertex AI endpoint, for example a Private Service Connect address.")),
        "none", "Gemini and partner models on Google Cloud.", manual_models=False,
        chat_models=("gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash", "gemini-2.0-flash-lite"),
        embed_models=("text-embedding-005", "text-multilingual-embedding-002", "gemini-embedding-001"),
        test_hint="Vertex AI has no key-authenticated model list, so a test sends one real message to the model you name."),
    Provider(
        "bedrock", "AWS Bedrock", "Cloud", "bedrock",
        (Fld("aws_region_name", "Region", required=True, default="us-east-1", param="aws_region_name", placeholder="us-east-1"),
         Fld("auth_mode", "Authentication", "select", required=True, default="keys",
             choices=(("keys", "Access key and secret"), ("profile", "Named AWS profile"), ("default_chain", "Server default credentials (environment, role)"))),
         Fld("aws_access_key_id", "Access key ID", "password", required=True, secret=True, param="aws_access_key_id", show_if=("auth_mode", ("keys",))),
         Fld("aws_secret_access_key", "Secret access key", "password", required=True, secret=True, param="aws_secret_access_key", show_if=("auth_mode", ("keys",))),
         Fld("aws_session_token", "Session token (optional)", "password", secret=True, param="aws_session_token", show_if=("auth_mode", ("keys",))),
         Fld("aws_profile_name", "Profile name", required=True, param="aws_profile_name", show_if=("auth_mode", ("profile",))),
         Fld("aws_bedrock_runtime_endpoint", "Runtime endpoint (optional)", "url", param="aws_bedrock_runtime_endpoint", advanced=True,
             help="A VPC interface endpoint or proxy for bedrock-runtime.")),
        "bedrock", "Foundation models on Amazon Bedrock. Cross-region inference profile ids such as us.anthropic.claude-... work as model ids.",
        embed_prefix="bedrock",
        test_hint="A test lists foundation models. That needs bedrock:ListFoundationModels; invoke permission is checked by testing a model id."),
    Provider("mistral", "Mistral AI", "Hosted API", "mistral", (_key(), _base()), "openai", "Mistral and Codestral models.",
             discovery_base="https://api.mistral.ai/v1", embed_models=("mistral-embed",)),
    Provider("cohere", "Cohere", "Hosted API", "cohere_chat", (_key(), _base()), "cohere", "Command models and Embed.", embed_prefix="cohere",
             embed_models=("embed-english-v3.0", "embed-multilingual-v3.0")),
    Provider("groq", "Groq", "Hosted API", "groq", (_key(placeholder="gsk_..."), _base()), "openai", "Fast inference for open models.",
             discovery_base="https://api.groq.com/openai/v1"),
    Provider("together_ai", "Together AI", "Hosted API", "together_ai", (_key(), _base()), "together", "Open models on Together.",
             discovery_base="https://api.together.xyz/v1"),
    Provider("fireworks_ai", "Fireworks AI", "Hosted API", "fireworks_ai", (_key(placeholder="fw_..."), _base()), "openai", "Open models on Fireworks.",
             discovery_base="https://api.fireworks.ai/inference/v1", embed_models=("nomic-ai/nomic-embed-text-v1.5",)),
    Provider("deepseek", "DeepSeek", "Hosted API", "deepseek", (_key(), _base()), "openai", "DeepSeek chat and reasoner models.",
             discovery_base="https://api.deepseek.com"),
    Provider("xai", "xAI", "Hosted API", "xai", (_key(placeholder="xai-..."), _base()), "openai", "Grok models.", discovery_base="https://api.x.ai/v1"),
    Provider("perplexity", "Perplexity", "Hosted API", "perplexity", (_key(placeholder="pplx-..."), _base()), "none", "Sonar search models.",
             chat_models=("sonar", "sonar-pro", "sonar-reasoning", "sonar-reasoning-pro", "sonar-deep-research"),
             test_hint="Perplexity has no model list endpoint, so a test sends one real message to the model you name."),
    Provider("openrouter", "OpenRouter", "Hosted API", "openrouter", (_key(placeholder="sk-or-..."), _base()), "openai", "One key for many providers.",
             discovery_base="https://openrouter.ai/api/v1"),
    Provider("huggingface", "Hugging Face Inference", "Hosted API", "openai",
             (_key(placeholder="hf_..."), _base(default="https://router.huggingface.co/v1", help="The Inference Providers router. Use a dedicated Inference Endpoint URL to target one.")),
             "openai", "Models served through Hugging Face Inference Providers.", discovery_base="https://router.huggingface.co/v1"),
    Provider("nvidia_nim", "NVIDIA NIM", "Hosted API", "nvidia_nim",
             (_key(placeholder="nvapi-..."), _base(help="Defaults to https://integrate.api.nvidia.com/v1. Set your own URL for a self-hosted NIM.")), "openai",
             "NVIDIA-hosted or self-hosted NIM microservices.", discovery_base="https://integrate.api.nvidia.com/v1", embed_models=("nvidia/nv-embedqa-e5-v5",)),
    Provider("databricks", "Databricks Foundation Models", "Cloud", "databricks",
             (Fld("host", "Workspace URL", "url", required=True, placeholder="https://adb-123.4.azuredatabricks.net", help="Serving endpoints are called at <workspace>/serving-endpoints."),
              Fld("api_key", "Access token", "password", required=True, secret=True, param="api_key", placeholder="dapi...")),
             "databricks", "Model serving endpoints and pay-per-token Foundation Model APIs.", finish=_finish_databricks),
    Provider("ollama", "Ollama", "Local / self-hosted", "ollama_chat", (_base(default=OLLAMA_URL, help="Where `ollama serve` listens."),), "ollama",
             "Models run by an Ollama server.", embed_prefix="ollama", embed_models=("nomic-embed-text",)),
    Provider("lm_studio", "LM Studio", "Local / self-hosted", "lm_studio",
             (_base(default="http://localhost:1234/v1", help="LM Studio local server address."), _key(required=False)), "openai", "Models loaded in LM Studio.",
             finish=_finish_no_key("lm-studio")),
    Provider("vllm", "vLLM / llama.cpp", "Local / self-hosted", "hosted_vllm",
             (_base(required=True, help="OpenAI-compatible root, for example http://gpu-box:8000/v1 for vLLM or http://localhost:8080/v1 for llama.cpp."), _key(required=False)),
             "openai", "Self-hosted OpenAI-compatible inference servers.", finish=_finish_no_key("none")),
    Provider("openai_compatible", "OpenAI-compatible endpoint", "Local / self-hosted", "openai",
             (_base(required=True, help="Any server that implements /chat/completions, for example http://localhost:1234/v1."), _key(required=False)), "openai",
             "Any service that speaks the OpenAI API.", finish=_finish_no_key("none")),
)

LOCAL_GROUP = "Local / self-hosted"
LOCAL, EXTERNAL = "local", "external"


def _locality(default: str) -> Fld:
    """Where the connection runs. Governance policies (app/ai/governance) allow or refuse models by this: a model on this host or network is `local`, a hosted
    service is `external`. Not a LiteLLM parameter."""
    return Fld("locality", "Where it runs", "select", default=default, advanced=True, choices=((LOCAL, "Local to this host or network"), (EXTERNAL, "External service")),
              help="AI governance treats local models as staying on your side of the network. Choose External for any service run by someone else.")


PROVIDERS: tuple[Provider, ...] = tuple(
    replace(p, fields=(*p.fields, _locality(LOCAL if p.group == LOCAL_GROUP else EXTERNAL))) for p in _BASE)


def default_locality(kind: str) -> str:
    """`local` or `external` for a provider kind that has no `locality` setting. A kind this registry does not know is external (fail closed)."""
    p = BY_ID.get(kind)
    return LOCAL if p is not None and p.group == LOCAL_GROUP else EXTERNAL


BY_ID = {p.id: p for p in PROVIDERS}


def get(provider_id: str) -> Provider:
    return BY_ID[provider_id]


def public_registry() -> list[dict[str, Any]]:
    return [{
        "id": p.id, "label": p.label, "group": p.group, "description": p.description, "manual_models": p.manual_models,
        "discovery": p.discovery if p.discovery != "none" else ("curated" if p.chat_models else "manual"), "test_hint": p.test_hint,
        "fields": [{"name": f.name, "label": f.label, "type": f.type, "required": f.required, "secret": f.secret, "default": f.default, "help": f.help,
                    "placeholder": f.placeholder, "choices": [{"value": v, "label": l} for v, l in f.choices], "advanced": f.advanced,
                    "show_if": {"field": f.show_if[0], "values": list(f.show_if[1])} if f.show_if else None} for f in p.fields],
    } for p in PROVIDERS]


# ---------- connection values ----------

def _visible(f: Fld, values: dict[str, Any]) -> bool:
    return f.show_if is None or values.get(f.show_if[0]) in f.show_if[1]


def effective_config(p: Provider, config: dict[str, Any]) -> dict[str, Any]:
    out = {f.name: f.default for f in p.fields if not f.secret and f.default is not None}
    out.update({k: v for k, v in config.items() if v not in (None, "")})
    return out


_METADATA_HOSTS = {"metadata.google.internal", "metadata.goog", "metadata", "instance-data"}
_METADATA_ADDRESSES = {ipaddress.ip_address(a) for a in ("100.100.100.200", "fd00:ec2::254")}


def _is_metadata_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_link_local or ip in _METADATA_ADDRESSES


def check_target(label: str, url: str) -> None:
    """Refuse base URLs that point at a cloud instance-metadata service (169.254.169.254 and friends) or a link-local address, by literal address
    or by name. Loopback and private networks stay allowed on purpose: Ollama, LM Studio, vLLM and llama.cpp are local servers.
    Connection tests and model discovery send the stored key to this URL, so it must not be a way to read credentials off the host."""
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError(f"{label} has no host name")
    if host in _METADATA_HOSTS:
        raise ValueError(f"{label} points at a cloud metadata service, which is not a model endpoint")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addresses = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in socket.getaddrinfo(host, None)]
        except (OSError, ValueError):
            return  # a name that does not resolve here is reported by Test connection, with the real cause
    if any(_is_metadata_address(a) for a in addresses):
        raise ValueError(f"{label} points at a link-local or cloud metadata address, which is not a model endpoint")


def split_values(p: Provider, values: dict[str, Any], current_secrets: dict[str, str] | None = None) -> tuple[dict[str, Any], dict[str, str]]:
    """Separate submitted form values into (config, secrets) and validate them against the registry.
    A blank secret keeps the stored one (`current_secrets`). Raises ValueError with a user-facing message."""
    current_secrets = current_secrets or {}
    known = {f.name: f for f in p.fields}
    unknown = sorted(set(values) - set(known))
    if unknown:
        raise ValueError(f"Unknown field for {p.label}: {', '.join(unknown)}")
    config: dict[str, Any] = {}
    secrets: dict[str, str] = {}
    for f in p.fields:
        raw = values.get(f.name)
        raw = raw.strip() if isinstance(raw, str) else raw
        if f.secret:
            if raw:
                secrets[f.name] = str(raw)
            elif f.name in current_secrets:
                secrets[f.name] = current_secrets[f.name]
        elif raw not in (None, ""):
            config[f.name] = str(raw).rstrip("/") if f.type == "url" else raw
    merged = {**effective_config(p, config), **secrets}
    for f in p.fields:
        if not _visible(f, merged):
            config.pop(f.name, None)
            secrets.pop(f.name, None)
            continue
        if f.required and not merged.get(f.name):
            raise ValueError(f"{f.label} is required for {p.label}")
        if f.type == "url" and config.get(f.name):
            if not re.match(r"https?://", config[f.name]):
                raise ValueError(f"{f.label} must start with http:// or https://")
            check_target(f.label, config[f.name])
        if f.type == "select" and merged.get(f.name) not in {v for v, _ in f.choices}:
            raise ValueError(f"{f.label}: pick one of the listed options")
    return config, secrets


def mask_secrets(p: Provider, secrets: dict[str, str]) -> dict[str, dict[str, Any]]:
    return {f.name: {"set": f.name in secrets, "hint": secrets[f.name][-4:] if f.name in secrets and len(secrets[f.name]) > 12 else None}
            for f in p.fields if f.secret}


def secret_env(provider_id: str, name: str) -> str:
    return f"LH_P_{provider_id.upper()}_{name.upper()}"


def litellm_params(provider: dict[str, Any], model: dict[str, Any], ref: Callable[[str], str]) -> dict[str, Any]:
    """litellm_params for one model of a connection. `ref(field)` yields the value of a secret field: an `os.environ/...`
    reference for the proxy config, or the plain value for a direct test call."""
    p = BY_ID[provider["kind"]]
    config = effective_config(p, provider["config"])
    merged = {**config, **provider["secrets"]}
    prefix = (p.embed_prefix or p.prefix) if model["kind"] == EMBEDDING else p.prefix
    params: dict[str, Any] = {"model": f"{prefix}/{model['upstream']}"}
    for f in p.fields:
        if f.param is None or not _visible(f, merged):
            continue
        if f.secret:
            if f.name in provider["secrets"]:
                params[f.param] = ref(f.name)
        elif f.name in config:
            params[f.param] = config[f.name]
    if p.finish:
        p.finish(params, config)
    for column in ("input_cost_per_token", "output_cost_per_token"):
        if model.get(column) is not None:
            params[column] = model[column]
    return params


def uses_managed_identity(provider: dict[str, Any]) -> bool:
    return provider["kind"] == "azure_openai" and provider["config"].get("auth_mode") == "managed_identity"


# ---------- error mapping ----------

def _scrub(text: str, secrets: dict[str, str]) -> str:
    for v in secrets.values():
        if v and len(v) > 5:
            text = text.replace(v, "***")
    return text


def describe_error(e: BaseException, secrets: dict[str, str] | None = None) -> dict[str, str]:
    """Turn an httpx, boto, or LiteLLM exception into {code, message} that says what is actually wrong."""
    secrets = secrets or {}
    status: int | None = None
    detail = ""
    if isinstance(e, httpx.HTTPStatusError):
        status, detail = e.response.status_code, e.response.text
    elif isinstance(e, (httpx.ConnectError, httpx.UnsupportedProtocol)):
        return {"code": "unreachable", "message": f"Could not connect: {_scrub(str(e), secrets)[:200]}. Check the URL, DNS and firewall."}
    elif isinstance(e, httpx.TimeoutException):
        return {"code": "timeout", "message": "The server did not answer in time."}
    elif type(e).__module__.startswith("botocore"):
        resp = getattr(e, "response", None) or {}
        err = resp.get("Error", {})
        code = err.get("Code", type(e).__name__)
        msg = err.get("Message") or str(e)
        if str(code).isdigit():  # a proxy or custom endpoint answered with a bare HTTP status
            return describe_error(httpx.HTTPStatusError("", request=None, response=httpx.Response(int(code), text=msg or "no message from the endpoint")), secrets)  # type: ignore[arg-type]
        if code in ("UnrecognizedClientException", "InvalidSignatureException", "InvalidClientTokenId", "SignatureDoesNotMatch", "ExpiredTokenException", "ExpiredToken"):
            return {"code": "auth_failed", "message": f"AWS rejected the credentials ({code}): {_scrub(msg, secrets)[:240]}"}
        if code in ("AccessDeniedException", "AccessDenied"):
            return {"code": "forbidden", "message": f"The credentials are valid but not allowed to do this ({code}): {_scrub(msg, secrets)[:240]}"}
        if code in ("ValidationException", "ResourceNotFoundException"):
            return {"code": "not_found", "message": f"{code}: {_scrub(msg, secrets)[:240]}"}
        return {"code": "upstream_error", "message": f"{code}: {_scrub(msg, secrets)[:240]}"}
    elif type(e).__name__ in ("NoCredentialsError", "ProfileNotFound", "PartialCredentialsError", "NoRegionError", "EndpointConnectionError", "ConnectTimeoutError"):
        kind = "unreachable" if "Endpoint" in type(e).__name__ or "Timeout" in type(e).__name__ else "invalid_config"
        return {"code": kind, "message": _scrub(str(e), secrets)[:240]}
    else:
        status = getattr(e, "status_code", None)
        detail = getattr(e, "message", None) or str(e)
        if status is None and "Connection" in type(e).__name__:
            return {"code": "unreachable", "message": f"Could not connect to the provider: {_scrub(detail, secrets)[:240]}"}
        if status is None and "Timeout" in type(e).__name__:
            return {"code": "timeout", "message": "The provider did not answer in time."}
    try:
        import json
        body = json.loads(detail)
        err = body.get("error", body)
        detail = (err.get("message") or str(err)) if isinstance(err, dict) else str(err)
    except (ValueError, AttributeError, TypeError):
        pass
    detail = re.sub(r"^litellm\.\w+:\s*(\w+:\s*)?(\w+Exception\s*-\s*)?", "", " ".join(str(detail).split()))
    detail = _scrub(detail, secrets)[:300]
    lowered = detail.lower()
    if status in (400, 401, 403) and any(s in lowered for s in ("api key not valid", "api_key_invalid", "invalid authentication", "security token included in the request is invalid")):
        return {"code": "auth_failed", "message": f"The provider rejected the credentials ({status}): {detail}"}
    if status in (401,):
        return {"code": "auth_failed", "message": f"The provider rejected the credentials (401): {detail}"}
    if status == 403:
        return {"code": "forbidden", "message": f"The credentials were accepted but are not allowed to do this (403): {detail}"}
    if status == 404:
        return {"code": "not_found", "message": f"Not found (404). The URL, deployment or model id is wrong, or it does not exist for this account: {detail}"}
    if status == 429:
        return {"code": "rate_limited", "message": f"Rate limit or quota reached (429): {detail}"}
    if status == 400 or status == 422:
        return {"code": "bad_request", "message": f"The provider refused the request ({status}): {detail}"}
    if status and status >= 500:
        return {"code": "upstream_error", "message": f"The provider failed ({status}): {detail}"}
    return {"code": "error", "message": f"{type(e).__name__}: {detail}"[:320]}


# ---------- model discovery ----------

_NOT_CHAT = re.compile(r"whisper|tts|dall-e|moderation|davinci|babbage|-image|gpt-image|transcribe|realtime|audio|omni-moderation|sora|rerank|guard", re.I)


def _kind_of(model_id: str) -> str:
    return EMBEDDING if re.search(r"embed", model_id, re.I) else CHAT


def _entry(model_id: str, source: str = "api", kind: str | None = None) -> dict[str, str]:
    return {"id": model_id, "kind": kind or _kind_of(model_id), "source": source}


def _http_get(url: str, *, headers: dict[str, str] | None = None, params: dict[str, Any] | None = None) -> Any:
    r = httpx.get(url, headers=headers, params=params, timeout=20)
    r.raise_for_status()
    return r.json()


def discover(provider: dict[str, Any]) -> list[dict[str, str]]:
    """Models the connection can serve, from the provider's list endpoint when it has one and from the curated list otherwise.
    Raises whatever the provider call raises; the caller maps it with describe_error."""
    p = BY_ID[provider["kind"]]
    config = effective_config(p, provider["config"])
    key = provider["secrets"].get("api_key")
    bearer = {"Authorization": f"Bearer {key}"} if key else {}
    base = (config.get("api_base") or p.discovery_base or "").rstrip("/")
    found: list[dict[str, str]] = []
    d = p.discovery
    if d == "openai":
        data = _http_get(f"{base}/models", headers=bearer)
        found = [_entry(m["id"]) for m in data.get("data", []) if not _NOT_CHAT.search(m["id"]) or _kind_of(m["id"]) == EMBEDDING]
    elif d == "together":
        data = _http_get(f"{base}/models", headers=bearer)
        rows = data if isinstance(data, list) else data.get("data", [])
        found = [_entry(m["id"], kind=EMBEDDING if m.get("type") == "embedding" else CHAT) for m in rows if m.get("type") in ("chat", "language", "embedding", None)]
    elif d == "anthropic":
        data = _http_get(f"{base or 'https://api.anthropic.com'}/v1/models", headers={"x-api-key": key or "", "anthropic-version": "2023-06-01"}, params={"limit": 100})
        found = [_entry(m["id"], kind=CHAT) for m in data.get("data", [])]
    elif d == "gemini":
        data = _http_get("https://generativelanguage.googleapis.com/v1beta/models", params={"key": key, "pageSize": 200})
        for m in data.get("models", []):
            methods = m.get("supportedGenerationMethods", [])
            name = m["name"].removeprefix("models/")
            if "embedContent" in methods:
                found.append(_entry(name, kind=EMBEDDING))
            elif "generateContent" in methods:
                found.append(_entry(name, kind=CHAT))
    elif d == "cohere":
        data = _http_get(f"{base or 'https://api.cohere.com'}/v1/models", headers=bearer, params={"page_size": 200})
        for m in data.get("models", []):
            eps = m.get("endpoints", [])
            if "embed" in eps:
                found.append(_entry(m["name"], kind=EMBEDDING))
            elif "chat" in eps:
                found.append(_entry(m["name"], kind=CHAT))
    elif d == "ollama":
        data = _http_get(f"{base}/api/tags")
        found = [_entry(m["name"], kind=EMBEDDING if (m.get("capabilities") == ["embedding"] or "embed" in m["name"]) else CHAT) for m in data.get("models", [])]
    elif d == "databricks":
        data = _http_get(f"{config['host'].rstrip('/')}/api/2.0/serving-endpoints", headers=bearer)
        for m in data.get("endpoints", []):
            task = m.get("task") or ""
            if task.endswith("embeddings"):
                found.append(_entry(m["name"], kind=EMBEDDING))
            elif task.endswith("chat") or task.endswith("completions") or not task:
                found.append(_entry(m["name"], kind=CHAT))
    elif d == "bedrock":
        found = _discover_bedrock(provider, config)
    if p.discovery == "none":
        found = [_entry(m, "curated", CHAT) for m in p.chat_models]
    if not any(e["kind"] == EMBEDDING for e in found):
        have = {e["id"] for e in found}
        found += [_entry(m, "curated", EMBEDDING) for m in p.embed_models if m not in have]
    return sorted(found, key=lambda e: (e["kind"], e["id"]))


def bedrock_client(provider: dict[str, Any], service: str = "bedrock"):
    import boto3
    from botocore.config import Config
    config = effective_config(BY_ID["bedrock"], provider["config"])
    secrets = provider["secrets"]
    kwargs: dict[str, Any] = {"region_name": config["aws_region_name"], "config": Config(connect_timeout=8, read_timeout=20, retries={"max_attempts": 1})}
    if config.get("aws_bedrock_runtime_endpoint"):
        kwargs["endpoint_url"] = config["aws_bedrock_runtime_endpoint"]
    mode = config.get("auth_mode")
    if mode == "profile":
        return boto3.Session(profile_name=config["aws_profile_name"]).client(service, **kwargs)
    if mode == "keys":
        kwargs.update(aws_access_key_id=secrets["aws_access_key_id"], aws_secret_access_key=secrets["aws_secret_access_key"],
                      aws_session_token=secrets.get("aws_session_token"))
    return boto3.client(service, **kwargs)


def _discover_bedrock(provider: dict[str, Any], config: dict[str, Any]) -> list[dict[str, str]]:
    client = bedrock_client(provider)
    found: list[dict[str, str]] = []
    for m in client.list_foundation_models()["modelSummaries"]:
        outputs = m.get("outputModalities", [])
        if "TEXT" in outputs and "ON_DEMAND" in m.get("inferenceTypesSupported", []):
            found.append(_entry(m["modelId"], kind=CHAT))
        elif "EMBEDDING" in outputs:
            found.append(_entry(m["modelId"], kind=EMBEDDING))
    try:  # cross-region inference profiles are what newer models are invoked through
        for pr in client.list_inference_profiles(maxResults=100).get("inferenceProfileSummaries", []):
            found.append(_entry(pr["inferenceProfileId"], kind=_kind_of(pr["inferenceProfileId"])))
    except Exception:  # noqa: BLE001 - profiles are an extra; foundation models already proved the credentials
        pass
    return found


# ---------- connection test ----------

def test_connection(provider: dict[str, Any], model: dict[str, Any] | None) -> dict[str, Any]:
    """Real call to the provider. With a model: one minimal completion or embedding through LiteLLM (the same code path the gateway uses).
    Without: the provider's list endpoint, which proves the credentials. Returns {ok, stage, code?, message, models?}."""
    import time
    p = BY_ID[provider["kind"]]
    secrets = provider["secrets"]
    t0 = time.perf_counter()

    def took() -> int:
        return round((time.perf_counter() - t0) * 1000)

    try:
        if model is not None:
            import os
            os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
            import litellm
            litellm.telemetry = False
            litellm.suppress_debug_info = True
            params = litellm_params(provider, {**model, "kind": model.get("kind", CHAT)}, lambda name: secrets[name])
            if uses_managed_identity(provider):
                litellm.enable_azure_ad_token_refresh = True
            if model.get("kind") == EMBEDDING:
                r = litellm.embedding(input=["ping"], timeout=30, **params)
                dims = len(r.data[0]["embedding"])
                return {"ok": True, "stage": "embedding", "message": f"Embedding call succeeded ({dims} dimensions).", "latency_ms": took()}
            r = litellm.completion(messages=[{"role": "user", "content": "Reply with the single word OK."}], max_tokens=16, timeout=30, drop_params=True, **params)
            reply = (r.choices[0].message.content or "").strip()
            return {"ok": True, "stage": "completion", "message": f"The model replied: {reply[:80] or '(empty reply)'}", "latency_ms": took()}
        if p.discovery == "none":
            return {"ok": False, "stage": "needs_model", "code": "needs_model", "message": p.test_hint or "Enter a model to run a real test call.", "latency_ms": took()}
        found = discover(provider)
        live = [e for e in found if e["source"] == "api"]
        return {"ok": True, "stage": "list_models", "message": f"Credentials accepted. {len(live)} model{'s' if len(live) != 1 else ''} listed.",
                "latency_ms": took(), "models": len(live)}
    except Exception as e:  # noqa: BLE001 - every provider failure is reported to the user, mapped to its cause
        return {"ok": False, "stage": "completion" if model is not None else "list_models", "latency_ms": took(), **describe_error(e, secrets)}
