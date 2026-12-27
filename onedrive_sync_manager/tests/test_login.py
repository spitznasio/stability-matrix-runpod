import re

import bcrypt
import pytest
from fastapi.testclient import TestClient

from server_admin.web_security import LoginThrottle


@pytest.fixture
def client(monkeypatch, onedrive_main):
    monkeypatch.setattr(onedrive_main.config, "AUTH_USERNAME", "zoé")
    monkeypatch.setattr(onedrive_main.config, "AUTH_PASSWORD_HASH", bcrypt.hashpw(b"pw", bcrypt.gensalt(4)).decode())
    monkeypatch.setattr(onedrive_main, "login_throttle", LoginThrottle())
    return TestClient(onedrive_main.app, base_url="https://testserver", follow_redirects=False)


def log_in(client, headers=None, **fields):
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text)[1]
    data = {"username": "zoé", "password": "pw", "csrf_token": token, **fields}
    return client.post("/login", data=data, headers=headers)


def test_login_works(client):
    response = log_in(client)
    assert (response.status_code, response.headers["location"]) == (303, "/dashboard")


def test_does_not_redirect_to_another_site(client):
    assert log_in(client, next="//evil.example").headers["location"] == "/dashboard"


def test_other_sites_are_refused(client):
    assert log_in(client, headers={"Sec-Fetch-Site": "same-site"}).status_code == 403


def test_guessing_is_slowed(client):
    for _ in range(LoginThrottle.FREE_FAILURES):
        assert log_in(client, password="wrong").status_code == 401
    assert log_in(client).status_code == 429


def test_failed_login_is_logged_shortened(client, caplog):
    log_in(client, username="x" * 5000)
    assert len(next(r.getMessage() for r in caplog.records if "Login failed" in r.getMessage())) < 200
