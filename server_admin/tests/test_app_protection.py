"""What every web app must refuse, whoever sends it."""

import logging

import pytest
from fastapi.testclient import TestClient

import civitai_manager.main as civitai
import server_admin.main as admin
from server_admin.web_security import LoginThrottle

APPS = pytest.mark.parametrize("app, page", [(admin, "/environment"), (civitai, "/browse")])


@pytest.fixture(autouse=True)
def fresh_throttle(monkeypatch):
    for app in (admin, civitai):
        monkeypatch.setattr(app, "login_throttle", LoginThrottle())


def client(app):
    return TestClient(app.app, base_url="https://testserver", follow_redirects=False)


def logins(monkeypatch, app, username="admin", password="pw"):
    monkeypatch.setattr(app.config, "AUTH_USERNAME", username)
    monkeypatch.setattr(app.config, "AUTH_PASSWORD", password)


@APPS
@pytest.mark.parametrize("username, password", [(None, None), ("admin", None), ("admin", ""), ("", "pw"), ("admin", " ")])
def test_closed_when_login_is_not_configured(monkeypatch, app, page, username, password):
    logins(monkeypatch, app, username, password)
    for path in (page, "/login"):
        response = client(app).get(path)
        assert response.status_code == 503
        assert "PASSWORD" in response.text
    sent = {"username": username or "", "password": password or ""}
    assert client(app).post("/login", data=sent).status_code == 503
    assert client(app).get("/health").status_code == 200


def test_services_cannot_be_controlled_without_login(monkeypatch):
    monkeypatch.setattr(admin.service_manager, "get", lambda key: pytest.fail("must not be reached"))
    logins(monkeypatch, admin, None, None)
    assert client(admin).post("/services/invokeai/stop").status_code == 503
    logins(monkeypatch, admin)
    response = client(admin).post("/services/invokeai/stop")
    assert response.status_code in (303, 307)
    assert response.headers["location"].startswith("/login")


@APPS
@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        # Every other pod's proxy address counts as the same *site*.
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
    ],
)
def test_other_sites_cannot_send_forms(monkeypatch, app, page, headers):
    logins(monkeypatch, app)
    data = {"username": "admin", "password": "pw"}
    assert client(app).post("/login", data=data, headers=headers).status_code == 403


@APPS
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Sec-Fetch-Site": "same-origin", "Origin": "https://abc-8001.proxy.runpod.net"},
        {"Sec-Fetch-Site": "none"},
        {"Origin": "https://testserver"},
    ],
)
def test_the_apps_own_forms_work(monkeypatch, app, page, headers):
    logins(monkeypatch, app)
    data = {"username": "admin", "password": "pw"}
    assert client(app).post("/login", data=data, headers=headers).status_code == 303


@APPS
def test_session_cookie_is_https_only(monkeypatch, app, page):
    logins(monkeypatch, app)
    cookie = client(app).post("/login", data={"username": "admin", "password": "pw"}).headers["set-cookie"].lower()
    assert "secure" in cookie and "httponly" in cookie and "samesite=lax" in cookie


@APPS
def test_login_does_not_redirect_to_another_site(monkeypatch, app, page):
    logins(monkeypatch, app)
    data = {"username": "admin", "password": "pw", "next": "//evil.example"}
    assert client(app).post("/login", data=data).headers["location"] in ("/dashboard", "/browse")
    # The page that asks for the login passes on the address that was opened.
    assert "evil.example" not in client(app).get("https://testserver//evil.example/x").headers["location"]


@APPS
def test_password_guessing_is_slowed(monkeypatch, app, page):
    logins(monkeypatch, app)
    c = client(app)
    wrong = {"username": "admin", "password": "wrong"}
    for _ in range(LoginThrottle.FREE_FAILURES):
        assert c.post("/login", data=wrong).status_code == 401
    # Even the right password waits, or the refusal would confirm a guess.
    response = c.post("/login", data={"username": "admin", "password": "pw"})
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) >= 1


def test_failed_logins_are_logged_shortened(monkeypatch, capsys, caplog):
    name = "x\n" * 5000
    for app in (admin, civitai):
        logins(monkeypatch, app)
        with caplog.at_level(logging.WARNING):
            client(app).post("/login", data={"username": name, "password": "wrong"})
    err = capsys.readouterr().err
    assert "[server-admin] Login failed" in err and len(err) < 1000
    message = next(r.getMessage() for r in caplog.records if "Login failed" in r.getMessage())
    assert len(message) < 300 and "\n" not in message


def test_pages_load_no_scripts_from_other_sites(admin_session):
    c = client(admin)
    page = c.get("/environment", headers=admin_session)
    assert page.status_code == 200
    assert "unpkg" not in page.text
    assert '<script src="/static/htmx.min.js"' in page.text
    assert c.get("/static/htmx.min.js").status_code == 200
    assert "data-lucide" not in page.text and page.text.count("<svg") == 5
