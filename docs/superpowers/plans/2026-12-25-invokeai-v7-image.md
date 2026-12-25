# InvokeAI v7 RunPod Image Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish a fresh-install InvokeAI 7.0.1 image for RunPod Pods on any NVIDIA GPU from Turing onward, with a login on every public port.

**Architecture:** Extend Invoke's official CUDA image. Our apps run from their own virtualenv under the existing supervisor. A new entrypoint resolves credentials, creates the InvokeAI administrator privately, then starts the public services.

**Tech Stack:** Docker, bash, tini, Python 3.12, FastAPI, httpx, pytest, GitHub Actions

**Spec:** `docs/superpowers/specs/2026-12-25-invokeai-v7-image-design.md`

## Global Constraints

- Base: `ghcr.io/invoke-ai/invokeai:v7.0.1-cuda@sha256:ac03022a5e72a8d0d8ac642d3bde7b59dd2829305c29f6fa42456c91e71baef4`
- `Dockerfile`, `Dockerfile.4090`, `start.sh` and `build.yml` do not change. With the new variables unset, shared Python code behaves exactly as on v6.
- `INVOKEAI_ROOT=/workspace/invokeai7`. Nothing reads or writes `/workspace/invokeai`.
- Never pull, build or run InvokeAI on the developer's machine. Image checks run in GitHub Actions; GPU checks run on RunPod.
- Two Python environments, never mixed: `/opt/venv` (Invoke) and `/opt/apps-venv` (ours). No system Python is used, and scripts call interpreters by absolute path.
- Do not set `PYTHONPATH` in the image. `/opt/apps` reaches our apps through a `.pth` file in `/opt/apps-venv`, so Invoke's process never sees it. `PYTHONPATH=/opt` (the v6 setting) could make `/opt/invokeai` shadow the `invokeai` package.
- No GPU model names or VRAM sizes in code: Invoke detects the card and sizes its own caches.
- Never install into or upgrade `/opt/venv`.
- Passwords never appear in logs, image layers or process arguments.
- Tests: `source .venv/bin/activate && python -m pytest -q`

## Review Focus

- A pod restarts with an administrator already present: boot skips setup and keeps the user's changed password. (Task 4)
- The InvokeAI token expires or InvokeAI restarts: the next CivitAI Manager call signs in again and succeeds. (Task 1)
- The InvokeAI password changed in its own UI: CivitAI Manager shows a clear sign-in error and does not loop. (Task 1)
- A password contains quotes, `$` or spaces: it survives being saved and sourced. (Task 3)
- `/workspace` is not writable: boot stops with a clear message, and no service starts open. (Task 3)

---

### Task 1: CivitAI Manager signs in to InvokeAI

**Files:**
- Create: `civitai_manager/invokeai_auth.py`, `civitai_manager/tests/__init__.py`, `civitai_manager/tests/test_invokeai_auth.py`
- Modify: `civitai_manager/config.py`, `civitai_manager/invokeai_client.py:11-13`, `pytest.ini` (`testpaths = server_admin/tests civitai_manager/tests`)

**Interfaces:**
- Produces: `class InvokeAIAuth(httpx.Auth)` with `__init__(self, base_url: str, username: str, password: str)`; `config.INVOKEAI_USERNAME`, `config.INVOKEAI_PASSWORD` read from `INVOKE_ADMIN_USERNAME`, `INVOKE_ADMIN_PASSWORD` (default `None`).
- `InvokeAIClient.__init__` gains `auth: httpx.Auth | None = None` and `transport: httpx.AsyncBaseTransport | None = None`. When `auth` is omitted it builds `InvokeAIAuth` if both config values are set.

- [ ] **Step 1: Write failing tests** with `httpx.MockTransport` standing in for InvokeAI:
  - `test_no_credentials_sends_no_authorization`: no `Authorization` header and no login request.
  - `test_signs_in_once_and_reuses_token`: two `list_models()` calls make one `POST /api/v1/auth/login` with JSON `{"identifier": "admin", "password": "pw", "remember_me": true}`; both carry `Authorization: Bearer t1`.
  - `test_renews_token_after_401`: the server rejects `t1` once; the call succeeds with `t2` after exactly one more login.
  - `test_post_body_survives_renewal`: `install_model(...)` retried after a 401 sends the same query and JSON body.
  - `test_bad_password_raises_without_looping`: login returns 401; `list_models()` raises `httpx.HTTPStatusError` with status 401 after one login attempt.
  - `test_concurrent_calls_share_one_login`: five calls through `asyncio.gather` make one login.
- [ ] **Step 2: Run** `python -m pytest civitai_manager/tests -q`. Expected: import failure.
- [ ] **Step 3: Implement** `async_auth_flow` with `requires_response_body = True`. Guard login with an `asyncio.Lock`; after acquiring it, skip the login if the token has changed since this request was sent. A failed login yields its 401 response as the result.
- [ ] **Step 4: Run** the full suite. Expected: all pass, including the original 26.
- [ ] **Step 5: Commit** `feat: let CivitAI Manager sign in to InvokeAI v7`

### Task 2: Supervisor works in both images

**Files:**
- Modify: `server_admin/supervisor.py`, `server_admin/env_vars.py`, `server_admin/telemetry/health.py`
- Test: `server_admin/tests/test_supervisor_specs.py`

**Interfaces:**
- Produces: `build_services(env: Mapping[str, str]) -> dict[str, ServiceSpec]`; `SERVICES = build_services(os.environ)`.
- Reads `APPS_DIR` (default `/opt`), `UVICORN_EXECUTABLE` (default `uvicorn`; `/opt/apps-venv/bin/uvicorn` on v7), `INVOKEAI_EXECUTABLE` (default `/usr/local/bin/invokeai-web`), `CODE_SERVER_PASSWORD`.

- [ ] **Step 1: Write failing tests**
  - `test_defaults_match_v6`: `build_services({})` gives `invokeai` `["/usr/local/bin/invokeai-web"]`, code-server `--auth none`, `--app-dir /opt`.
  - `test_v7_paths`: overrides reach the `invokeai` command and both uvicorn `--app-dir` values.
  - `test_code_server_password_enables_auth`: `--auth password`, `env_overrides["PASSWORD"] == "pw"`, and `"pw"` is not in `start_cmd`.
  - `test_v7_vars_registered`: `POD_USERNAME`, `POD_PASSWORD`, `CODE_SERVER_PASSWORD`, `INVOKE_ADMIN_USERNAME`, `INVOKE_ADMIN_PASSWORD` are in the registry; the three passwords are `sensitive`; all have `owner_service is None`.
- [ ] **Step 2: Run** the new file. Expected: `build_services` missing.
- [ ] **Step 3: Implement.** Add `onedrive-sync` (`http://127.0.0.1:8002/health`) to the health targets.
- [ ] **Step 4: Run** the full suite. Expected: pass. Update any existing assertion that lists the exact health targets.
- [ ] **Step 5: Commit** `feat: make supervisor paths and code-server login configurable`

### Task 3: Credential resolution

**Files:**
- Create: `server_admin/credentials.py`, `server_admin/tests/test_credentials.py`

**Interfaces:**
- Produces: `resolve(env: Mapping[str, str], path: Path) -> dict[str, str]`, and `python -m server_admin.credentials`, which prints `export KEY=<shlex-quoted>` lines to stdout for `start-v7.sh` to `eval`. Notices go to stderr.
- Resolved keys: `POD_USERNAME`, `POD_PASSWORD`, `CODE_SERVER_PASSWORD`, `INVOKE_ADMIN_USERNAME`, `INVOKE_ADMIN_PASSWORD`, `CIVITAI_MANAGER_USERNAME`, `CIVITAI_MANAGER_PASSWORD`, `SERVER_ADMIN_USERNAME`, `SERVER_ADMIN_PASSWORD`, `ONEDRIVE_MANAGER_USERNAME`, `ONEDRIVE_MANAGER_PASSWORD_HASH` (bcrypt of `POD_PASSWORD`).

- [ ] **Step 1: Write failing tests**
  - `test_generates_once_and_reuses`: two calls return the same password of at least 24 characters; file mode is `0o600`.
  - `test_pod_password_applies_everywhere` and `test_app_specific_value_wins`.
  - `test_empty_value_counts_as_unset`: `POD_PASSWORD=""` generates one.
  - `test_supplied_password_is_not_written_to_disk`.
  - `test_shell_round_trip`: `a'b"c $HOME \x` survives `bash -c 'eval "$(...)"'`.
  - `test_unwritable_path_exits_nonzero`: stderr names the path, stdout is empty.
  - `test_password_never_on_stderr`.
- [ ] **Step 2: Run.** Expected: module missing.
- [ ] **Step 3: Implement** with `secrets.token_urlsafe(24)` and `os.open(..., O_CREAT | O_EXCL, 0o600)`. Import `bcrypt` directly.
- [ ] **Step 4: Run** the full suite. Expected: pass.
- [ ] **Step 5: Commit** `feat: require a login on every app with one pod password`

### Task 3b: GPU telemetry on partitioned cards

RunPod rents RTX PRO 6000 MIG slices. NVML may refuse utilization there, and today that one error hides the whole GPU.

**Files:**
- Modify: `server_admin/telemetry/gpu.py`, `server_admin/telemetry/history.py`, `server_admin/severity.py`, `server_admin/main.py` (`_compute_kpis`), `server_admin/templates/_dashboard_gpu.html`, and any dashboard template or script that formats `utilization_gpu`
- Test: `server_admin/tests/test_gpu.py`

**Interfaces:**
- Changes: `utilization_gpu` and `utilization_mem` become `float | None`; `None` means the driver does not report it.

- [ ] **Step 1: Write failing tests** with `pynvml` functions monkeypatched:
  - `test_unsupported_utilization_keeps_gpu_visible`: `nvmlDeviceGetUtilizationRates` raises `NVMLError_NotSupported`; the result is `available: True`, memory is present and `utilization_gpu is None`.
  - `test_history_skips_missing_utilization`, `test_health_ignores_missing_utilization`.
  - `test_dashboard_renders_without_utilization`: `/dashboard` and `/dashboard/gpu` return 200 and show `N/A`.
  - `test_multiple_gpus_all_reported`: two devices give two entries.
- [ ] **Step 2: Run.** Expected: the first test reports the GPU as unavailable.
- [ ] **Step 3: Implement**, then run the full suite. Expected: pass.
- [ ] **Step 4: Commit** `fix: keep GPU telemetry when utilization is unsupported`

### Task 4: Image and startup

**Files:**
- Create: `Dockerfile.v7`, `start-v7.sh`, `requirements-apps.txt`, `server_admin/invoke_setup.py`, `server_admin/tests/test_invoke_setup.py`, `scripts/smoke-v7.sh`

**Interfaces:**
- Consumes: Task 2 variables, Task 3 command.
- Produces: `ensure_admin(base_url: str, username: str, password: str, timeout_s: float = 300, transport: httpx.BaseTransport | None = None) -> bool`: waits for `GET /api/v1/auth/status`; returns `False` if `setup_required` is false; otherwise posts `{"username", "password"}` to `/api/v1/auth/setup` and returns `True`. Raises on timeout or rejection. CLI: `python -m server_admin.invoke_setup`, exit 0 or 1.

- [ ] **Step 1: Write failing tests** for `ensure_admin`: creates when required; does not post when an administrator exists; retries connection errors; raises `TimeoutError`; a 400 raises without the password in the message.
- [ ] **Step 2: Implement** and run the suite. Expected: pass.
- [ ] **Step 3: Write `Dockerfile.v7`.** Layers, least-changing first: apt (`openssh-server tini aria2 curl unzip`, remove SSH host keys); code-server 4.151.0 `.deb`; AWS CLI v2; `/opt/apps-venv` from `requirements-apps.txt` with exact pins, built with `uv`; the S3 and CivitAI helper scripts in `/opt/apps/tools`; app code in `/opt/apps`; `start-v7.sh`. Also write `/opt/invoke-constraints.txt` from `uv pip freeze --python /opt/venv/bin/python --exclude-editable`, so custom nodes cannot replace Invoke's torch or other pinned packages. Environment: `APPS_DIR=/opt/apps`, `INVOKEAI_EXECUTABLE=/opt/venv/bin/invokeai-web`, `INVOKEAI_ROOT=/workspace/invokeai7`, `INVOKEAI_HTTP_COMPRESSION_LEVEL=1`, `MALLOC_MMAP_THRESHOLD_=1048576`, `HF_HOME=/workspace/.cache/huggingface`, `NVIDIA_DRIVER_CAPABILITIES=all` (as RunPod's own base sets), with `/opt/venv/bin` left first on `PATH` so terminals default to Invoke's environment. `ENTRYPOINT ["/usr/bin/tini", "--", "/start-v7.sh"]`, `CMD []`.
- [ ] **Step 4: Write `start-v7.sh`** in this order:
  1. Source `env-overrides.env`; evaluate the credentials, exiting on failure.
  2. SSH: add missing `$PUBLIC_KEY` lines without duplicates, `ssh-keygen -A`, start sshd.
  3. Write the environment that login shells need to `/etc/rp_environment`, mode 0600, shell-quoted, excluding `PUBLIC_KEY`, passwords, tokens and secrets; source it once from `~/.bashrc` and `/etc/profile.d`. SSH sessions do not inherit Docker `ENV`.
  4. If `/workspace/invokeai7/custom-node-requirements.txt` exists, run `uv pip install --python /opt/venv/bin/python --constraint /opt/invoke-constraints.txt -r` on it. A failure is logged and boot continues.
  5. Export `ARIA2_RPC_SECRET`; merge the CivitAI and Hugging Face tokens into `$INVOKEAI_ROOT/invokeai.yaml`, preserving other settings (including user-added token entries) and using schema `4.0.3` for a new file.
  6. Start Server Admin, code-server and aria2.
  7. If no `$INVOKEAI_ROOT/.admin-ready`: start InvokeAI with `INVOKEAI_HOST=127.0.0.1`, run `invoke_setup`, stop it, create the marker. On failure, leave it stopped and log why.
  8. Start InvokeAI on `0.0.0.0`, then CivitAI Manager, then OneDrive if `ONEDRIVE_CLIENT_ID` is set.
  9. `trap` TERM and INT to stop all services in parallel through the supervisor, InvokeAI with SIGINT, then exit. Wait in the foreground.
- [ ] **Step 5: Write `scripts/smoke-v7.sh <image>`**, CPU only. It asserts:
  - `/opt/venv/bin/python -c "import invokeai, torch; print(torch.__version__)"` prints `2.13.0+cu130`.
  - InvokeAI: `/api/v1/auth/status` reports `setup_required: false`; `/api/v2/models/` is 401 without a token.
  - code-server, Server Admin and CivitAI Manager redirect to login; a CivitAI Manager login then loads `/installed` with no upstream error.
  - `import invokeai` resolves to `/opt/invokeai/invokeai/`, and `server_admin` is not importable from `/opt/venv`.
  - `uv pip freeze` of `/opt/venv` is identical to the base image's.
  - A clean SSH login finds `/opt/venv/bin/python` and `invokeai-web`, and its environment contains no password.
  - A custom-node requirement installs into `/opt/venv` and is present after the container is recreated; one asking for a different torch is refused and InvokeAI still starts.
  - `torch._C._cuda_getArchFlags()` includes `sm_80`, `sm_86` (also used by RTX 40-series), `sm_90`, `sm_100` and `sm_120`.
  - `docker logs` does not contain the password.
  - `docker stop -t 90` exits cleanly; a restart on the same volume skips setup and the login still works.
- [ ] **Step 6: Run** `bash -n start-v7.sh scripts/smoke-v7.sh` locally. Expected: no errors. The full build and smoke test run in Task 5.
- [ ] **Step 7: Commit** `feat: add InvokeAI v7 RunPod image`

### Task 5: Build, test and publish

**Files:**
- Create: `.github/workflows/build-v7.yml`

- [ ] **Step 1: Write the workflow.** Triggers: `workflow_dispatch`, and pushes to `invokeai-v7` touching the v7 image's inputs. Steps: free disk, pytest, build with `load: true`, smoke test, then push `:v7` and `:v7-<short sha>`. Nothing is pushed if the smoke test fails. Registry cache tag `buildcache-v7`.
- [ ] **Step 2: Commit and push the branch** once the user agrees to the push.
- [ ] **Step 3: Verify** the run passes and record the compressed size. Expected: under 5.5 GB.

### Task 6: Documentation

**Files:**
- Modify: `README.md`, `README-RUNPOD.md`, `CLAUDE.md`, `AGENTS.md`

- [ ] **Step 1: Document** the `:v7` tag, the login variables, where a generated password is stored, `/workspace/invokeai7`, how to add custom-node packages, the CUDA 13.0 floor, the supported and unsupported GPUs, the network-volume caveat for SQLite, and the `/opt/apps` rule.
- [ ] **Step 2: Commit** `docs: document the InvokeAI v7 image`

### Task 7: RunPod acceptance

- [ ] **Step 1:** Quote the live GPU and storage price. Get the user's go for the template and pod.
- [ ] **Step 2:** Create the template: exact `:v7-<sha>` tag, HTTP ports 8000, 8001, 8002, 8080, 9090, TCP 22, volume at `/workspace`, CUDA 13.0 or later, secrets for passwords and tokens.
- [ ] **Step 3:** Record the time from create to InvokeAI answering. Check sign-in on each port, one CivitAI install including trigger words, one generated image, and stop/start with data intact.
- [ ] **Step 4:** Repeat the generation check on an RTX PRO 6000 (separate price and go). Report untested GPU families as untested.
- [ ] **Step 5:** Report results, then stop or delete the pod as the user prefers.
