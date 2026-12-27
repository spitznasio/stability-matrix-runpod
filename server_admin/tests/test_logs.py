from types import SimpleNamespace

import pytest

from server_admin import logs


@pytest.fixture
def log(monkeypatch, tmp_path):
    path = tmp_path / "x.log"
    monkeypatch.setattr(logs, "SERVICES", {"x": SimpleNamespace(log_file=path)})
    return path


def test_last_lines(log):
    log.write_text("".join(f"line {i}\n" for i in range(50_000)))
    assert logs.tail_log("x", 3) == ["line 49997", "line 49998", "line 49999"]
    assert len(logs.tail_log("x", 20_000)) == 20_000


@pytest.mark.parametrize("ending", ["", "\n"])
def test_short_file(log, ending):
    log.write_text("a\nb" + ending)
    assert logs.tail_log("x", 200) == ["a", "b"]


def test_empty_file(log):
    log.write_text("")
    assert logs.tail_log("x", 200) == []


@pytest.mark.parametrize("breaker", ["\x85", "\u2028", "\u2029", "\x0b", "\x0c", "\x1c"])
def test_only_a_newline_starts_a_line(log, breaker):
    log.write_text(f"INFO request {breaker}ERROR forged\n")
    assert len(logs.tail_log("x", 10)) == 1


def test_progress_bar_shows_its_latest_state(log):
    log.write_bytes(b"\r 10%\r 50%\r100%\r\nnext\r\n")
    assert logs.tail_log("x", 10) == ["100%", "next"]


def test_long_line_is_shortened(log):
    log.write_text("start " + "x" * 100_000 + "\nend\n")
    first, last = logs.tail_log("x", 10)
    assert first.startswith("start") and len(first) <= logs.MAX_LINE_CHARS + 20
    assert last == "end"


def test_reading_stops_at_the_limit(log, monkeypatch):
    monkeypatch.setattr(logs, "MAX_TAIL_BYTES", 128 * 1024)
    log.write_bytes(b"x" * 5_000_000 + b"\nlast\n")
    read = []
    real_open = open

    def counting_open(*args, **kwargs):
        f = real_open(*args, **kwargs)
        return SimpleNamespace(
            __enter__=None, seek=f.seek, tell=f.tell, close=f.close,
            read=lambda n: (read.append(n), f.read(n))[1],
        )

    from contextlib import closing
    monkeypatch.setattr(logs, "open", lambda *a, **k: closing(counting_open(*a, **k)), raising=False)
    assert logs.tail_log("x", 200)[-1] == "last"
    assert sum(read) <= 128 * 1024


def test_nonsense_line_counts(log):
    log.write_text("a\nb\n")
    assert logs.tail_log("x", 0) == ["b"]
    assert logs.tail_log("x", -5) == ["b"]
