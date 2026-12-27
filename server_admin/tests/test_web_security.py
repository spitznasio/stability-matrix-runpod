import logging

import pytest

from server_admin import web_security as ws


@pytest.mark.parametrize("env", [{}, {"K": ""}, {"K": "   "}])
def test_blank_session_secret_is_replaced_by_a_random_one(env):
    first, second = ws.session_secret(env, "K"), ws.session_secret(env, "K")
    assert len(first) >= 32
    assert first != second


def test_session_secret_is_used_when_set():
    assert ws.session_secret({"K": "mine"}, "K") == "mine"


@pytest.mark.parametrize("url", ["/", "/logs?service=invokeai", "/environment"])
def test_next_page_on_this_site_is_kept(url):
    assert ws.safe_next(url, "/dashboard") == url


@pytest.mark.parametrize(
    "url", ["", "https://evil.example", "//evil.example", "/\\evil.example", "/\t/evil.example", "/\n/evil.example",
            "javascript:alert(1)", "/a\\b"]
)
def test_next_page_elsewhere_is_replaced(url):
    assert ws.safe_next(url, "/dashboard") == "/dashboard"


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_throttle_slows_repeated_failures_and_is_bounded():
    clock = Clock()
    throttle = ws.LoginThrottle(clock=clock)
    for _ in range(ws.LoginThrottle.FREE_FAILURES):
        assert throttle.wait_seconds() == 0
        throttle.failed()
    assert throttle.wait_seconds() > 0
    for _ in range(50):
        clock.now += throttle.wait_seconds()
        assert throttle.wait_seconds() == 0
        throttle.failed()
    assert throttle.wait_seconds() == ws.LoginThrottle.MAX_WAIT_S


def test_throttle_forgets_after_success_or_a_quiet_spell():
    clock = Clock()
    throttle = ws.LoginThrottle(clock=clock)
    for reset in (throttle.succeeded, lambda: setattr(clock, "now", clock.now + ws.LoginThrottle.FORGET_AFTER_S)):
        for _ in range(ws.LoginThrottle.FREE_FAILURES + 3):
            throttle.failed()
        reset()
        throttle.failed()
        assert throttle.wait_seconds() == 0


def _log(message, *args, exc_info=None):
    record = logging.LogRecord("app", logging.INFO, __file__, 1, message, args, exc_info)
    return ws.SafeFormatter(ws.LOG_FORMAT).format(record)


@pytest.mark.parametrize("breaker", ["\n", "\r", "\x85", "\u2028", "\u2029", "\x0b", "\x1b"])
def test_logged_text_cannot_start_a_new_line(breaker):
    line = _log("Install requested: %s", f"x{breaker}2027-01-01 INFO forged")
    assert breaker not in line
    assert "forged" in line


def test_logged_exception_hides_tokens_and_cannot_forge_a_line():
    try:
        raise ValueError("for url 'http://h/install?source=a&access_token=SECRET1&x=1'\n2027-01-01 INFO forged")
    except ValueError as exc:
        text = _log("failed ?token=SECRET2", exc_info=(type(exc), exc, exc.__traceback__))
    assert "SECRET" not in text
    assert "Traceback" in text and "x=1" in text
    assert not any(line.startswith("2027-01-01 INFO forged") for line in text.split("\n"))
