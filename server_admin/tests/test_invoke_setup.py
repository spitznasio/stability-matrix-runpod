import json
import sqlite3

import httpx
import pytest

from server_admin import invoke_setup

BASE = "http://invoke.test"


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(invoke_setup, "POLL_INTERVAL_S", 0)


def make_server(setup_required=True, failures=0, setup_status=200):
    seen = []

    def server(request):
        if len(seen) < failures:
            seen.append("failed")
            raise httpx.ConnectError("refused", request=request)
        seen.append((request.method, request.url.path))
        if request.url.path == "/api/v1/auth/status":
            return httpx.Response(200, json={"setup_required": setup_required, "multiuser_enabled": True})
        server.body = json.loads(request.content)
        return httpx.Response(setup_status, json={"detail": "nope"})

    server.seen = seen
    server.body = None
    return server


def ensure(server, timeout_s=5):
    return invoke_setup.ensure_admin(
        BASE, "admin", "s3cret", timeout_s=timeout_s, transport=httpx.MockTransport(server)
    )


def test_creates_admin_when_required():
    server = make_server()
    assert ensure(server) is True
    assert server.seen[-1] == ("POST", "/api/v1/auth/setup")
    assert server.body == {"username": "admin", "password": "s3cret"}


def test_leaves_existing_admin_alone():
    server = make_server(setup_required=False)
    assert ensure(server) is False
    assert server.body is None


def test_waits_for_invokeai_to_start():
    assert ensure(make_server(failures=3)) is True


def test_times_out():
    with pytest.raises(TimeoutError):
        ensure(make_server(failures=10**9), timeout_s=0.05)


def test_rejection_does_not_leak_password():
    with pytest.raises(RuntimeError) as exc:
        ensure(make_server(setup_status=400))
    assert "nope" in str(exc.value)
    assert "s3cret" not in str(exc.value)


def test_email_username_is_sent_as_email():
    server = make_server()
    invoke_setup.ensure_admin(BASE, "a@b.co", "s3cret", transport=httpx.MockTransport(server))
    assert server.body == {"email": "a@b.co", "password": "s3cret"}


def test_validation_error_does_not_leak_password():
    def server(request):
        if request.url.path == "/api/v1/auth/status":
            return httpx.Response(200, json={"setup_required": True, "multiuser_enabled": True})
        return httpx.Response(422, json={"detail": [{"input": {"password": "s3cret"}}]})

    with pytest.raises(RuntimeError) as exc:
        ensure(server)
    assert "s3cret" not in str(exc.value)


def make_db(path, rows):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE users (user_id TEXT, is_admin BOOLEAN, is_active BOOLEAN)")
    db.executemany("INSERT INTO users VALUES (?, ?, ?)", rows)
    db.commit()
    db.close()


@pytest.mark.parametrize(
    "rows, expected",
    [
        ([("u1", True, True)], True),
        ([("system", True, True)], False),
        ([("u1", True, False)], False),
        ([("u1", False, True)], False),
        ([], False),
    ],
)
def test_has_admin(tmp_path, rows, expected):
    path = tmp_path / "with space.db"
    make_db(path, rows)
    assert invoke_setup.has_admin(path) is expected


def test_has_admin_without_a_usable_database(tmp_path):
    assert invoke_setup.has_admin(tmp_path / "missing.db") is False
    broken = tmp_path / "broken.db"
    broken.write_text("not a database, just some text that is long enough")
    assert invoke_setup.has_admin(broken) is False


def test_refuses_when_sign_in_is_turned_off():
    def server(request):
        return httpx.Response(200, json={"setup_required": False, "multiuser_enabled": False})

    with pytest.raises(RuntimeError, match="multiuser"):
        ensure(server)
