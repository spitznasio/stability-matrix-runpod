"""Adds the pod's CivitAI and HuggingFace tokens to InvokeAI's config.

InvokeAI's own downloader reads tokens only from `remote_api_tokens` in
invokeai.yaml, not from variables like HF_TOKEN. Entries for other sites, and
every other setting, are kept.
"""

import os
import re
from pathlib import Path

import yaml

SCHEMA_VERSION = "4.0.3"  # InvokeAI v7's; start.sh sets CONFIG_SCHEMA_VERSION for v6

# InvokeAI sends a token to every address in which re.search() finds the pattern.
# A bare "civitai.com" would match https://evil.example/civitai.com too.
PATTERNS = {
    host: rf"^https://([a-z0-9-]+\.)*{re.escape(host)}/" for host in ("civitai.com", "civitai.red", "huggingface.co")
}
_HOST_OF = {**{host: host for host in PATTERNS}, **{pattern: host for host, pattern in PATTERNS.items()}}


def merge_tokens(
    path: Path, civitai_token: str | None, hf_token: str | None, schema_version: str = SCHEMA_VERSION
) -> None:
    tokens = {}
    if civitai_token:
        tokens["civitai.com"] = civitai_token
        tokens["civitai.red"] = civitai_token
    if hf_token:
        tokens["huggingface.co"] = hf_token

    config = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
    current = config.get("remote_api_tokens") or []
    entries = []
    for entry in current:
        host = _HOST_OF.get(entry.get("url_regex"))
        if host is None:
            entries.append(entry)
        elif host not in tokens:
            # Earlier versions of these images wrote the bare host.
            entries.append({**entry, "url_regex": PATTERNS[host]})
    entries += [{"url_regex": PATTERNS[host], "token": token} for host, token in tokens.items()]
    if entries == current:
        return

    config = {"schema_version": schema_version, **config, "remote_api_tokens": entries}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(yaml.safe_dump(config, sort_keys=False))
    tmp_path.replace(path)


if __name__ == "__main__":
    merge_tokens(
        Path(os.environ.get("INVOKEAI_ROOT", "/workspace/invokeai7")) / "invokeai.yaml",
        os.environ.get("CIVITAI_API_TOKEN"),
        os.environ.get("HF_TOKEN"),
        os.environ.get("CONFIG_SCHEMA_VERSION", SCHEMA_VERSION),
    )
