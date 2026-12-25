import asyncio
import json
from collections.abc import AsyncGenerator

import httpx


class InvokeAIAuth(httpx.Auth):
    """Signs in to InvokeAI v7, whose API needs a bearer token by default.

    The token is fetched on first use, kept in memory only, and renewed once
    when InvokeAI answers 401 (it expired, or the account changed). A refused
    login is returned as the call's own response, so callers see InvokeAI's
    explanation as an ordinary HTTPStatusError and nothing retries in a loop.
    """

    def __init__(self, base_url: str, username: str, password: str):
        self._login_url = httpx.URL(base_url).join("/api/v1/auth/login")
        self._username = username
        self._password = password
        self._token: str | None = None
        self._lock = asyncio.Lock()

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        # Buffered so the same body can be sent again after a renewal.
        await request.aread()
        used = self._token
        if used is not None:
            request.headers["Authorization"] = f"Bearer {used}"
            response = yield request
            if response.status_code != 401:
                return

        async with self._lock:
            # Another call may have signed in while this one waited.
            if self._token is None or self._token == used:
                response = yield self._login_request()
                if response.status_code != 200:
                    self._token = None
                    return
                await response.aread()
                self._token = response.json()["token"]
            token = self._token

        request.headers["Authorization"] = f"Bearer {token}"
        yield request

    def _login_request(self) -> httpx.Request:
        return httpx.Request(
            "POST",
            self._login_url,
            headers={"Content-Type": "application/json"},
            content=json.dumps(
                {"identifier": self._username, "password": self._password, "remember_me": True}
            ),
        )
