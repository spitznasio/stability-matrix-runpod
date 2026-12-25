from types import SimpleNamespace

import pynvml
import pytest
from fastapi.testclient import TestClient

from server_admin import main, severity
from server_admin.telemetry import gpu, history

MB = 1024 * 1024


def _unsupported(*_args):
    raise pynvml.NVMLError(pynvml.NVML_ERROR_NOT_SUPPORTED)


@pytest.fixture
def nvml(monkeypatch):
    """Two GPUs. The first is a MIG slice: only its name and memory are readable."""

    def utilization(index):
        if index == 0:
            _unsupported()
        return SimpleNamespace(gpu=40, memory=20)

    fakes = {
        "nvmlDeviceGetCount": lambda: 2,
        "nvmlDeviceGetHandleByIndex": lambda index: index,
        "nvmlDeviceGetName": lambda index: f"PRO 6000 #{index}",
        "nvmlDeviceGetUtilizationRates": utilization,
        "nvmlDeviceGetMemoryInfo": lambda index: SimpleNamespace(used=1000 * MB, total=24000 * MB),
        "nvmlDeviceGetTemperature": _unsupported,
        "nvmlDeviceGetPowerUsage": _unsupported,
        "nvmlDeviceGetClockInfo": _unsupported,
        "nvmlDeviceGetTotalEccErrors": _unsupported,
        "nvmlDeviceGetComputeRunningProcesses": lambda index: [],
        "nvmlDeviceGetGraphicsRunningProcesses": lambda index: [],
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(pynvml, name, fake)
    monkeypatch.setattr(gpu, "_available", True)
    monkeypatch.setattr(gpu, "init_nvml", lambda: None)
    monkeypatch.setattr(history, "_gpu_series", {})


def test_unsupported_utilization_keeps_gpu_visible(nvml):
    result = gpu.get_gpu_telemetry()
    assert result["available"] is True
    assert result["gpus"][0]["utilization_gpu"] is None
    assert result["gpus"][0]["utilization_mem"] is None
    assert result["gpus"][0]["memory_total_mb"] == 24000


def test_multiple_gpus_all_reported(nvml):
    gpus = gpu.get_gpu_telemetry()["gpus"]
    assert [g["index"] for g in gpus] == [0, 1]
    assert gpus[1]["utilization_gpu"] == 40.0


def test_history_skips_missing_utilization(nvml):
    system = {"cpu_percent": 1.0, "mem_percent": 1.0, "disk_percent": 1.0}
    network = {"send_rate_bps": 0.0, "recv_rate_bps": 0.0}
    diskio = {"read_rate_bps": 0.0, "write_rate_bps": 0.0}
    history.record(system, network, diskio, gpu.get_gpu_telemetry())
    assert history.get_gpu_history(0) == []
    assert [value for _, value in history.get_gpu_history(1)] == [40.0]


def test_health_ignores_missing_utilization(nvml):
    system = {"cpu_percent": 1.0, "mem_percent": 1.0, "disk_percent": 1.0}
    assert severity.compute_health(system, gpu.get_gpu_telemetry()) == "ok"


def test_dashboard_renders_without_utilization(nvml, monkeypatch):
    monkeypatch.setattr(main.config, "AUTH_USERNAME", None)
    # No context manager: the background telemetry loops aren't needed here.
    client = TestClient(main.app)
    for path in ("/dashboard", "/dashboard/gpu"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "N/A" in response.text, path
