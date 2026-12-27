"""OneDrive Sync must never upload the pod's passwords, tokens or accounts."""

import httpx
import pytest

from onedrive_sync_manager import sync_engine

SECRET_FILES = [
    "server-admin/credentials.env",
    "server-admin/env-overrides.env",
    "onedrive_sync_manager/token_cache.json",
    "invokeai/invokeai.yaml",
    "invokeai/invokeai.yaml.bak",
    "invokeai/databases/invokeai.db",
    "invokeai7/invokeai.yaml",
    "invokeai7/databases/invokeai.db",
    "invokeai/api_keys.yaml",
    "invokeai7/api_keys.yaml",
    "invokeai7/models/tmpinstall_ab/.invokeai_install.json",
    "invokeai7/models/tmpinstall_ab/.invokeai_install.json.x1.tmp",
    "custom-root/invokeai.yaml",
    ".cache/huggingface/token",
]


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    root = tmp_path / "workspace"
    for name in [*SECRET_FILES, "invokeai7/outputs/images/a.png", "notes/invokeai.yaml.txt"]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    monkeypatch.setattr(sync_engine, "WORKSPACE", root)
    monkeypatch.setenv("INVOKEAI_ROOT", str(root / "custom-root"))
    monkeypatch.setattr(sync_engine, "load_manifest", dict)
    monkeypatch.setattr(sync_engine, "save_manifest", lambda manifest: None)

    async def new_file(*args):
        return None

    monkeypatch.setattr(sync_engine, "_get_remote_file_metadata", new_file)
    return root


async def planned(root, subpath="", include="*"):
    plan = await sync_engine.build_sync_plan("t", str(root), subpath, "", include, "", "replace")
    return {item["relative_path"] for item in plan["items"]}, plan


async def test_secrets_are_left_out_of_a_full_sync(workspace):
    assert (await planned(workspace))[0] == {"invokeai7/outputs/images/a.png", "notes/invokeai.yaml.txt"}


async def test_secrets_are_left_out_when_asked_for_by_name(workspace):
    assert (await planned(workspace, "invokeai7", "invokeai.yaml,databases/*"))[0] == set()


@pytest.mark.parametrize("folder", ["server-admin", "onedrive_sync_manager", "invokeai7/databases", "notes/../server-admin"])
async def test_secret_folders_cannot_be_chosen(workspace, folder):
    with pytest.raises(ValueError, match="passwords"):
        await planned(workspace, folder)


async def test_links_to_secrets_are_left_out(workspace):
    (workspace / "notes" / "link.txt").symlink_to(workspace / "server-admin" / "credentials.env")
    (workspace / "linked").symlink_to(workspace / "server-admin")
    names, _ = await planned(workspace)
    assert not any("link" in name for name in names)
    with pytest.raises(ValueError):
        await planned(workspace, "linked")


async def test_links_out_of_the_sync_folder_are_left_out(workspace, tmp_path):
    (tmp_path / "outside.txt").write_text("x")
    (workspace / "notes" / "out.txt").symlink_to(tmp_path / "outside.txt")
    assert "notes/out.txt" not in (await planned(workspace))[0]


@pytest.mark.parametrize("folder", ["/etc", "/root", "/proc", "/run"])
def test_system_folders_are_protected(folder):
    assert sync_engine._is_protected(sync_engine.Path(folder) / "x")


async def test_file_swapped_after_planning_is_not_uploaded(workspace, monkeypatch):
    _, plan = await planned(workspace, "notes")
    target = workspace / "notes" / "invokeai.yaml.txt"
    target.unlink()
    target.symlink_to(workspace / "server-admin" / "credentials.env")
    sent = []
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200, json={}))
    monkeypatch.setattr(sync_engine.httpx, "AsyncClient", lambda **kwargs: client(transport=transport))

    async def ignore(*args, **kwargs):
        pass

    with pytest.raises(ValueError):
        await sync_engine.execute_sync_plan("t", plan, ignore, ignore, max_retries=0)
    assert not any(request.method == "PUT" for request in sent)
