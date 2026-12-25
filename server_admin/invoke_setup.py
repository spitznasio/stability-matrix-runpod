"""Makes sure InvokeAI v7 has an administrator before its port is public.

On a new v7 install, whoever opens the page first becomes administrator, and
RunPod's proxy URLs are public. start-v7.sh therefore runs InvokeAI on
127.0.0.1 until this module has created the account.

    python -m server_admin.invoke_setup --check   exit 0 if an administrator exists
    python -m server_admin.invoke_setup           create one through the running server
"""

import os
import sqlite3
import sys
import time
from pathlib import Path

import httpx

POLL_INTERVAL_S = 2


def has_admin(db_path: Path) -> bool:
    """Reads the database directly, so it works while InvokeAI is stopped.
    Any doubt counts as no, which only costs a private start."""
    if not db_path.is_file():
        return False
    try:
        db = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            row = db.execute(
                "SELECT 1 FROM users WHERE is_admin AND is_active AND user_id <> 'system' LIMIT 1"
            ).fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return False
    return row is not None


def ensure_admin(
    base_url: str,
    username: str,
    password: str,
    timeout_s: float = 300,
    transport: httpx.BaseTransport | None = None,
) -> bool:
    """Returns True if it created the administrator, False if none was needed."""
    deadline = time.monotonic() + timeout_s
    with httpx.Client(base_url=base_url, timeout=10, transport=transport) as client:
        while True:
            try:
                response = client.get("/api/v1/auth/status")
                if response.status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"InvokeAI did not answer within {timeout_s:g} seconds")
            time.sleep(POLL_INTERVAL_S)

        status = response.json()
        if not status["multiuser_enabled"]:
            raise RuntimeError("sign-in is turned off (multiuser: false in invokeai.yaml), which this image doesn't allow")
        if not status["setup_required"]:
            return False

        name_field = "email" if "@" in username else "username"
        response = client.post("/api/v1/auth/setup", json={name_field: username, "password": password})
        if response.status_code != 200:
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = None
            # A validation error's detail echoes the submitted values.
            reason = detail if isinstance(detail, str) else "invalid username or password format"
            raise RuntimeError(f"InvokeAI refused the administrator account (HTTP {response.status_code}): {reason}")
    return True


def main() -> int:
    if sys.argv[1:] == ["--check"]:
        root = Path(os.environ.get("INVOKEAI_ROOT", "/workspace/invokeai7"))
        return 0 if has_admin(root / "databases" / "invokeai.db") else 1

    port = os.environ.get("INVOKEAI_PORT", "9090")
    try:
        created = ensure_admin(
            f"http://127.0.0.1:{port}", os.environ["INVOKE_ADMIN_USERNAME"], os.environ["INVOKE_ADMIN_PASSWORD"]
        )
    except (httpx.HTTPError, RuntimeError, TimeoutError) as exc:
        print(f"[invokeai] Administrator setup failed: {exc}", file=sys.stderr)
        return 1
    print("[invokeai] Administrator created" if created else "[invokeai] Administrator already exists")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
