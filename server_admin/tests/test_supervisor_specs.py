import pytest

from server_admin import env_vars, supervisor
from server_admin.supervisor import build_services
from server_admin.telemetry import health

V7 = {
    "APPS_DIR": "/opt/apps",
    "INVOKEAI_EXECUTABLE": "/opt/venv/bin/invokeai-web",
    "UVICORN_EXECUTABLE": "/opt/apps-venv/bin/uvicorn",
}


def _after(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def test_defaults_match_v6():
    services = build_services({})
    assert services["invokeai"].start_cmd == ["/usr/local/bin/invokeai-web"]
    assert services["invokeai"].env_overrides == {
        "INVOKEAI_ROOT": "/workspace/invokeai",
        "INVOKEAI_HOST": "0.0.0.0",
        "INVOKEAI_PORT": "9090",
    }
    for key in ("civitai-manager", "onedrive-sync"):
        assert services[key].start_cmd[0] == "uvicorn"
        assert _after(services[key].start_cmd, "--app-dir") == "/opt"


def test_v7_paths():
    services = build_services(V7)
    assert services["invokeai"].start_cmd == ["/opt/venv/bin/invokeai-web"]
    for key in ("civitai-manager", "onedrive-sync"):
        assert services[key].start_cmd[0] == "/opt/apps-venv/bin/uvicorn"
        assert _after(services[key].start_cmd, "--app-dir") == "/opt/apps"


@pytest.mark.parametrize("env", [{}, {"CODE_SERVER_PASSWORD": ""}, {"CODE_SERVER_PASSWORD": "pw"}, V7])
def test_code_server_always_asks_for_a_password(env):
    assert _after(build_services(env)["code-server"].start_cmd, "--auth") == "password"


def test_code_server_password_is_passed_privately():
    spec = build_services({"CODE_SERVER_PASSWORD": "pw"})["code-server"]
    assert _after(spec.start_cmd, "--auth") == "password"
    assert spec.env_overrides["PASSWORD"] == "pw"
    assert "pw" not in spec.start_cmd


def test_v7_vars_registered():
    for key in (
        "POD_USERNAME",
        "POD_PASSWORD",
        "CODE_SERVER_PASSWORD",
        "INVOKE_ADMIN_USERNAME",
        "INVOKE_ADMIN_PASSWORD",
    ):
        spec = env_vars.get_spec(key)
        assert spec.owner_service is None
        assert spec.sensitive == key.endswith("PASSWORD")


def test_onedrive_health_is_checked():
    assert health.HEALTH_TARGETS["onedrive-sync"][0] == "http://127.0.0.1:8002/health"


@pytest.mark.parametrize("require_login, advice", [("1", "pod-service"), ("", "Server Admin")])
@pytest.mark.parametrize("action", ["start", "restart"])
def test_cli_refuses_to_start_apps_without_logins(monkeypatch, capsys, action, require_login, advice):
    """An SSH session has no passwords in its environment, so starting a
    service from one would bring it up open."""
    monkeypatch.setenv("REQUIRE_LOGIN", require_login)
    # RunPod's own terminal has the template's password, but not the logins
    # that boot works out from it.
    monkeypatch.setenv("POD_PASSWORD", "pw")
    monkeypatch.delenv("CODE_SERVER_PASSWORD", raising=False)
    monkeypatch.setattr("sys.argv", ["supervisor", action, "code-server"])
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *a, **k: pytest.fail("must not launch"))
    with pytest.raises(SystemExit) as exc:
        supervisor._cli()
    assert exc.value.code == 2
    assert advice in capsys.readouterr().err
