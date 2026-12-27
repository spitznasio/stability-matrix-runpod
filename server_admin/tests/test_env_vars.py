import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server_admin import env_vars, main

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def overrides(monkeypatch, tmp_path):
    path = tmp_path / "server-admin" / "env-overrides.env"
    monkeypatch.setattr(env_vars, "OVERRIDES_DIR", path.parent)
    monkeypatch.setattr(env_vars, "OVERRIDES_FILE", path)
    # set_value() changes os.environ; put it back afterwards.
    monkeypatch.setattr(os, "environ", os.environ.copy())
    return path


def boot(path, **env):
    """The variables a boot script gets from the saved file."""
    result = subprocess.run(
        ["bash", "-c", f'eval "$({sys.executable} -m server_admin.env_vars)"; env -0'],
        cwd=ROOT,
        env={"PATH": os.environ["PATH"], "SERVER_ADMIN_ENV_OVERRIDES_DIR": str(path.parent), **env},
        capture_output=True,
        check=True,
    )
    return dict(entry.split("=", 1) for entry in result.stdout.decode().split("\0") if entry)


@pytest.mark.parametrize("breaker", ["\n", "\r", "\0", "\x85", "\u2028", "\x1b"])
def test_control_characters_are_refused(overrides, breaker):
    with pytest.raises(ValueError):
        env_vars.set_value("CIVITAI_API_TOKEN", f"a{breaker}LD_PRELOAD=/workspace/evil.so")
    assert not overrides.exists()
    assert "evil" not in os.environ.get("CIVITAI_API_TOKEN", "")


def test_unknown_names_are_dropped_on_read_and_write(overrides):
    overrides.parent.mkdir()
    overrides.write_text("LD_PRELOAD=/workspace/evil.so\nONEDRIVE_TENANT_ID=mine\n")
    env_vars.set_value("CIVITAI_API_TOKEN", "hf")
    assert overrides.read_text() == "CIVITAI_API_TOKEN=hf\nONEDRIVE_TENANT_ID=mine\n"


def test_boot_never_runs_what_the_file_says(overrides, tmp_path):
    overrides.parent.mkdir()
    marker = tmp_path / "ran"
    overrides.write_text(
        f"touch {marker}\nLD_PRELOAD=/workspace/evil.so\nONEDRIVE_CLIENT_ID=$(touch {marker})\n"
        f"ONEDRIVE_TENANT_ID=mine; touch {marker}\nexport PATH=/evil\nCIVITAI_API_TOKEN='a'\n"
    )
    env = boot(overrides)
    assert not marker.exists()
    assert "LD_PRELOAD" not in env and env["PATH"] != "/evil"
    assert env["CIVITAI_API_TOKEN"] == "a"


def test_saved_values_reach_the_boot_script_unchanged(overrides):
    tricky = "a'b\"c $HOME \\x `id` #é;&"
    env_vars.set_value("POD_PASSWORD", tricky)
    assert boot(overrides, POD_PASSWORD="template")["POD_PASSWORD"] == tricky


def test_boot_without_saved_values(overrides):
    assert boot(overrides, POD_PASSWORD="template")["POD_PASSWORD"] == "template"


def test_file_is_private_even_if_it_was_not(overrides):
    overrides.parent.mkdir()
    overrides.write_text("")
    overrides.chmod(0o644)
    env_vars.set_value("CIVITAI_API_TOKEN", "hf")
    assert stat.S_IMODE(overrides.stat().st_mode) == 0o600
    assert [p.name for p in overrides.parent.iterdir()] == [overrides.name]


def test_simultaneous_saves_all_survive(overrides):
    keys = [spec.key for spec in env_vars.REGISTRY][:12]
    threads = [threading.Thread(target=env_vars.set_value, args=(key, "v")) for key in keys]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(env_vars._read_overrides()) == set(keys)


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_secret_is_never_saved(overrides, admin_session, monkeypatch, blank):
    os.environ.pop("SERVER_ADMIN_SESSION_SECRET", None)
    response = TestClient(main.app).post(
        "/environment/SERVER_ADMIN_SESSION_SECRET", data={"value": blank}, headers=admin_session
    )
    assert response.status_code == 200
    assert "SERVER_ADMIN_SESSION_SECRET" not in os.environ
    assert not overrides.exists()


def test_page_explains_a_refused_value(overrides, admin_session):
    response = TestClient(main.app).post(
        "/environment/CIVITAI_API_TOKEN", data={"value": "a\nb"}, headers={**admin_session, "HX-Request": "true"}
    )
    assert response.status_code == 200
    assert "line break" in response.text
