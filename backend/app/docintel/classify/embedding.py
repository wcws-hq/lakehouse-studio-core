# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The embedding classifier (`embedding`): nearest label by cosine similarity in the space of any embedding model reachable through the run's `ModelAdapter`.

Every label has a prototype, the embedding of its name, description and aliases averaged with the embeddings of its authored examples. Once people have reviewed
documents, each label also has the centroid of its reviewed examples, and with at least three reviewed examples per label on average the closest reviewed
documents vote as well (k = 5). Similarities become probabilities with a softmax at temperature `TEMPERATURE`; a baseline entry whose similarity is the mean of all labels
plus `UNKNOWN_MARGIN` takes the probability mass when no label stands out, which is what "none of these" looks like in an embedding space.

Label and example vectors are cached in process, keyed by the content of the taxonomy's labels, the embedding model and the reviewed examples, so a batch pays for them once.
Documents are embedded with the same model that built the index (never a fallback with a different vector space).
"""
import hashlib
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

import numpy as np

from app.docintel.classify.taxonomy import LeafLabel, fingerprint, flatten
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import ClassifierOutput, RunContext, to_thread
from app.docintel.models import ClassifyOptions, Taxonomy
from app.stores import docintel as store

TEMPERATURE = 0.05
UNKNOWN_MARGIN = 0.06
SINGLE_LABEL_FLOOR = 0.5  # a taxonomy with one label has nothing to compare against: similarity below this is "not that"
KNN_K = 5
KNN_MIN_PER_LABEL = 3
BATCH = 32
EMBED_CHARS = 2000
AUTHORED_PER_LABEL = 5
REVIEWED_PER_LABEL = 25
REVIEWED_TOTAL = 1000
REVIEWED_WINDOW = 3000
STATE_TTL_SECONDS = 30.0
MAX_INDEXES = 16
MAX_VECTORS = 5000
SOURCE = "docintel.classify"


@dataclass
class _Index:
    model: str  # the model that built it; documents are embedded with this one
    labels: list[str]
    proto: np.ndarray  # (labels, dim) unit rows
    centroid: np.ndarray  # (labels, dim) unit rows, zero where a label has fewer than two reviewed examples
    has_centroid: np.ndarray  # (labels,) bool
    neighbours: np.ndarray | None  # (examples, dim) unit rows, single-label reviewed examples; None below the kNN threshold
    neighbour_label: np.ndarray | None  # (examples,) index into labels
    n_reviewed: int


_indexes: OrderedDict[tuple[str, str, str], _Index] = OrderedDict()
_vectors: OrderedDict[tuple[str, str], np.ndarray] = OrderedDict()
_state: dict[tuple[str, tuple[str, ...]], tuple[float, str, list[dict[str, Any]]]] = {}


# ---------------------------------------------------------------- scoring (pure)

def _unit(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(n == 0, 1.0, n)


def _softmax(x: np.ndarray) -> np.ndarray:
    e = np.exp(x - x.max())
    return e / e.sum()


def similarities(index: _Index, q: np.ndarray) -> np.ndarray:
    """Per label: the prototype's cosine similarity, averaged with the reviewed centroid's where the label has one."""
    proto = index.proto @ q
    return np.where(index.has_centroid, 0.5 * proto + 0.5 * (index.centroid @ q), proto)


def probabilities(index: _Index, q: np.ndarray, multi: bool) -> np.ndarray:
    sims = similarities(index, q)
    n = len(sims)
    if n == 1:
        return 1.0 / (1.0 + np.exp(-(sims - SINGLE_LABEL_FLOOR) / TEMPERATURE))
    if multi:  # each label against the average of the others, independently
        rest = (sims.sum() - sims) / (n - 1)
        return 1.0 / (1.0 + np.exp(-(sims - rest) / TEMPERATURE))
    with_baseline = _softmax(np.append(sims, sims.mean() + UNKNOWN_MARGIN) / TEMPERATURE)
    p = with_baseline[:n]
    if index.neighbours is not None and index.neighbour_label is not None:
        close = index.neighbours @ q
        top = np.argsort(-close)[:KNN_K]
        w = np.exp((close[top] - close[top].max()) / TEMPERATURE)
        votes = np.zeros(n)
        np.add.at(votes, index.neighbour_label[top], w)
        p = 0.5 * p + 0.5 * (votes / votes.sum())
    return p


# ---------------------------------------------------------------- the index

def _definition(leaf: LeafLabel) -> str:
    text = " / ".join(leaf.parts) + "."
    if leaf.description:
        text += " " + leaf.description
    if leaf.aliases:
        text += " Also called: " + ", ".join(leaf.aliases) + "."
    return text


def _reviewed_rows(taxonomy_id: str, leaves: list[LeafLabel]) -> tuple[str, list[dict[str, Any]]]:
    """(fingerprint, rows) of the reviewed examples used for centroids and neighbours: the newest per label, capped overall. Looked at most every `STATE_TTL_SECONDS`."""
    valid = tuple(sorted(leaf.path for leaf in leaves))
    hit = _state.get((taxonomy_id, valid))
    if hit and time.monotonic() - hit[0] < STATE_TTL_SECONDS:
        return hit[1], hit[2]
    count = store.count_training_examples(taxonomy_id)
    take = min(count, REVIEWED_WINDOW)
    rows = store.list_training_examples(taxonomy_id, limit=take, offset=count - take) if take else []
    per: dict[str, int] = {}
    chosen: list[dict[str, Any]] = []
    for row in reversed(rows):  # newest first
        labels = [x for x in row["labels"] if x in valid]
        if not labels or any(per.get(x, 0) >= REVIEWED_PER_LABEL for x in labels):
            continue
        for x in labels:
            per[x] = per.get(x, 0) + 1
        chosen.append({"hash": row["text_hash"], "text": row["text"][:EMBED_CHARS], "labels": labels})
        if len(chosen) >= REVIEWED_TOTAL:
            break
    fp = hashlib.sha256("|".join(f"{r['hash']}:{','.join(sorted(r['labels']))}" for r in sorted(chosen, key=lambda r: r["hash"])).encode()).hexdigest()
    _state[(taxonomy_id, valid)] = (time.monotonic(), fp, chosen)
    return fp, chosen


async def _embed(ctx: RunContext, texts: list[str], model: str | None) -> tuple[list[np.ndarray], str]:
    """Embeds `texts` in batches and accounts the usage; returns the vectors and the model that answered (the first batch may fall back along the route, the rest use it)."""
    assert ctx.models is not None
    out: list[np.ndarray] = []
    used = model
    for i in range(0, len(texts), BATCH):
        ctx.check()
        chunk = texts[i:i + BATCH]
        started = time.perf_counter()
        reply = await ctx.models.embed(chunk, model=used, source=SOURCE)
        ctx.usage.tokens_in += reply.tokens
        ctx.usage.model_calls += 1
        ctx.usage.llm_ms += round((time.perf_counter() - started) * 1000)
        if len(reply.vectors) != len(chunk):
            raise DocIntelError("model_failed", f"The embedding model returned {len(reply.vectors)} vectors for {len(chunk)} texts")
        out.extend(np.asarray(v, dtype=np.float32) for v in reply.vectors)
        used = reply.model
    if not out:
        return [], used or ""
    if len({v.shape for v in out}) != 1:
        raise DocIntelError("model_failed", "The embedding model returned vectors of different sizes")
    return out, used or ""


def _remember(model: str, text: str, vec: np.ndarray) -> None:
    _vectors[(model, hashlib.sha256(text.encode()).hexdigest())] = vec
    while len(_vectors) > MAX_VECTORS:
        _vectors.popitem(last=False)


async def _build(leaves: list[LeafLabel], rows: list[dict[str, Any]], ctx: RunContext) -> _Index:
    defs = [_definition(leaf) for leaf in leaves]
    authored = [(i, ex) for i, leaf in enumerate(leaves) for ex in leaf.examples[:AUTHORED_PER_LABEL]]
    # no explicit model: the first batch may fall back along the route, and the model that answers is what every later text must be embedded with
    vecs, model = await _embed(ctx, [*defs, *(ex for _, ex in authored)], None)
    dim = vecs[0].shape[0]
    def_v = _unit(np.stack(vecs[:len(defs)]))
    proto = def_v.copy()
    if authored:
        ex_v = _unit(np.stack(vecs[len(defs):]))
        for i in range(len(leaves)):
            mine = [k for k, (j, _) in enumerate(authored) if j == i]
            if mine:
                proto[i] = _unit(0.5 * def_v[i] + 0.5 * ex_v[mine].mean(axis=0))
    pos = {leaf.path: i for i, leaf in enumerate(leaves)}
    todo = [r["text"] for r in rows if (model, hashlib.sha256(r["text"].encode()).hexdigest()) not in _vectors]
    if todo:
        fresh, _ = await _embed(ctx, todo, model)
        for text, v in zip(todo, fresh):
            _remember(model, text, v)
    row_v: list[np.ndarray] = []
    for r in rows:
        v = _vectors.get((model, hashlib.sha256(r["text"].encode()).hexdigest()))
        row_v.append(_unit(v) if v is not None else np.zeros(dim, dtype=np.float32))
    centroid = np.zeros((len(leaves), dim), dtype=np.float32)
    has = np.zeros(len(leaves), dtype=bool)
    for label, i in pos.items():
        members = [row_v[k] for k, r in enumerate(rows) if label in r["labels"]]
        if len(members) >= 2:
            centroid[i] = _unit(np.stack(members).mean(axis=0))
            has[i] = True
    single = [(k, pos[r["labels"][0]]) for k, r in enumerate(rows) if len(r["labels"]) == 1]
    use_knn = len(single) >= KNN_MIN_PER_LABEL * len(leaves)
    return _Index(model=model, labels=[leaf.path for leaf in leaves], proto=proto, centroid=centroid, has_centroid=has,
                  neighbours=np.stack([row_v[k] for k, _ in single]) if use_knn else None,
                  neighbour_label=np.array([i for _, i in single]) if use_knn else None, n_reviewed=len(rows))


class EmbeddingClassifier:
    id = "embedding"
    label = "Embedding similarity"
    version = "1.0.0"
    needs_model = True
    trainable = False

    def ready(self, taxonomy_id: str | None, taxonomy: Taxonomy, ctx: RunContext) -> tuple[bool, str]:
        if ctx.models is None:
            return False, "No model adapter is configured for this run"
        try:
            names = ctx.models.candidates("embedding")
        except DocIntelError as e:
            return False, e.message
        return (True, "") if names else (False, "No embedding model is allowed for Document Intelligence. Add one to the embeddings route in AI Gateway")

    async def classify(self, text: str, taxonomy: Taxonomy, taxonomy_id: str | None, options: ClassifyOptions, ctx: RunContext) -> ClassifierOutput:
        if ctx.models is None:
            raise DocIntelError("model_unavailable", "No model adapter is configured for this run")
        if not text.strip():
            raise DocIntelError("invalid_input", "There is no text to classify")
        leaves = flatten(taxonomy)
        preferred = ctx.models.candidates("embedding")[0]
        fp, rows = await to_thread(_reviewed_rows, taxonomy_id, leaves) if taxonomy_id else ("", [])
        if options.redact_before_model and rows:  # reviewed texts are other documents' text: they are redacted like the one being classified
            from app.docintel import pii

            rows = await to_thread(lambda: [{**r, "text": pii.redact_text(r["text"])} for r in rows])
            fp += ":redacted"
        key = (fingerprint(taxonomy), preferred, fp)
        index = _indexes.get(key)
        if index is None:
            index = await _build(leaves, rows, ctx)
            _indexes[key] = index
            while len(_indexes) > MAX_INDEXES:
                _indexes.popitem(last=False)
        else:
            _indexes.move_to_end(key)
        vecs, _ = await _embed(ctx, [text[:EMBED_CHARS]], index.model)
        q = _unit(vecs[0])
        probs = probabilities(index, q, taxonomy.multi_label)
        sims = similarities(index, q)
        order = np.argsort(-sims)[:3]
        return ClassifierOutput(scores={path: round(float(p), 6) for path, p in zip(index.labels, probs)}, model=index.model,
                                details={"nearest": {index.labels[i]: round(float(sims[i]), 4) for i in order}, "reviewed_examples": index.n_reviewed,
                                         "neighbours": index.neighbours is not None})
