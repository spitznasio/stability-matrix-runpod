"""Adds the pod's CivitAI and HuggingFace tokens to InvokeAI v7's config.

InvokeAI's own downloader reads tokens only from `remote_api_tokens` in
invokeai.yaml. Entries for other sites, and every other setting, are kept.
"""

import os
from pathlib import Path

import yaml

SCHEMA_VERSION = "4.0.3"


def merge_tokens(path: Path, civitai_token: str | None, hf_token: str | None) -> None:
    tokens = {}
    if civitai_token:
        tokens["civitai.com"] = civitai_token
        tokens["civitai.red"] = civitai_token
    if hf_token:
        tokens["huggingface.co"] = hf_token
    if not tokens:
        return

    config = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
    config.setdefault("schema_version", SCHEMA_VERSION)
    kept = [t for t in config.get("remote_api_tokens") or [] if t.get("url_regex") not in tokens]
    config["remote_api_tokens"] = kept + [{"url_regex": k, "token": v} for k, v in tokens.items()]

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(yaml.safe_dump(config, sort_keys=False))
    tmp_path.replace(path)


if __name__ == "__main__":
    merge_tokens(
        Path(os.environ.get("INVOKEAI_ROOT", "/workspace/invokeai7")) / "invokeai.yaml",
        os.environ.get("CIVITAI_API_TOKEN"),
        os.environ.get("HF_TOKEN"),
    )
