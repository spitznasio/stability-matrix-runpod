import yaml

from server_admin.invoke_config import merge_tokens


def test_new_file(tmp_path):
    path = tmp_path / "root" / "invokeai.yaml"
    merge_tokens(path, "civ", "hf")
    config = yaml.safe_load(path.read_text())
    assert config["schema_version"] == "4.0.3"
    assert {t["url_regex"]: t["token"] for t in config["remote_api_tokens"]} == {
        "civitai.com": "civ",
        "civitai.red": "civ",
        "huggingface.co": "hf",
    }


def test_keeps_other_settings_and_tokens(tmp_path):
    path = tmp_path / "invokeai.yaml"
    path.write_text(
        "schema_version: 4.0.2\nmultiuser: true\nremote_api_tokens:\n"
        "- {url_regex: mine.example, token: keep}\n- {url_regex: civitai.com, token: old}\n"
        "- {url_regex: huggingface.co, token: mine-too}\n"
    )
    merge_tokens(path, "new", None)
    config = yaml.safe_load(path.read_text())
    assert config["schema_version"] == "4.0.2"
    assert config["multiuser"] is True
    assert {t["url_regex"]: t["token"] for t in config["remote_api_tokens"]} == {
        "mine.example": "keep",
        "huggingface.co": "mine-too",
        "civitai.com": "new",
        "civitai.red": "new",
    }


def test_no_tokens_leaves_file_alone(tmp_path):
    path = tmp_path / "invokeai.yaml"
    merge_tokens(path, None, None)
    assert not path.exists()
    path.write_text("# mine\nschema_version: 4.0.3\n")
    merge_tokens(path, None, "")
    assert path.read_text() == "# mine\nschema_version: 4.0.3\n"
