import re

import pytest
import yaml

from server_admin.invoke_config import PATTERNS, merge_tokens

CIVITAI, CIVITAI_RED, HF = (PATTERNS[host] for host in ("civitai.com", "civitai.red", "huggingface.co"))


def test_new_file(tmp_path):
    path = tmp_path / "root" / "invokeai.yaml"
    merge_tokens(path, "civ", "hf")
    config = yaml.safe_load(path.read_text())
    assert config["schema_version"] == "4.0.3"
    assert {t["url_regex"]: t["token"] for t in config["remote_api_tokens"]} == {
        CIVITAI: "civ",
        CIVITAI_RED: "civ",
        HF: "hf",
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
        HF: "mine-too",
        CIVITAI: "new",
        CIVITAI_RED: "new",
    }


def test_no_tokens_leaves_file_alone(tmp_path):
    path = tmp_path / "invokeai.yaml"
    merge_tokens(path, None, None)
    assert not path.exists()
    path.write_text("# mine\nschema_version: 4.0.3\n")
    merge_tokens(path, None, "")
    assert path.read_text() == "# mine\nschema_version: 4.0.3\n"


# InvokeAI sends the token to any address that re.search() finds the pattern in.
@pytest.mark.parametrize(
    "url, sent",
    [
        ("https://civitai.com/api/download/models/1", True),
        ("https://www.civitai.com/api/download/models/1", True),
        ("https://evil.example/civitai.com/", False),
        ("https://evil.example/?x=https://civitai.com/", False),
        ("https://civitai.com.evil.example/", False),
        ("https://notcivitai.com/", False),
        ("https://civitaiXcom/", False),
        ("https://civitai.com@evil.example/", False),
        ("http://civitai.com/x", False),
    ],
)
def test_token_goes_only_to_its_own_site(url, sent):
    assert any(re.search(pattern, url) for pattern in PATTERNS.values()) == sent


def test_old_loose_patterns_are_tightened_without_a_new_token(tmp_path):
    path = tmp_path / "invokeai.yaml"
    path.write_text("schema_version: 4.0.3\nremote_api_tokens:\n- {url_regex: civitai.com, token: old}\n")
    merge_tokens(path, None, None)
    assert yaml.safe_load(path.read_text())["remote_api_tokens"] == [{"url_regex": CIVITAI, "token": "old"}]


def test_running_twice_changes_nothing(tmp_path):
    path = tmp_path / "invokeai.yaml"
    merge_tokens(path, "civ", "hf", schema_version="4.0.2")
    first = path.read_text()
    merge_tokens(path, "civ", "hf", schema_version="4.0.2")
    assert path.read_text() == first
    assert first.startswith("schema_version: 4.0.2")
