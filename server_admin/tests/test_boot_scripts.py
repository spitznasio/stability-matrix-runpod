"""What can be checked of the boot scripts without building an image."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("script", ["start.sh", "start-v7.sh"])
def test_saved_settings_are_loaded_not_executed(script):
    text = (ROOT / script).read_text()
    assert "server_admin.env_vars" in text
    assert "source /workspace" not in text and 'source "$ENV_OVERRIDES_FILE"' not in text


def test_v6_sets_logins_before_starting_anything():
    text = (ROOT / "start.sh").read_text()
    assert text.index("server_admin.env_vars") < text.index("server_admin.credentials") < text.index("supervisor start")


@pytest.mark.parametrize("image", ["Dockerfile", "Dockerfile.4090"])
def test_v6_images_have_what_the_logins_need(image):
    assert "bcrypt" in (ROOT / image).read_text()


@pytest.mark.parametrize("allow, host", [("", "127.0.0.1"), ("1", "0.0.0.0")])
def test_manual_restart_script_keeps_invokeai_private(allow, host):
    head = (ROOT / "restart_invokeai.sh").read_text().split("usage() {")[0]
    result = subprocess.run(
        ["bash", "-c", head + '\necho "$INVOKEAI_HOST"'],
        env={"PATH": os.environ["PATH"], "INVOKEAI_HOST": "0.0.0.0", "ALLOW_OPEN_INVOKEAI": allow},
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == host
