import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    for key in ("CONFIG", "STORE_DIR", "METRICS_DIR", "REFERENCE_ROOT", "TZ", "LOCALE", "AUTO_COMMIT",
                "CACHE_DIR", "EMBEDDER", "EMBED_MODEL", "EMBED_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(f"DEJAVU_{key}", raising=False)
    monkeypatch.setenv("DEJAVU_HOME", str(tmp_path))
    return tmp_path
