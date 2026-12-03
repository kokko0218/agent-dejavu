import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    for key in ("CONFIG", "STORE_DIR", "METRICS_DIR", "REFERENCE_ROOT", "TZ", "LOCALE", "AUTO_COMMIT"):
        monkeypatch.delenv(f"DEJAVU_{key}", raising=False)
    monkeypatch.setenv("DEJAVU_HOME", str(tmp_path))
    return tmp_path
