import importlib.util
import json
from datetime import datetime, timezone

import pytest

from dejavu.config import load_config, workspace_today


def test_defaults(tmp_path):
    config = load_config()
    assert config.home == config.reference_root == tmp_path
    assert config.store_dir == tmp_path / "records"
    assert config.metrics_dir == tmp_path / "metrics"
    assert config.context_dir == tmp_path / "context"
    assert config.locale == "en"
    assert config.auto_commit is False
    assert workspace_today() == datetime.now().astimezone().date()


def test_fallback_home(tmp_path, monkeypatch):
    monkeypatch.delenv("DEJAVU_HOME")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert load_config().home == tmp_path / "xdg/dejavu"
    monkeypatch.delenv("XDG_DATA_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert load_config().home == tmp_path / ".local/share/dejavu"


def test_json_and_overrides(tmp_path, monkeypatch):
    data = dict(store_dir="ledgers", metrics_dir="stats", context_dir="notes",
                reference_root="repo", tz="UTC", locale="ja", auto_commit=True)
    (tmp_path / "dejavu.json").write_text(json.dumps(data))
    config = load_config()
    for key in ("store_dir", "metrics_dir", "context_dir", "reference_root"):
        assert getattr(config, key) == tmp_path / data[key]
    assert (config.tz, config.locale, config.auto_commit) == ("UTC", "ja", True)
    override = tmp_path / "alternate"
    for key in ("STORE_DIR", "METRICS_DIR", "REFERENCE_ROOT"):
        monkeypatch.setenv("DEJAVU_" + key, str(override))
    monkeypatch.setenv("DEJAVU_LOCALE", "en")
    monkeypatch.setenv("DEJAVU_TZ", "Invalid/Zone")
    monkeypatch.setenv("DEJAVU_AUTO_COMMIT", "0")
    config = load_config()
    assert config.store_dir == config.metrics_dir == config.reference_root == override
    assert config.locale == "en" and not config.auto_commit
    assert workspace_today() == datetime.now(timezone.utc).date()


def test_explicit_config(tmp_path, monkeypatch):
    (tmp_path / "dejavu.json").write_text('{"locale":"ja"}')
    custom = tmp_path / "custom.json"
    custom.write_text('{"locale":"en","home":"ignored"}')
    monkeypatch.setenv("DEJAVU_CONFIG", str(custom))
    assert load_config().locale == "en"
    assert load_config().home == tmp_path
    monkeypatch.delenv("DEJAVU_HOME")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert load_config().home == tmp_path / "dejavu/ignored"


def test_toml(tmp_path):
    if not any(importlib.util.find_spec(name) for name in ("tomllib", "tomli")):
        pytest.skip("TOML reader is optional")
    (tmp_path / "dejavu.json").write_text('{"locale":"en"}')
    (tmp_path / "dejavu.toml").write_text('locale = "ja"\nauto_commit = true\n')
    assert load_config().locale == "ja"
    assert load_config().auto_commit


def test_missing_toml_reader_explains_options(tmp_path, monkeypatch):
    from dejavu import config

    def missing(name):
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(config, "import_module", missing)
    (tmp_path / "dejavu.toml").write_text('locale = "en"\n')
    with pytest.raises(ValueError, match=r"agent-dejavu\[toml\] or use JSON"):
        load_config()
