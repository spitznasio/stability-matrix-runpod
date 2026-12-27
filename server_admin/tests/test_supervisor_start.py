"""Starting services: what must and must not be launched."""

import os
import re

import pytest
from fastapi.testclient import TestClient

from server_admin import main, supervisor
from server_admin.supervisor import LoginNotConfigured, ManagedService, ServiceManager, build_services

LOGINS = {
    "REQUIRE_LOGIN": "1",
    "CODE_SERVER_PASSWORD": "pw",
    "CIVITAI_MANAGER_USERNAME": "admin",
    "CIVITAI_MANAGER_PASSWORD": "pw",
    "INVOKE_ADMIN_USERNAME": "admin",
    "INVOKE_ADMIN_PASSWORD": "pw",
    "ARIA2_RPC_SECRET": "s",
}


@pytest.fixture
def launched(monkeypatch, tmp_path):
    """Records launches instead of making them, on an empty state directory."""
    calls = []

    class FakePopen:
        pid = 4242

        def __init__(self, cmd, **kwargs):
            calls.append((cmd, kwargs["env"]))

    monkeypatch.setattr(supervisor, "STATE_DIR", tmp_path)
    monkeypatch.setattr(supervisor, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(supervisor.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(ManagedService, "_discover_pid", lambda self: None)
    return calls


def set_env(monkeypatch, env):
    for key in LOGINS:
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("key", list(build_services({})))
def test_pattern_matches_the_service_but_not_commands_about_it(key):
    spec = build_services({})[key]
    pattern = re.compile(spec.match_pattern)
    assert pattern.search(" ".join(spec.start_cmd))
    for action in ("start", "restart", "status"):
        assert not pattern.search(f"/opt/apps-venv/bin/python -m server_admin.supervisor {action} {key}")
        assert not pattern.search(f"/bin/bash /usr/local/bin/pod-service {action} {key}")
        assert not pattern.search(f"bash -c service_ctl {action} {key}")


def test_code_server_real_process_is_recognised():
    pattern = build_services({})["code-server"].match_pattern
    assert re.search(pattern, "/usr/lib/code-server/lib/node /usr/lib/code-server --bind-addr 0.0.0.0:8080 --auth none")


@pytest.mark.parametrize(
    "key, missing",
    [
        ("code-server", "CODE_SERVER_PASSWORD"),
        ("civitai-manager", "CIVITAI_MANAGER_USERNAME"),
        ("civitai-manager", "CIVITAI_MANAGER_PASSWORD"),
    ],
)
@pytest.mark.parametrize("blank", [None, "", "  "])
@pytest.mark.parametrize("require_login", ["", "1"])  # v6, v7
def test_refuses_to_start_without_login(monkeypatch, launched, key, missing, blank, require_login):
    env = {**LOGINS, "POD_PASSWORD": "pw", "REQUIRE_LOGIN": require_login}
    env.pop(missing)
    if blank is not None:
        env[missing] = blank
    set_env(monkeypatch, env)
    service = ManagedService(build_services(os.environ)[key])
    with pytest.raises(LoginNotConfigured, match=missing):
        service.start()
    assert launched == []


def test_restart_without_login_leaves_the_service_running(monkeypatch, launched):
    set_env(monkeypatch, {"REQUIRE_LOGIN": "1"})
    service = ManagedService(build_services(os.environ)["code-server"])
    monkeypatch.setattr(service, "stop", lambda: pytest.fail("must not stop it"))
    with pytest.raises(LoginNotConfigured):
        service.restart()


def test_v6_needs_no_invokeai_login(monkeypatch, launched):
    set_env(monkeypatch, {k: v for k, v in LOGINS.items() if k != "REQUIRE_LOGIN" and not k.startswith("INVOKE_")})
    for spec in build_services(os.environ).values():
        ManagedService(spec).start()
    assert len(launched) == 5


@pytest.mark.parametrize("admin_exists, host", [(True, "0.0.0.0"), (False, "127.0.0.1")])
def test_invokeai_is_private_until_it_has_an_administrator(monkeypatch, launched, admin_exists, host):
    set_env(monkeypatch, {**LOGINS, "INVOKEAI_HOST": "0.0.0.0"})
    monkeypatch.setattr(supervisor, "has_admin", lambda path: admin_exists)
    ManagedService(build_services(os.environ)["invokeai"]).start()
    assert launched[0][1]["INVOKEAI_HOST"] == host


@pytest.mark.parametrize(
    "allow, host", [(None, "127.0.0.1"), ("", "127.0.0.1"), ("0", "127.0.0.1"), ("1", "0.0.0.0"), ("true", "0.0.0.0")]
)
def test_v6_invokeai_is_private_unless_allowed(monkeypatch, launched, allow, host):
    """v6 has no login of its own. Its image sets INVOKEAI_HOST=0.0.0.0."""
    set_env(monkeypatch, {"INVOKEAI_HOST": "0.0.0.0"})
    monkeypatch.setattr(supervisor, "has_admin", lambda path: pytest.fail("v6 has no accounts"))
    service = ManagedService(build_services(os.environ)["invokeai"])
    # Read when it starts, so an edit on the Environment page applies on restart.
    monkeypatch.delenv("ALLOW_OPEN_INVOKEAI", raising=False)
    if allow is not None:
        monkeypatch.setenv("ALLOW_OPEN_INVOKEAI", allow)
    service.start()
    assert launched[0][1]["INVOKEAI_HOST"] == host


def test_allowing_an_open_v6_does_not_open_v7(monkeypatch, launched):
    set_env(monkeypatch, {**LOGINS, "INVOKEAI_HOST": "0.0.0.0", "ALLOW_OPEN_INVOKEAI": "1"})
    monkeypatch.setattr(supervisor, "has_admin", lambda path: False)
    ManagedService(build_services(os.environ)["invokeai"]).start()
    assert launched[0][1]["INVOKEAI_HOST"] == "127.0.0.1"


def test_crash_recovery_survives_a_service_without_login(monkeypatch, launched):
    set_env(monkeypatch, {"REQUIRE_LOGIN": "1", "ARIA2_RPC_SECRET": "s"})
    monkeypatch.setattr(supervisor.config, "AUTO_RESTART_SERVICES", {"code-server", "aria2-rpc"})
    manager = ServiceManager()
    for key in ("code-server", "aria2-rpc"):
        manager.get(key)._write_desired("running")
    assert manager.check_and_recover() == ["aria2-rpc"]


def test_dashboard_explains_a_refused_start(monkeypatch, launched, admin_session):
    set_env(monkeypatch, {"REQUIRE_LOGIN": "1"})
    response = TestClient(main.app).post("/services/code-server/start", headers={**admin_session, "HX-Request": "true"})
    assert response.status_code == 200
    assert "CODE_SERVER_PASSWORD" in response.text
