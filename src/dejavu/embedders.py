"""Embedding providers with a standard-library HTTP transport."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
from http.client import HTTPException
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ._retrieval import _tokenize


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]:
        ...


class EmbeddingUnavailable(Exception):
    """An embedding failure with a safe diagnostic for users."""


def unit_vector(vector, dimension):
    if not isinstance(vector, list) or not dimension or len(vector) != dimension:
        raise ValueError("invalid vector dimension")
    if any(type(value) not in (int, float) or not math.isfinite(value) for value in vector):
        raise ValueError("invalid vector values")
    scale = max(map(abs, vector))
    if not scale:
        return [0.0] * dimension
    scaled = [value / scale for value in vector]
    norm = math.hypot(*scaled)
    return [value / norm for value in scaled]


class FakeEmbedder:
    name = "fake"

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * 64
            for token in _tokenize(text):
                digest = hashlib.sha256(token.encode()).digest()
                vector[digest[0] % 64] += 1 if digest[1] & 1 else -1
            vectors.append(vector)
        return vectors


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _HTTPEmbedder:
    def __init__(self, name, model, base_url, *, autostart=False):
        self.name = name
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.autostart = autostart

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        headers = {"Content-Type": "application/json"}
        body = {"model": self.model, "input": texts}
        if self.name == "openai":
            key = os.environ.get("DEJAVU_EMBED_API_KEY") or os.environ.get("OPENAI_API_KEY")
            if not key:
                raise EmbeddingUnavailable("OpenAI-compatible API key is missing")
            headers["Authorization"] = "Bearer " + key
            suffix = "/embeddings" if self.base_url.endswith("/v1") else "/v1/embeddings"
        else:
            suffix = "/api/embed"
            body["keep_alive"] = "2h"

        try:
            request = Request(self.base_url + suffix, json.dumps(body).encode(), headers)
            with build_opener(_NoRedirect).open(request, timeout=15) as response:
                payload = json.load(response)
            if self.name == "ollama":
                vectors = payload["embeddings"]
            else:
                indexed = sorted(payload["data"], key=lambda item: item["index"])
                if [item["index"] for item in indexed] != list(range(len(texts))):
                    raise ValueError("invalid embedding indices")
                vectors = [item["embedding"] for item in indexed]
            if not isinstance(vectors, list) or len(vectors) != len(texts):
                raise ValueError("invalid embedding count")
            dimension = len(vectors[0])
            for vector in vectors:
                unit_vector(vector, dimension)
            return vectors
        except HTTPError as exc:
            raise EmbeddingUnavailable(f"{self.name} returned HTTP {exc.code}") from None
        except (URLError, OSError, HTTPException) as exc:
            if (self.autostart and isinstance(getattr(exc, "reason", exc), ConnectionRefusedError)
                    and urlsplit(self.base_url).hostname in {"localhost", "127.0.0.1", "::1"}):
                self.autostart = False
                try:
                    subprocess.Popen(["ollama", "serve"], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
                except OSError:
                    pass
            raise EmbeddingUnavailable(f"{self.name} is unreachable") from None
        except (ValueError, TypeError, KeyError, OverflowError):
            raise EmbeddingUnavailable(f"{self.name} returned an invalid embedding response") from None


def configured_embedder(config) -> tuple[Embedder, str, str]:
    """Return the provider, model, and endpoint used to namespace cached vectors."""
    name = config.embedder
    if name == "none":
        raise EmbeddingUnavailable("embedder is disabled")
    if name == "fake":
        return FakeEmbedder(), config.embed_model or "feature-hash-64-v1", ""
    if name == "ollama":
        model = config.embed_model or "nomic-embed-text"
        base_url = config.embed_base_url or "http://127.0.0.1:11434"
    elif name == "openai":
        model = config.embed_model or "text-embedding-3-small"
        base_url = config.embed_base_url or "https://api.openai.com"
    else:
        raise EmbeddingUnavailable("unknown embedder")
    return _HTTPEmbedder(name, model, base_url, autostart=name == "ollama" and config.ollama_autostart), model, base_url.rstrip("/")
