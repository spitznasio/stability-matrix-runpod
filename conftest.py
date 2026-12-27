"""Shared test helpers: every app now refuses requests without a login."""

import base64
import json
import sys
import types

import pytest
from itsdangerous import TimestampSigner


def _session_header(config, cookie: str) -> dict[str, str]:
    data = base64.b64encode(json.dumps({"authenticated": True}).encode())
    return {"Cookie": f"{cookie}={TimestampSigner(config.SESSION_SECRET).sign(data).decode()}"}


def _signed_in(monkeypatch, config, cookie):
    monkeypatch.setattr(config, "AUTH_USERNAME", "admin")
    monkeypatch.setattr(config, "AUTH_PASSWORD", "pw")
    return _session_header(config, cookie)


@pytest.fixture
def admin_session(monkeypatch):
    """Headers of a browser that is signed in to Server Admin."""
    from server_admin import config

    return _signed_in(monkeypatch, config, "server_admin_session")


@pytest.fixture
def civitai_session(monkeypatch):
    """Headers of a browser that is signed in to CivitAI Manager."""
    from civitai_manager import config

    return _signed_in(monkeypatch, config, "civitai_manager_session")


@pytest.fixture
def onedrive_main(monkeypatch):
    """OneDrive Sync's app. Microsoft's sign-in library isn't needed to test it."""
    if "msal" not in sys.modules:
        monkeypatch.setitem(sys.modules, "msal", types.SimpleNamespace(
            PublicClientApplication=object, SerializableTokenCache=object))
    from onedrive_sync_manager import main

    return main
