"""The CivitAI token may only ever be sent to CivitAI."""

import httpx
import pytest
from fastapi.testclient import TestClient

from civitai_manager import aria2_client, main
from civitai_manager.urls import is_civitai_url

GOOD = [
    "https://civitai.com/api/download/models/1",
    "https://civitai.red/api/download/models/1?type=Model&format=SafeTensor",
    "https://www.civitai.com/api/download/models/1",
    "https://CIVITAI.com:443/api/download/models/1",
]
BAD = [
    "",
    "civitai.com/x",
    "http://civitai.com/x",
    "ftp://civitai.com/x",
    "https://evil.example/civitai.com/",
    "https://evil.example/?u=https://civitai.com/",
    "https://civitai.com.evil.example/",
    "https://notcivitai.com/",
    "https://civitai.com@evil.example/",
    "https://user:pw@civitai.com/",
    "https://evil.example\\@civitai.com/",
    "https://evil.example#@civitai.com/",
    "https://civitai.com:8443/",
    "https://civitai.com:bad/",
    "https://civi\ttai.com/",
    " https://civitai.com/",
    "https://civitai.com/\nx",
    "/workspace/invokeai/databases/invokeai.db",
    "https://[::1/",
]


@pytest.mark.parametrize("url", GOOD)
def test_civitai_addresses(url):
    assert is_civitai_url(url)


@pytest.mark.parametrize("url", BAD)
def test_other_addresses(url):
    assert not is_civitai_url(url)


class Unused:
    def __getattr__(self, name):
        pytest.fail(f"{name} must not be called")


@pytest.mark.parametrize("path", ["/install", "/download"])
@pytest.mark.parametrize("url", ["https://evil.example/x", "http://127.0.0.1:9090/", "/etc/passwd"])
def test_routes_refuse_other_addresses(civitai_session, path, url):
    main.app.state.invokeai = main.app.state.aria2 = Unused()
    response = TestClient(main.app).post(
        path, data={"download_url": url, "filename": "a"}, headers=civitai_session
    )
    assert "CivitAI" in response.text and "address" in response.text


async def test_token_is_not_sent_elsewhere(monkeypatch):
    monkeypatch.setattr(aria2_client.config, "CIVITAI_API_TOKEN", "secret")
    client = aria2_client.Aria2Client()
    monkeypatch.setattr(client, "_client", Unused())
    with pytest.raises(ValueError):
        await client.add_download("https://evil.example/x", "a")


@pytest.mark.parametrize("path", ["/install/1%0AINFO/status", "/download/zz%0AINFO/status", "/download/12345678901234567/status"])
def test_malformed_job_ids_are_refused(civitai_session, path):
    main.app.state.invokeai = main.app.state.aria2 = Unused()
    assert TestClient(main.app).get(path, headers=civitai_session).status_code == 422


def test_http_libraries_do_not_log_urls():
    import logging

    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


def test_refused_install_is_logged_without_the_token(civitai_session, monkeypatch):
    import io
    import logging

    from civitai_manager.invokeai_client import InvokeAIClient

    monkeypatch.setattr(main.config, "CIVITAI_API_TOKEN", "SECRET")
    main.app.state.invokeai = InvokeAIClient(
        "http://invoke", transport=httpx.MockTransport(lambda request: httpx.Response(415, request=request))
    )
    from server_admin.web_security import LOG_FORMAT, SafeFormatter

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SafeFormatter(LOG_FORMAT))
    main.logger.addHandler(handler)
    try:
        TestClient(main.app).post("/install", data={"download_url": GOOD[0]}, headers=civitai_session)
    finally:
        main.logger.removeHandler(handler)
    assert "access_token=[hidden]" in stream.getvalue()
    assert "SECRET" not in stream.getvalue()
