import asyncio
import json

import httpx
import pytest

from civitai_manager.invokeai_auth import InvokeAIAuth
from civitai_manager.invokeai_client import InvokeAIClient

BASE = "http://invoke.test"


class FakeInvoke:
    """Stands in for InvokeAI v7: hands out t1, t2, ... and accepts only `valid`."""

    def __init__(self, password="pw"):
        self.password = password
        self.valid = None
        self.issued = 0
        self.logins = []
        self.calls = []

    def expire(self):
        self.valid = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)
        if request.url.path == "/api/v1/auth/login":
            body = json.loads(request.content)
            self.logins.append(body)
            if body["password"] != self.password:
                return httpx.Response(401, json={"detail": "Incorrect username, email or password"})
            self.issued += 1
            self.valid = f"t{self.issued}"
            return httpx.Response(200, json={"token": self.valid, "expires_in": 604800, "user": {}})
        self.calls.append(request)
        if self.valid is None or request.headers.get("Authorization") != f"Bearer {self.valid}":
            return httpx.Response(401, json={"detail": "Authentication required"})
        return httpx.Response(200, json={"models": [], "id": 1})


def make_client(server, password="pw"):
    return InvokeAIClient(
        BASE, auth=InvokeAIAuth(BASE, "admin", password), transport=httpx.MockTransport(server)
    )


async def test_no_credentials_sends_no_authorization(monkeypatch):
    monkeypatch.setattr("civitai_manager.config.INVOKEAI_USERNAME", None)
    monkeypatch.setattr("civitai_manager.config.INVOKEAI_PASSWORD", None)
    seen = []

    def server(request):
        seen.append(request)
        return httpx.Response(200, json={"models": []})

    client = InvokeAIClient(BASE, transport=httpx.MockTransport(server))
    assert await client.list_models() == []
    assert [r.url.path for r in seen] == ["/api/v2/models/"]
    assert "Authorization" not in seen[0].headers


async def test_configured_credentials_are_used_by_default(monkeypatch):
    monkeypatch.setattr("civitai_manager.config.INVOKEAI_USERNAME", "admin")
    monkeypatch.setattr("civitai_manager.config.INVOKEAI_PASSWORD", "pw")
    server = FakeInvoke()
    client = InvokeAIClient(BASE, transport=httpx.MockTransport(server))
    assert await client.list_models() == []
    assert len(server.logins) == 1


async def test_signs_in_once_and_reuses_token():
    server = FakeInvoke()
    client = make_client(server)
    await client.list_models()
    await client.list_models()
    assert server.logins == [{"identifier": "admin", "password": "pw", "remember_me": True}]
    assert [c.headers["Authorization"] for c in server.calls] == ["Bearer t1", "Bearer t1"]


async def test_renews_token_after_401():
    server = FakeInvoke()
    client = make_client(server)
    await client.list_models()
    server.expire()
    assert await client.list_models() == []
    assert len(server.logins) == 2
    assert server.calls[-1].headers["Authorization"] == "Bearer t2"


async def test_post_body_survives_renewal():
    server = FakeInvoke()
    client = make_client(server)
    await client.list_models()
    server.expire()
    await client.install_model("/models/a b.safetensors", inplace=True, config={"name": "x"})
    first, second = server.calls[-2:]
    assert first.url == second.url
    assert json.loads(first.content) == json.loads(second.content) == {"name": "x"}


async def test_bad_password_raises_without_looping():
    server = FakeInvoke()
    client = make_client(server, password="wrong")
    with pytest.raises(httpx.HTTPStatusError) as exc:
        await client.list_models()
    assert exc.value.response.status_code == 401
    assert len(server.logins) == 1


async def test_password_changed_later_fails_without_looping():
    server = FakeInvoke()
    client = make_client(server)
    await client.list_models()
    server.expire()
    server.password = "changed"
    with pytest.raises(httpx.HTTPStatusError) as exc:
        await client.list_models()
    assert exc.value.response.status_code == 401
    assert len(server.logins) == 2


async def test_concurrent_calls_share_one_login():
    server = FakeInvoke()
    client = make_client(server)
    await asyncio.gather(*(client.list_models() for _ in range(5)))
    assert len(server.logins) == 1


async def test_concurrent_renewals_share_one_login():
    server = FakeInvoke()
    client = make_client(server)
    await client.list_models()
    server.expire()
    await asyncio.gather(*(client.list_models() for _ in range(5)))
    assert len(server.logins) == 2
