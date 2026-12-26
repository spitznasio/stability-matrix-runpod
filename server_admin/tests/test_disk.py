import threading
from types import SimpleNamespace

import pytest

from server_admin import main, severity
from server_admin.telemetry import history, system

GB = 1024**3
MFS = SimpleNamespace(mountpoint="/workspace", fstype="fuse", device="mfs#eur-no-1.runpod.net:9421")
LOCAL = SimpleNamespace(mountpoint="/workspace", fstype="xfs", device="/dev/nvme0n1")
ROOT = SimpleNamespace(mountpoint="/", fstype="overlay", device="overlay")


@pytest.fixture
def disk(monkeypatch):
    def use(*mounts):
        monkeypatch.setattr(system, "DISK_PATH", "/workspace")
        monkeypatch.setattr(system, "_folder_size", system.FolderSize("/workspace"))
        monkeypatch.setattr(system.psutil, "disk_partitions", lambda all=False: list(mounts))
        monkeypatch.setattr(
            system.psutil, "disk_usage", lambda path: SimpleNamespace(total=1000 * GB, used=290 * GB, percent=29.0)
        )
    return use


def test_local_disk_reports_its_own_figures(disk):
    disk(ROOT, LOCAL)
    assert system.get_disk_usage() == {"disk_total": 1000 * GB, "disk_used": 290 * GB, "disk_percent": 29.0}


def test_shared_storage_reports_only_what_this_pod_stores(disk, monkeypatch):
    disk(ROOT, MFS)
    release = threading.Event()
    monkeypatch.setattr(system, "_measure", lambda path: release.wait(5) and 7 * GB)
    assert system.get_disk_usage() == {"disk_total": None, "disk_used": None, "disk_percent": None}
    release.set()
    system._folder_size.wait()
    assert system.get_disk_usage() == {"disk_total": None, "disk_used": 7 * GB, "disk_percent": None}


def test_measuring_never_blocks_and_never_overlaps(monkeypatch):
    release, calls = threading.Event(), []
    monkeypatch.setattr(system, "_measure", lambda path: calls.append(path) or release.wait(5) and 5)
    size = system.FolderSize("/workspace")
    assert [size.get(), size.get(), size.get()] == [None, None, None]
    release.set()
    size.wait()
    assert size.get() == 5
    assert len(calls) == 1


def test_a_failed_measurement_keeps_the_last_figure(monkeypatch):
    size = system.FolderSize("/workspace", max_age_s=0)
    monkeypatch.setattr(system, "_measure", lambda path: 5)
    size.get()
    size.wait()
    monkeypatch.setattr(system, "_measure", lambda path: None)
    size.get()
    size.wait()
    assert size.get() == 5


def test_measure_counts_real_files(tmp_path):
    (tmp_path / "model").write_bytes(b"x" * 300_000)
    assert 300_000 <= system._measure(str(tmp_path)) < 600_000
    assert system._measure(str(tmp_path / "missing")) is None


SYSTEM = {"cpu_percent": 1.0, "mem_percent": 1.0, "disk_percent": None, "disk_used": 7 * GB, "disk_total": None}
NO_GPU = {"available": False, "gpus": []}


def test_unknown_disk_percent_is_not_a_health_problem():
    assert severity.compute_health(SYSTEM, NO_GPU) == "ok"


def test_unknown_disk_percent_is_left_out_of_history(monkeypatch):
    monkeypatch.setitem(history._series, "disk_percent", history.TieredSeries())
    history.record(
        SYSTEM, {"send_rate_bps": 0, "recv_rate_bps": 0}, {"read_rate_bps": 0, "write_rate_bps": 0}, NO_GPU
    )
    assert history.get_history("disk_percent") == []


@pytest.mark.parametrize("used, shown", [(7 * GB, "7.0 GB"), (None, "Measuring")])
def test_dashboard_renders_without_a_volume_size(used, shown):
    kpis = main._compute_kpis({**SYSTEM, "disk_used": used}, NO_GPU, {}, {})
    page = main.templates.env.get_template("dashboard.html").render(
        active_nav="dashboard", kpis=kpis, statuses={}, request=None
    )
    assert shown in page
    assert 'id="chart-disk"' not in page


def test_dashboard_keeps_the_percentage_for_a_local_disk():
    local = {**SYSTEM, "disk_percent": 29.0, "disk_used": 290 * GB, "disk_total": 1000 * GB}
    page = main.templates.env.get_template("dashboard.html").render(
        active_nav="dashboard", kpis=main._compute_kpis(local, NO_GPU, {}, {}), statuses={}, request=None
    )
    assert "29%" in page and "of 1000 GB total" in page and 'id="chart-disk"' in page
