"""One password now covers every app, so each must accept any reasonable one."""

import bcrypt
import pytest
from fastapi.testclient import TestClient

import civitai_manager.main as civitai
import server_admin.main as admin
from onedrive_sync_manager import config as onedrive


@pytest.mark.parametrize("app", [admin, civitai])
def test_non_ascii_login(monkeypatch, app):
    monkeypatch.setattr(app.config, "AUTH_USERNAME", "zoé")
    monkeypatch.setattr(app.config, "AUTH_PASSWORD", "pässwörd")
    client = TestClient(app.app, follow_redirects=False)
    assert client.post("/login", data={"username": "zoé", "password": "pässwörd"}).status_code == 303
    assert client.post("/login", data={"username": "zoé", "password": "nö"}).status_code == 401


def test_onedrive_accepts_passwords_longer_than_bcrypt_reads(monkeypatch):
    password = "é" * 60
    hashed = bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt(4)).decode()
    monkeypatch.setattr(onedrive, "AUTH_PASSWORD_HASH", hashed)
    assert onedrive.verify_password(password) is True
    assert onedrive.verify_password("wrong") is False
