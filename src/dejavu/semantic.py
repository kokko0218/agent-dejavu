"""Cache embeddings and rank current memory with semantic and lexical scores."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

from . import store
from ._persistence import _current_view
from ._retrieval import _bm25, _record_corpus_text, _tokenize, currently_valid
from .config import load_config
from .embedders import EmbeddingUnavailable, configured_embedder, unit_vector

_BATCH_SIZE = 32


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, separators=(",", ":"), allow_nan=False)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _documents(store_dir):
    return [record for record in _current_view(store_dir).values() if currently_valid(record)]


def _document_text(record):
    return " ".join(filter(None, (_record_corpus_text(record).strip(), record.get("detail"))))


def _document_cache(config, embedder, model, endpoint):
    return config.cache_dir / "embeddings" / _digest([embedder.name, model, endpoint])


def _record_vectors(cache, embedder, records, texts, dimension, *, allow_dimension_change=False):
    """Fill one dimension of the cache with independently replaceable vectors."""
    keys = [_digest(record) for record in records]
    vectors = {}
    if dimension:
        for key in dict.fromkeys(keys):
            path = cache / str(dimension) / (key + ".json")
            try:
                vectors[key] = unit_vector(_read_json(path), dimension)
            except (ValueError, OverflowError):
                pass
    missing = [(key, text) for key, text in dict(zip(keys, texts)).items() if key not in vectors]
    for start in range(0, len(missing), _BATCH_SIZE):
        batch = missing[start:start + _BATCH_SIZE]
        embedded = embedder.embed([text[:1500] for _, text in batch])
        actual = len(embedded[0])
        changed = dimension is not None and dimension != actual
        if changed and (not allow_dimension_change or start):
            raise EmbeddingUnavailable("embedding dimension changed during search or indexing")
        for (key, _), vector in zip(batch, embedded):
            _write_json(cache / str(actual) / (key + ".json"), vector)
            vectors[key] = unit_vector(vector, actual)
        if changed:
            # A model can change dimension in place. Reuse this batch at the new dimension.
            refreshed, indexed, _ = _record_vectors(cache, embedder, records, texts, actual)
            return refreshed, len(batch) + indexed, actual
        dimension = actual
    return [vectors[key] for key in keys], len(missing), dimension


def index(*, store_dir=None):
    """Embed new or changed eligible records and report indexed and cached counts."""
    config = load_config()
    embedder, model, endpoint = configured_embedder(config)
    records = _documents(Path(store_dir).expanduser() if store_dir is not None else config.store_dir)
    cache = _document_cache(config, embedder, model, endpoint)
    marker = cache / "dimension.json"
    dimension = _read_json(marker)
    if type(dimension) is not int or dimension <= 0:
        dimension = None
    _, indexed, actual = _record_vectors(cache, embedder, records, list(map(_document_text, records)),
                                         dimension, allow_dimension_change=True)
    if actual != dimension:
        _write_json(marker, actual)
    return {"ok": True, "indexed": indexed, "cached": len(records) - indexed, "total": len(records)}


def _zscores(values):
    mean = sum(values) / len(values)
    deviation = math.sqrt(sum((value - mean) ** 2 for value in values) / len(values)) or 1.0
    return [(value - mean) / deviation for value in values]


def _hub_penalties(vectors):
    try:
        import numpy as np
    except ImportError:
        return None

    # Use a bounded sample of corpus vectors as reference queries and skip self matches.
    matrix = np.asarray(vectors)
    size = len(matrix)
    sample = np.linspace(0, size - 1, min(size, 64), dtype=int)
    similarities = matrix @ matrix[sample].T
    similarities[sample, np.arange(len(sample))] = -np.inf
    top = np.argsort(-similarities, axis=0, kind="stable")[:min(10, size - 1)]
    counts = np.bincount(top.ravel(), minlength=size)
    return [math.log1p(count) for count in counts]


def _rank(text, records, texts, query, vectors, config):
    cosine = [sum(a * b for a, b in zip(query, vector)) for vector in vectors]
    bm25 = _bm25(texts, sorted(set(_tokenize(text)))) or [0.0] * len(records)
    large_store = len(records) >= config.min_store_size
    if large_store:
        cosine = _zscores(cosine)
        cap = config.bm25_z_cap
        bm25 = [max(-cap, min(cap, score)) for score in _zscores(bm25)]
    scores = [semantic + config.bm25_weight * lexical for semantic, lexical in zip(cosine, bm25)]
    if config.hub_alpha and large_store:
        penalties = _hub_penalties(vectors)
        if penalties is not None:
            scores = [score - config.hub_alpha * penalty for score, penalty in zip(scores, _zscores(penalties))]
    ranked = zip(scores, records)
    if large_store and config.search_min_score > 0:
        ranked = (item for item in ranked if item[0] >= config.search_min_score)
    return sorted(ranked, key=lambda item: item[0], reverse=True)


def search(text: str, *, k: int = 6, store_dir=None) -> dict:
    """Return ranked hits, with a warning field when lexical fallback is used."""
    config = load_config()
    directory = Path(store_dir).expanduser() if store_dir is not None else config.store_dir
    warning = None
    try:
        embedder, model, endpoint = configured_embedder(config)
        records = _documents(directory) if k > 0 and text.strip() else []
        hits = []
        if records:
            vector = embedder.embed([text[:2000]])[0]
            dimension = len(vector)
            query = unit_vector(vector, dimension)
            texts = list(map(_document_text, records))
            cache = _document_cache(config, embedder, model, endpoint)
            vectors, _, _ = _record_vectors(cache, embedder, records, texts, dimension)
            marker = cache / "dimension.json"
            if _read_json(marker) != dimension:
                _write_json(marker, dimension)
            hits = _rank(text, records, texts, query, vectors, config)[:k]
    except EmbeddingUnavailable as exc:
        warning = f"semantic search unavailable: {exc}; using lexical ranking"
        hits = store.topk(text, k=k, store_dir=directory)
    result = {"ok": True, "records": [{"score": score, "record": record} for score, record in hits]}
    if warning:
        result["warning"] = warning
    return result
