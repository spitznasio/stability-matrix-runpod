import asyncio

import httpx
import pytest

from civitai_manager import main

MODEL = {
    "id": 127139,
    "name": "ClassipeintXL",
    "modelVersions": [
        {"id": 1, "trainedWords": ["old words"]},
        {"id": 356771, "trainedWords": ["oil painting"]},
    ],
}


class FakeInvoke:
    def __init__(self, job_id=0, refuse_update=False):
        self.job_id = job_id
        self.refuse_update = refuse_update
        self.updates = []
        self.tokens = []

    async def install_model(self, source, access_token=None, *, inplace=False, config=None):
        self.tokens.append(access_token)
        return {"id": self.job_id, "status": "waiting"}

    async def get_install_job(self, job_id):
        assert job_id == self.job_id
        return {"id": job_id, "status": "completed", "config_out": {"key": "k1", "path": "a/lora.safetensors"}}

    async def update_model_config(self, key, changes):
        if self.refuse_update:
            raise httpx.ConnectError("down")
        self.updates.append((key, changes))
        return {}


class FakeCivitAI:
    def __init__(self, model=MODEL):
        self.model = model

    async def get_model(self, model_id):
        return self.model


@pytest.fixture
def saved(monkeypatch, civitai_session):
    saved = {"sidecars": [], "errors": [], "session": civitai_session}
    monkeypatch.setattr(main.config, "CIVITAI_API_TOKEN", "token")
    monkeypatch.setattr(main, "INSTALL_METADATA_POLL_SECONDS", 0.001)
    monkeypatch.setattr(main.metadata_store, "write_sidecar", lambda p, m: saved["sidecars"].append((p, m)))
    monkeypatch.setattr(main.metadata_store, "write_background_error", lambda p, m: saved["errors"].append((p, m)))
    return saved


async def post(saved, path, invoke, civitai=None, data=None):
    main.app.state.invokeai = invoke
    main.app.state.civitai = civitai or FakeCivitAI()
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(path, data=data, headers=saved["session"])
    await asyncio.gather(*list(main._background_install_tasks))
    return response


DIRECT = {"download_url": "https://civitai.com/api/download/models/356771", "model_id": "127139", "version_id": "356771"}
APPLIED = ("k1", {"trigger_phrases": ["oil painting"], "source_url": "https://civitai.com/models/127139"})


# InvokeAI numbers its jobs from 0 after every start.
@pytest.mark.parametrize("job_id", [0, 5])
async def test_install_button_saves_details_and_trigger_words(saved, job_id):
    invoke = FakeInvoke(job_id)
    assert (await post(saved, "/install", invoke, data=DIRECT)).status_code == 200
    assert [path for path, _ in saved["sidecars"]] == ["a/lora.safetensors"]
    assert invoke.updates == [APPLIED]
    assert invoke.tokens == ["token"]
    assert saved["errors"] == []


async def test_install_button_leaves_trigger_words_alone_when_there_are_none(saved):
    invoke = FakeInvoke()
    civitai = FakeCivitAI({"id": 127139, "modelVersions": [{"id": 356771, "trainedWords": []}]})
    await post(saved, "/install", invoke, civitai, DIRECT)
    assert invoke.updates == [("k1", {"source_url": "https://civitai.com/models/127139"})]


async def test_install_button_reports_unsaved_trigger_words_and_keeps_details(saved):
    await post(saved, "/install", FakeInvoke(refuse_update=True), data=DIRECT)
    assert len(saved["sidecars"]) == 1
    assert [path for path, _ in saved["errors"]] == ["a/lora.safetensors"]


@pytest.mark.parametrize("job_id", [0, 5])
async def test_downloads_install_saves_details_and_trigger_words(saved, monkeypatch, tmp_path, job_id):
    (tmp_path / "lora.safetensors").write_bytes(b"x")
    monkeypatch.setattr(main.config, "CIVITAI_DOWNLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(main.downloads, "read_sidecar", lambda target: {
        "model_id": "127139", "version_id": "356771",
        "trigger_words": ["oil painting"], "civitai_url": "https://civitai.com/models/127139",
    })
    invoke = FakeInvoke(job_id)
    assert (await post(saved, "/downloads/lora.safetensors/install", invoke)).status_code == 200
    assert invoke.updates == [APPLIED]
    assert invoke.tokens == [None]  # a file on this pod needs no token
    assert len(saved["sidecars"]) == 1
