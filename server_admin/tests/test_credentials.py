import os
import stat
import subprocess
import sys
from pathlib import Path

import bcrypt
import pytest

from server_admin import credentials

V7 = {"REQUIRE_LOGIN": "1"}
ROOT = Path(__file__).resolve().parents[2]
PASSWORD_KEYS = (
    "POD_PASSWORD",
    "CODE_SERVER_PASSWORD",
    "INVOKE_ADMIN_PASSWORD",
    "CIVITAI_MANAGER_PASSWORD",
    "SERVER_ADMIN_PASSWORD",
)
USERNAME_KEYS = (
    "POD_USERNAME",
    "INVOKE_ADMIN_USERNAME",
    "CIVITAI_MANAGER_USERNAME",
    "SERVER_ADMIN_USERNAME",
    "ONEDRIVE_MANAGER_USERNAME",
)


@pytest.fixture(autouse=True)
def fast_bcrypt(monkeypatch):
    gensalt = bcrypt.gensalt
    monkeypatch.setattr(credentials.bcrypt, "gensalt", lambda: gensalt(4))


def run_cli(path, **env):
    return subprocess.run(
        [sys.executable, "-m", "server_admin.credentials"],
        cwd=ROOT,
        env={"PATH": os.environ["PATH"], "POD_CREDENTIALS_FILE": str(path), **env},
        capture_output=True,
        text=True,
    )


def test_generates_once_and_reuses(tmp_path):
    path = tmp_path / "server-admin" / "credentials.env"
    first = credentials.resolve({}, path)
    second = credentials.resolve({}, path)
    assert len(first["POD_PASSWORD"]) >= 24
    assert first["POD_PASSWORD"] == second["POD_PASSWORD"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_pod_password_applies_everywhere(tmp_path):
    out = credentials.resolve({**V7, "POD_USERNAME": "tom", "POD_PASSWORD": "secret"}, tmp_path / "c")
    assert {out[k] for k in PASSWORD_KEYS} == {"secret"}
    assert {out[k] for k in USERNAME_KEYS} == {"tom"}
    assert bcrypt.checkpw(b"secret", out["ONEDRIVE_MANAGER_PASSWORD_HASH"].encode())


def test_username_defaults_to_admin(tmp_path):
    out = credentials.resolve({**V7, "POD_PASSWORD": "secret"}, tmp_path / "c")
    assert {out[k] for k in USERNAME_KEYS} == {"admin"}


def test_v6_gets_no_invokeai_login(tmp_path):
    """v6 has none, and CivitAI Manager would try to sign in with it."""
    out = credentials.resolve({"POD_PASSWORD": "secret"}, tmp_path / "c")
    assert not [key for key in out if key.startswith("INVOKE_")]
    assert out["CODE_SERVER_PASSWORD"] == out["SERVER_ADMIN_PASSWORD"] == "secret"


def test_app_specific_value_wins(tmp_path):
    out = credentials.resolve(
        {
            "POD_PASSWORD": "secret",
            "CODE_SERVER_PASSWORD": "other",
            "ONEDRIVE_MANAGER_PASSWORD_HASH": "$2b$hash",
        },
        tmp_path / "c",
    )
    assert out["CODE_SERVER_PASSWORD"] == "other"
    assert out["SERVER_ADMIN_PASSWORD"] == "secret"
    assert out["ONEDRIVE_MANAGER_PASSWORD_HASH"] == "$2b$hash"


@pytest.mark.parametrize("blank", ["", "   "])
def test_empty_value_counts_as_unset(tmp_path, blank):
    out = credentials.resolve({"POD_PASSWORD": blank, "CODE_SERVER_PASSWORD": blank}, tmp_path / "c")
    assert len(out["POD_PASSWORD"]) >= 24
    assert out["CODE_SERVER_PASSWORD"] == out["POD_PASSWORD"]


def test_empty_credentials_file_is_regenerated(tmp_path):
    path = tmp_path / "c"
    path.write_text("")
    out = credentials.resolve({}, path)
    assert len(out["POD_PASSWORD"]) >= 24
    assert credentials.resolve({}, path)["POD_PASSWORD"] == out["POD_PASSWORD"]


def test_password_longer_than_bcrypt_allows(tmp_path):
    out = credentials.resolve({"POD_PASSWORD": "x" * 100}, tmp_path / "c")
    assert out["ONEDRIVE_MANAGER_PASSWORD_HASH"].startswith("$2")


def test_supplied_password_is_not_written_to_disk(tmp_path):
    path = tmp_path / "c"
    credentials.resolve({"POD_PASSWORD": "secret"}, path)
    assert not path.exists()


def test_shell_round_trip(tmp_path):
    tricky = "a'b\"c $HOME \\x `id` é"
    script = f'eval "$({sys.executable} -m server_admin.credentials)"; printf %s "$SERVER_ADMIN_PASSWORD"'
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=ROOT,
        env={"PATH": os.environ["PATH"], "POD_PASSWORD": tricky, "POD_CREDENTIALS_FILE": str(tmp_path / "c")},
        capture_output=True,
    )
    assert result.stdout.decode() == tricky


def test_unwritable_path_exits_nonzero(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    path = blocker / "credentials.env"
    result = run_cli(path)
    assert result.returncode != 0
    assert str(path) in result.stderr
    assert result.stdout == ""


def test_password_never_on_stderr(tmp_path):
    path = tmp_path / "c"
    result = run_cli(path)
    assert result.returncode == 0
    assert str(path) in result.stderr
    assert credentials.resolve({}, path)["POD_PASSWORD"] not in result.stderr
