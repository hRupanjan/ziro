import importlib
import yaml


def test_load_agent_config_returns_system_prompt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config_data = {"system_prompt": "You are a pirate. Respond only in pirate speak."}
    (tmp_path / "agent_config.yaml").write_text(yaml.dump(config_data))

    import app.core.config as config
    importlib.reload(config)
    result = config.load_agent_config()

    assert result["system_prompt"] == "You are a pirate. Respond only in pirate speak."


def test_load_agent_config_missing_file_returns_empty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    import app.core.config as config
    importlib.reload(config)
    result = config.load_agent_config()

    assert result == {}


def test_load_agent_config_missing_key_returns_empty_string(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "agent_config.yaml").write_text(yaml.dump({"other_key": "value"}))

    import app.core.config as config
    importlib.reload(config)
    result = config.load_agent_config()

    assert result.get("system_prompt", "") == ""
