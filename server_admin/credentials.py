"""Works out every app's login at boot, so no app starts open.

One username and password (POD_USERNAME / POD_PASSWORD) cover every app, and an
app's own variables override them. With no POD_PASSWORD, one is generated once
and kept on the volume disk. The boot scripts eval this module's stdout: shell `export` lines; anything meant for the pod log goes to stderr and never
includes a password.
"""

import os
import secrets
import shlex
import sys
from collections.abc import Mapping
from pathlib import Path

import bcrypt

DEFAULT_PATH = "/workspace/server-admin/credentials.env"

_USERNAME_KEYS = (
    "INVOKE_ADMIN_USERNAME",
    "CIVITAI_MANAGER_USERNAME",
    "SERVER_ADMIN_USERNAME",
    "ONEDRIVE_MANAGER_USERNAME",
)
_PASSWORD_KEYS = (
    "CODE_SERVER_PASSWORD",
    "INVOKE_ADMIN_PASSWORD",
    "CIVITAI_MANAGER_PASSWORD",
    "SERVER_ADMIN_PASSWORD",
)


def _get(env: Mapping[str, str], key: str) -> str | None:
    """A blank value counts as unset: RunPod templates can carry empty fields."""
    value = env.get(key)
    return value if value and value.strip() else None


def _load_or_generate(path: Path) -> str:
    if path.exists():
        for line in path.read_text().splitlines():
            key, _, raw = line.partition("=")
            if key == "POD_PASSWORD" and (parts := shlex.split(raw)):
                return parts[0]

    password = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.unlink(missing_ok=True)
    # Private from the moment it exists, and renamed into place so an
    # interrupted boot can't leave half a password behind.
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"POD_PASSWORD={shlex.quote(password)}\n")
    tmp_path.replace(path)
    return password


def resolve(env: Mapping[str, str], path: Path) -> dict[str, str]:
    username = _get(env, "POD_USERNAME") or "admin"
    password = _get(env, "POD_PASSWORD") or _load_or_generate(path)
    resolved = {"POD_USERNAME": username, "POD_PASSWORD": password}
    # InvokeAI v6 has no login, and CivitAI Manager signs in if it is given one.
    has_invoke_login = _get(env, "REQUIRE_LOGIN") is not None
    for keys, default in ((_USERNAME_KEYS, username), (_PASSWORD_KEYS, password)):
        for key in keys:
            if has_invoke_login or not key.startswith("INVOKE_"):
                resolved[key] = _get(env, key) or default
    # bcrypt reads at most 72 bytes and rejects anything longer.
    resolved["ONEDRIVE_MANAGER_PASSWORD_HASH"] = (
        _get(env, "ONEDRIVE_MANAGER_PASSWORD_HASH")
        or bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt()).decode()
    )
    return resolved


def main() -> int:
    path = Path(os.environ.get("POD_CREDENTIALS_FILE", DEFAULT_PATH))
    try:
        resolved = resolve(os.environ, path)
    except (OSError, ValueError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else "the file is damaged; delete it to generate a new one"
        print(f"[logins] Cannot use {path}: {reason}. Set POD_PASSWORD, or fix the volume.", file=sys.stderr)
        return 1
    if _get(os.environ, "POD_PASSWORD") is None:
        print(
            f"[logins] POD_PASSWORD is not set. Username: {resolved['POD_USERNAME']}. "
            f"The generated password is in {path}",
            file=sys.stderr,
        )
    for key, value in resolved.items():
        print(f"export {key}={shlex.quote(value)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
