"""Protections shared by the pod's web apps (Server Admin, CivitAI Manager and
OneDrive Sync). They all sit behind public RunPod links, so each refuses to work
without a login, ignores requests sent by other sites, and slows down password
guessing. Imports nothing else from server_admin.
"""

import html
import logging
import math
import re
import secrets
import time
import unicodedata
from collections.abc import Callable, Mapping
from urllib.parse import quote, urlsplit

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_LINE_BREAKERS = {"Cc", "Cs", "Zl", "Zp"}  # control characters, stray surrogates, line/paragraph separators
_TOKEN_IN_URL = re.compile(r"((?:access_)?token=)[^&\s'\"<>]+", re.IGNORECASE)


def is_set(value: str | None) -> bool:
    """A blank value counts as unset: RunPod templates can carry empty fields."""
    return bool(value and value.strip())


def is_on(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes"}


def session_secret(env: Mapping[str, str], key: str) -> str:
    """Signs a session cookie. A blank one would let anybody forge a login, so
    it is replaced by a random one, which signs everybody out on restart."""
    value = env.get(key)
    return value if is_set(value) else secrets.token_hex(32)


def cookies_need_https(env: Mapping[str, str]) -> bool:
    """RunPod's links are HTTPS. ALLOW_HTTP_LOGIN=1 is for plain HTTP access."""
    return not is_on(env.get("ALLOW_HTTP_LOGIN"))


def has_line_breaker(text: str) -> bool:
    return any(unicodedata.category(c) in _LINE_BREAKERS for c in text)


def safe_next(url: str, default: str) -> str:
    """`url` if it is a page of this app, else `default`. Browsers read "/\\host"
    and "/<tab>/host" as "//host", which is another site."""
    if not url.startswith("/") or url.startswith("//") or "\\" in url or has_line_breaker(url):
        return default
    return url


class LoginThrottle:
    """Makes repeated wrong passwords wait, for everybody at once: behind RunPod's
    proxy all visitors share an address. The wait is short, so that somebody
    guessing can delay the owner but not lock them out for long."""

    FREE_FAILURES = 5
    MAX_WAIT_S = 10.0
    FORGET_AFTER_S = 900.0

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._failures = 0
        self._last_failure = 0.0

    def wait_seconds(self) -> float:
        if self._failures < self.FREE_FAILURES:
            return 0.0
        wait = min(2.0 ** min(self._failures - self.FREE_FAILURES, 10), self.MAX_WAIT_S)
        return max(0.0, self._last_failure + wait - self._clock())

    def failed(self) -> None:
        now = self._clock()
        if now - self._last_failure >= self.FORGET_AFTER_S:
            self._failures = 0
        self._failures += 1
        self._last_failure = now

    def succeeded(self) -> None:
        self._failures = 0


def wait_message(wait_s: float) -> tuple[str, dict[str, str]]:
    """The error text and headers of a login refused by the throttle."""
    seconds = math.ceil(wait_s)
    return f"Too many failed logins. Try again in {seconds} s.", {"Retry-After": str(seconds)}


class RequireLogin(BaseHTTPMiddleware):
    """Lets only signed-in visitors through. Without a configured login the app
    stays closed: nobody could tell its owner from anybody else."""

    def __init__(self, app, *, config, variables: tuple[str, str]):
        super().__init__(app)
        self._config = config  # read on every request
        self._variables = variables

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path == "/health" or path.startswith("/static/"):
            return await call_next(request)
        if not (is_set(self._config.AUTH_USERNAME) and is_set(self._config.AUTH_PASSWORD)):
            return HTMLResponse(
                "<h1>Login not configured</h1><p>This app stays closed until it has a login. "
                f"Set {html.escape(' and '.join(self._variables))} on the pod, then restart it.</p>",
                status_code=503,
            )
        if path == "/login" or request.session.get("authenticated"):
            return await call_next(request)
        return RedirectResponse(url=f"/login?next={quote(safe_next(path, '/'))}")


class SameOriginOnly:
    """Refuses changes that another site's page asks a signed-in browser to make.

    "same-site" is refused too: every pod's link is under proxy.runpod.net.
    Clients that aren't browsers send neither header and have no cookies to abuse.
    """

    def __init__(self, app):
        self._app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in _SAFE_METHODS and not self._allowed(Request(scope)):
            response = PlainTextResponse("This request came from another site, so it was refused.", status_code=403)
            return await response(scope, receive, send)
        return await self._app(scope, receive, send)

    @staticmethod
    def _allowed(request: Request) -> bool:
        site = request.headers.get("sec-fetch-site")
        if site is not None:
            return site in {"same-origin", "none"}
        # Browsers leave that header out on plain-HTTP addresses.
        origin = request.headers.get("origin")
        return origin is None or urlsplit(origin).netloc == request.headers.get("host")


def _escape(text: str) -> str:
    return "".join(repr(c)[1:-1] if c != "\t" and unicodedata.category(c) in _LINE_BREAKERS else c for c in text)


class SafeFormatter(logging.Formatter):
    """Keeps each record on one line, so logged input can't pose as another
    record, and hides tokens in logged URLs. Tracebacks are indented."""

    def formatMessage(self, record: logging.LogRecord) -> str:
        record.message = _escape(record.message)
        return super().formatMessage(record)

    def formatException(self, exc_info) -> str:
        lines = super().formatException(exc_info).split("\n")
        return "\n".join("  " + _escape(line) for line in lines)

    def format(self, record: logging.LogRecord) -> str:
        # Another handler may have cached an unescaped traceback on the record.
        record.exc_text = None
        try:
            return _TOKEN_IN_URL.sub(r"\1[hidden]", super().format(record))
        finally:
            record.exc_text = None


def configure_logging(level: str) -> None:
    logging.basicConfig(level=level)
    for handler in logging.getLogger().handlers:
        handler.setFormatter(SafeFormatter(LOG_FORMAT))
    # They log whole request URLs, which can carry a token.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
