import builtins
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dejavu import add, index, search, set_state, supersede, topk, unset_state
from dejavu.cli import main
from dejavu.embedders import FakeEmbedder


@pytest.fixture
def embedding_server():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body, self.headers.get("Authorization")))
            vectors = [[float(i + 1), 0.0] for i in range(len(body["input"]))]
            payload = {"embeddings": vectors}
            if self.path == "/v1/embeddings":
                payload = {"data": [{"index": i, "embedding": vectors[i]}
                                    for i in reversed(range(len(vectors)))]}
            if body["model"] == "reject":
                self.send_error(503, self.headers.get("Authorization", "unavailable"))
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            worker.join()


def test_fake_embedding_is_deterministic():
    texts = ["compiler cache", "ocean tide", ""]
    vectors = FakeEmbedder().embed(texts)
    assert vectors == FakeEmbedder().embed(texts)
    assert vectors[0] != vectors[1]
    assert len(vectors[0]) == 64
    assert vectors[2] == [0.0] * 64


def test_cache_reuses_vectors_and_invalidates_changed_records(monkeypatch):
    monkeypatch.setenv("DEJAVU_EMBEDDER", "fake")
    set_state("build.mode", "Compile in debug mode.")
    assert index() == {"ok": True, "indexed": 1, "cached": 0, "total": 1}
    assert index()["cached"] == 1
    set_state("build.mode", "Compile in release mode.")
    assert index()["indexed"] == 1
    assert index()["cached"] == 1


def test_cache_separates_providers_and_models(monkeypatch, embedding_server, isolated_home):
    url, requests = embedding_server
    monkeypatch.setenv("DEJAVU_EMBED_BASE_URL", url)
    monkeypatch.setenv("DEJAVU_EMBED_MODEL", "shared-model")
    monkeypatch.setenv("DEJAVU_EMBED_API_KEY", "stub-private-key")
    add("fact", "Cache build outputs.")
    for provider in ("fake", "ollama", "openai"):
        monkeypatch.setenv("DEJAVU_EMBEDDER", provider)
        assert index()["indexed"] == 1
        assert index()["cached"] == 1

    monkeypatch.setenv("DEJAVU_EMBED_MODEL", "next-model")
    assert index()["indexed"] == 1
    assert [body["model"] for _, body, _ in requests] == ["shared-model", "shared-model", "next-model"]
    assert len(list((isolated_home / "cache/embeddings").iterdir())) == 4


def test_search_orders_related_records_and_ignores_inactive(monkeypatch):
    monkeypatch.setenv("DEJAVU_EMBEDDER", "fake")
    unrelated = add("fact", "Migrating whales travel through deep oceans.")["record"]
    old = add("fact", "Compiler cache for compiler cache builds.")["record"]
    related = supersede(old["id"], "Cache compiler artifacts to speed up builds.")["record"]
    set_state("compiler.cache", "Compiler cache compiler cache")
    unset_state("compiler.cache", reason="done:finished")
    add("fact", "Compiler cache artifacts", valid_until="2001-01-01")

    hits = search("compiler cache builds")["records"]
    assert [hit["record"]["id"] for hit in hits] == [related["id"], unrelated["id"]]
    assert index()["cached"] == 2


def test_large_store_fusion_without_numpy(monkeypatch):
    monkeypatch.setenv("DEJAVU_EMBEDDER", "fake")
    original_import = builtins.__import__
    attempts = []

    def without_numpy(name, *args, **kwargs):
        if name == "numpy":
            attempts.append(name)
            raise ModuleNotFoundError(name)
        return original_import(name, *args, **kwargs)

    for number in range(20):
        add("fact", f"Migrating whales travel through oceans, observation {number}.")
    related = add("fact", "Cache compiler artifacts to speed up builds.")["record"]
    monkeypatch.setattr(builtins, "__import__", without_numpy)
    result = search("compiler cache builds")
    assert attempts == ["numpy"]
    assert "warning" not in result
    assert result["records"][0]["record"]["id"] == related["id"]


def test_hub_penalty_with_numpy(monkeypatch):
    pytest.importorskip("numpy")
    monkeypatch.setenv("DEJAVU_EMBEDDER", "fake")
    for number in range(20):
        add("fact", f"Migrating whales travel through oceans, observation {number}.")
    related = add("fact", "Cache compiler artifacts to speed up builds.")["record"]
    assert search("compiler cache builds")["records"][0]["record"]["id"] == related["id"]


@pytest.mark.parametrize("provider", ["ollama", "openai"])
def test_http_providers(provider, monkeypatch, embedding_server, isolated_home, capsys):
    url, requests = embedding_server
    monkeypatch.setenv("DEJAVU_EMBEDDER", provider)
    monkeypatch.setenv("DEJAVU_EMBED_BASE_URL", url)
    monkeypatch.setenv("OPENAI_API_KEY", "fallback-stub-key")
    monkeypatch.setenv("DEJAVU_EMBED_API_KEY", "preferred-stub-key")
    add("fact", "Cache compiler objects.")
    add("fact", "Observe migratory birds.")
    assert main(["index"]) == 0
    path, body, auth = requests[0]
    assert body["input"] == ["Cache compiler objects.", "Observe migratory birds."]
    if provider == "ollama":
        assert (path, body["model"], body["keep_alive"], auth) == (
            "/api/embed", "nomic-embed-text", "2h", None,
        )
    else:
        assert (path, body["model"], auth) == (
            "/v1/embeddings", "text-embedding-3-small", "Bearer preferred-stub-key",
        )
        monkeypatch.delenv("DEJAVU_EMBED_API_KEY")
    assert main(["search", "Cache compiler objects.", "--json", "-k", "1"]) == 0
    assert len(requests) == 2
    assert requests[1][2] == ("Bearer fallback-stub-key" if provider == "openai" else None)
    output = capsys.readouterr()
    cache = "".join(path.read_text() for path in (isolated_home / "cache").rglob("*.json"))
    assert "stub-key" not in cache + output.out + output.err


def test_search_rebuilds_a_malformed_cached_vector(monkeypatch, embedding_server, isolated_home):
    url, _ = embedding_server
    monkeypatch.setenv("DEJAVU_EMBEDDER", "ollama")
    monkeypatch.setenv("DEJAVU_EMBED_BASE_URL", url)
    add("fact", "Cache compiler objects.")
    assert index()["indexed"] == 1
    cache = isolated_home / "cache/embeddings"
    namespace = next(cache.iterdir())
    original = next((namespace / "2").glob("*.json"))
    (namespace / "2" / original.name).write_text("[1]")
    assert search("compiler")["records"]
    assert json.loads(original.read_text()) == [1.0, 0.0]


def test_dimension_changes_keep_vectors_separate(monkeypatch, isolated_home):
    monkeypatch.setenv("DEJAVU_EMBEDDER", "fake")
    monkeypatch.setattr(FakeEmbedder, "embed", lambda self, texts: [[1.0, 0.0] for _ in texts])
    add("fact", "Cache compiler objects.")
    assert index()["indexed"] == 1
    monkeypatch.setattr(FakeEmbedder, "embed", lambda self, texts: [[1.0, 0.0, 0.0] for _ in texts])
    add("fact", "Observe migratory birds.")
    assert index() == {"ok": True, "indexed": 2, "cached": 0, "total": 2}
    assert search("compiler")["records"]
    assert index()["cached"] == 2
    namespace = next((isolated_home / "cache/embeddings").iterdir())
    assert len(list((namespace / "2").glob("*.json"))) == 1
    assert len(list((namespace / "3").glob("*.json"))) == 2


def test_disabled_embedder_warns_and_uses_existing_ranking(capsys):
    add("fact", "Cache compiler objects.")
    capsys.readouterr()
    assert main(["search", "cache compiler objects", "--json"]) == 0
    output = capsys.readouterr()
    assert output.err == "semantic search unavailable: embedder is disabled; using lexical ranking\n"
    assert json.loads(output.out)["records"] == [
        {"score": score, "record": record} for score, record in topk("cache compiler objects")
    ]


def test_provider_error_falls_back_without_printing_response_body(monkeypatch, embedding_server, capsys):
    url, _ = embedding_server
    monkeypatch.setenv("DEJAVU_EMBEDDER", "openai")
    monkeypatch.setenv("DEJAVU_EMBED_MODEL", "reject")
    monkeypatch.setenv("DEJAVU_EMBED_API_KEY", "preferred-stub-key")
    monkeypatch.setenv("DEJAVU_EMBED_BASE_URL", url)
    add("fact", "Cache compiler objects.")
    capsys.readouterr()
    assert main(["search", "cache compiler objects"]) == 0
    output = capsys.readouterr()
    assert "Cache compiler objects." in output.out
    assert output.err == "semantic search unavailable: openai returned HTTP 503; using lexical ranking\n"


def test_unreachable_ollama_falls_back_without_starting(monkeypatch, capsys):
    monkeypatch.setenv("DEJAVU_EMBEDDER", "ollama")
    monkeypatch.setenv("DEJAVU_EMBED_BASE_URL", "http://127.0.0.1:1")
    add("fact", "Cache compiler objects.")
    capsys.readouterr()
    assert main(["search", "cache compiler objects"]) == 0
    output = capsys.readouterr()
    assert "Cache compiler objects." in output.out
    assert output.err == "semantic search unavailable: ollama is unreachable; using lexical ranking\n"
