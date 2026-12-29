# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`similar_to` edges between tables and views.

With an embedding model configured (AI Gateway embedding model or a local Ollama one, `app.vector.embedding`), each table is described by its name, comment
and columns, embedded, kept in a LanceDB table under data_dir("kg", "lance") (only new or changed descriptions are embedded again) and its nearest
neighbours become edges labelled `method: "embedding"`. Without one, the same description is compared by shared words: Jaccard overlap of column names,
name words and description words, labelled `method: "token"`. The label travels with every edge so the UI never presents word overlap as semantic similarity.
"""
import asyncio
import hashlib
import re
from typing import Any

import lancedb
import pyarrow as pa

from app.kg.collect import edge
from app.paths import data_dir
from app.stores import kg as store
from app.vector import embedding

TOP_K = 3
TOKEN_MIN = 0.4
EMBEDDING_MIN = 0.72
TABLE = "kg_entities"
GENERIC = {"id", "name", "created", "created_at", "updated", "updated_at", "date", "type", "status", "value", "key", "description", "the", "and", "of", "table", "view"}
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


def _words(text: str) -> set[str]:
    """Lower-cased words of snake_case, camelCase and prose, without generic ones."""
    return {w.lower() for w in _WORD.findall(text or "") if len(w) > 1} - GENERIC


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _features(n: dict[str, Any]) -> dict[str, set[str]]:
    cols = {c["name"].lower() for c in n["props"].get("columns", [])} - GENERIC
    return {"cols": cols, "name": _words(n["name"]), "desc": _words(n["description"] or "")}


def describe(n: dict[str, Any]) -> str:
    cols = ", ".join(c["name"] for c in n["props"].get("columns", [])[:40])
    return f"{n['name']}. {n['description'] or ''} Columns: {cols}"


def token_edges(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    feats = {n["id"]: _features(n) for n in nodes}
    index: dict[str, set[str]] = {}
    for nid, f in feats.items():
        for w in f["cols"] | f["name"]:
            index.setdefault(w, set()).add(nid)
    limit = max(8, len(nodes) // 4)  # a word on a quarter of all tables says nothing about any pair
    scored: dict[str, list[tuple[float, str, list[str]]]] = {nid: [] for nid in feats}
    seen: set[tuple[str, str]] = set()
    for w, ids in index.items():
        if len(ids) > limit:
            continue
        ordered = sorted(ids)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1:]:
                if (a, b) in seen:
                    continue
                seen.add((a, b))
                fa, fb = feats[a], feats[b]
                parts = [(0.5, _jaccard(fa["cols"], fb["cols"])), (0.3, _jaccard(fa["name"], fb["name"]))]
                if fa["desc"] and fb["desc"]:
                    parts.append((0.2, _jaccard(fa["desc"], fb["desc"])))
                score = sum(w * s for w, s in parts) / sum(w for w, _ in parts)
                if score >= TOKEN_MIN:
                    shared = sorted(fa["cols"] & fb["cols"])[:12]
                    scored[a].append((score, b, shared))
                    scored[b].append((score, a, shared))
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for a, hits in scored.items():
        for score, b, shared in sorted(hits, reverse=True)[:TOP_K]:
            lo, hi = sorted((a, b))
            out[(lo, hi)] = edge(lo, hi, "similar_to", "similarity", weight=round(score, 3), props={"method": "token", "score": round(score, 3), "shared_columns": shared})
    return list(out.values())


def _lance() -> Any:
    return lancedb.connect(str(data_dir("kg", "lance")))


def embedding_edges(nodes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """(edges, model label). Raises EmbeddingError when no embedding model is available or the call fails."""
    spec = embedding.resolve("auto")
    label = f"{spec['source']}:{spec['model']}"
    texts = {n["id"]: describe(n) for n in nodes}
    hashes = {i: hashlib.sha1(t.encode()).hexdigest() for i, t in texts.items()}
    db = _lance()
    fresh = TABLE not in db.table_names() or store.get_meta("embedding_model") != label
    tbl = None if fresh else db.open_table(TABLE)
    have = {} if tbl is None else {r["id"]: r["hash"] for r in tbl.to_arrow().select(["id", "hash"]).to_pylist()}
    todo = [i for i in texts if have.get(i) != hashes[i]]
    if todo:
        vectors = asyncio.run(embedding.embed(spec, [texts[i] for i in todo]))
        rows = [{"id": i, "hash": hashes[i], "vector": v} for i, v in zip(todo, vectors)]
        if tbl is None:
            tbl = db.create_table(TABLE, data=rows, schema=pa.schema([("id", pa.string()), ("hash", pa.string()), ("vector", pa.list_(pa.float32(), len(vectors[0])))]), mode="overwrite")
        else:
            tbl.delete("id in (" + ",".join("'" + i.replace("'", "''") + "'" for i in todo) + ")")
            tbl.add(rows)
        store.set_meta("embedding_model", label)
    if tbl is None:
        return [], label
    gone = [i for i in have if i not in texts]
    if gone:
        tbl.delete("id in (" + ",".join("'" + i.replace("'", "''") + "'" for i in gone) + ")")
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for r in tbl.to_arrow().to_pylist():
        if r["id"] not in texts:
            continue
        for hit in tbl.search(r["vector"]).metric("cosine").limit(TOP_K + 1).to_list():
            score = 1 - float(hit["_distance"])
            if hit["id"] == r["id"] or hit["id"] not in texts or score < EMBEDDING_MIN:
                continue
            lo, hi = sorted((r["id"], hit["id"]))
            out[(lo, hi)] = edge(lo, hi, "similar_to", "similarity", weight=round(score, 3), props={"method": "embedding", "model": label, "score": round(score, 3)})
    return list(out.values()), label


def compute(nodes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(edges, {"method", "detail"}): embeddings when a model is configured and answers, else word overlap with the reason."""
    tables = [n for n in nodes if n["kind"] in ("table", "view")]
    if len(tables) < 2:
        return [], {"method": "none", "detail": "fewer than two tables"}
    try:
        edges, label = embedding_edges(tables)
        return edges, {"method": "embedding", "detail": label}
    except embedding.EmbeddingError as e:
        return token_edges(tables), {"method": "token", "detail": f"No embedding model used ({e}); similarity is shared column, name and description words"}
