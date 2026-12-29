# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Turn text into vectors: through the AI gateway (routing purpose `embeddings` or a named alias) or straight from a local Ollama embedding model."""
import asyncio

import httpx

from app.ai import gateway, providers
from app.ai.gateway import GatewayError, GovernanceBlocked
from app.ai.governance.scope import ai_scope
from app.ai.providers import OLLAMA_URL
from app.ai.routing import resolve_model
from app.stores import ai as ai_store

BATCH = 32
EMBED_HINTS = ("embed", "bge", "minilm", "e5-", "gte-", "mxbai", "arctic-embed")


class EmbeddingError(Exception):
    """Embedding is not set up or the model call failed; the message is user-facing. `governance` is true when the AI governance policy refused the text."""

    governance = False


def options() -> list[dict[str, str]]:
    """Choices for an index: enabled gateway embedding models, then Ollama models that look like embedding models."""
    out = [{"id": f"gateway:{m['alias']}", "label": f"{m['alias']} (AI Gateway, {m['provider_name']})", "source": "gateway", "model": m["alias"]}
           for m in ai_store.list_models() if m["kind"] == providers.EMBEDDING and m["enabled"] and m["provider_enabled"]]
    status = gateway.ollama_status()
    for m in status["models"]:
        if m["embedding_only"] or any(h in m["name"].lower() for h in EMBED_HINTS):
            out.append({"id": f"ollama:{m['name']}", "label": f"{m['name']} (local Ollama)", "source": "ollama", "model": m["name"]})
    return out


def default_choice() -> str | None:
    try:
        return f"gateway:{resolve_model('embeddings').candidates[0]}"
    except GatewayError:
        pass
    opts = options()
    return opts[0]["id"] if opts else None


def resolve(choice: str) -> dict[str, str]:
    """`auto`, `gateway:<alias>` or `ollama:<name>` to {source, model}; raises EmbeddingError with setup guidance."""
    if choice in ("", "auto"):
        choice = default_choice() or ""
        if not choice:
            raise EmbeddingError("No embedding model is available. Add an embedding model in AI Gateway, or pull a local one with `ollama pull nomic-embed-text`.")
    source, _, model = choice.partition(":")
    if source not in ("gateway", "ollama") or not model:
        raise EmbeddingError(f"Unknown embedding model '{choice}'")
    if not any(o["id"] == choice for o in options()):
        raise EmbeddingError(f"Embedding model '{choice}' is not available. Pick one from the list.")
    return {"source": source, "model": model}


async def _ollama(model: str, texts: list[str]) -> list[list[float]]:
    async with httpx.AsyncClient(timeout=180) as client:
        try:
            r = await client.post(f"{OLLAMA_URL}/api/embed", json={"model": model, "input": texts})
        except httpx.HTTPError as e:
            raise EmbeddingError(f"Could not reach Ollama at {OLLAMA_URL}: {e}") from e
    if r.status_code >= 400:
        raise EmbeddingError(f"Ollama embedding failed ({r.status_code}): {r.text[:300]}")
    vectors = r.json().get("embeddings") or []
    if len(vectors) != len(texts):
        raise EmbeddingError("Ollama returned the wrong number of embeddings")
    return vectors


async def embed(spec: dict[str, str], texts: list[str]) -> list[list[float]]:
    """Embeddings for `texts` in order, batched."""
    out: list[list[float]] = []
    for i in range(0, len(texts), BATCH):
        batch = [t if t.strip() else " " for t in texts[i:i + BATCH]]
        if spec["source"] == "ollama":
            out += await _ollama(spec["model"], batch)
        else:
            try:
                with ai_scope(endpoint=spec["model"]):  # the embedding endpoint's own policy applies to the text sent
                    out += (await gateway.embed("embeddings", batch, model=spec["model"], source="ai-search"))["vectors"]
            except GatewayError as e:
                err = EmbeddingError(str(e))
                err.governance = isinstance(e, GovernanceBlocked)
                raise err from e
        await asyncio.sleep(0)
    return out
