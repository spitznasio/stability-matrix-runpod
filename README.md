# InvokeAI on RunPod (5090 & 4090)

> **Deprecated:** this page covers the InvokeAI v6 images (`:main`, `:main-4090`), which are no longer updated. The published v6 images have known security problems, including pages that need no login. Use the v7 image instead; one image covers nearly every NVIDIA GPU: see [README-V7.md](README-V7.md).

Run **InvokeAI** (Stable Diffusion), **code-server** (VS Code), and a **CivitAI Model Manager** together on RunPod's RTX 5090 or 4090 GPUs. The Docker image is built and deployed automatically — just point a RunPod template at it and start a pod.

**Features:**

- 🎨 Full InvokeAI web UI for text-to-image, image editing, and more
- 🤖 CivitAI Manager — browse and install models directly into InvokeAI, or download to folder with one-click install from a dedicated Downloads page
- ☁️ OneDrive Sync Manager — manual one-way sync from pod-local folders to OneDrive
- 💻 code-server — VS Code in your browser for terminal access and scripting
- 📦 Pre-installed tools: AWS CLI, HuggingFace CLI, aria2 for fast downloads
- 💾 Persistent volume storage — models and images survive pod restarts

---

## Quick Start (5 minutes)

### 1. Create a RunPod pod

1. Go to [RunPod](https://www.runpod.io)
2. **Create a new pod** with these settings:
   - **Image**: `ghcr.io/spitznasio/stability-matrix-runpod:main` (5090) or `:main-4090` (4090)
   - **GPU**: RTX 5090 (Blackwell) or RTX 4090 (Ada)
   - **Container Disk**: 10 GB minimum
   - **Volume Disk**: 100+ GB (for models and outputs)

- **Port Mapping**: Expose `8080`, `8000`, `9090`, `8001`, `8002` as HTTP

### 2. Set environment variables

In the pod's **Environment** section, set:

```
CIVITAI_API_TOKEN=your_token_here
```

(Get a token from [CivitAI Settings](https://civitai.com/user/account) → API Keys.)

**Optional:**

- `POD_USERNAME` and `POD_PASSWORD` — login for CivitAI Manager, Server Admin, OneDrive Sync Manager and code-server (code-server asks only for the password). **Set the password before the first start.** The username defaults to `admin`
- `ALLOW_OPEN_INVOKEAI` — `1` opens InvokeAI on port 9090 to anybody with the link; see [InvokeAI](#invokeai--generate-images)
- `ALLOW_HTTP_LOGIN` — `1` allows logins over plain HTTP, for example on the pod's public IP; RunPod's proxy links don't need it
- `CIVITAI_MANAGER_USERNAME` and `CIVITAI_MANAGER_PASSWORD` — a separate login for CivitAI Manager
- `CIVITAI_MANAGER_SESSION_SECRET` — signs the session cookie; if unset, sessions reset on restart
- `CIVITAI_DOWNLOAD_DIR` — destination folder for CivitAI Manager's "Download to folder" (aria2) path; defaults to `/workspace/civitai-downloads`
- `SERVER_ADMIN_USERNAME` and `SERVER_ADMIN_PASSWORD` — a separate login for Server Admin
- `CODE_SERVER_PASSWORD` — a separate password for code-server
- `SERVER_ADMIN_SESSION_SECRET` — signs the Server Admin session cookie; if unset, sessions reset on restart
- `ONEDRIVE_MANAGER_USERNAME` — a separate username for OneDrive Sync Manager
- `ONEDRIVE_MANAGER_PASSWORD_HASH` — bcrypt hash of a separate password for OneDrive Sync Manager
- `ONEDRIVE_MANAGER_SESSION_SECRET` — session-signing secret for OneDrive Sync Manager
- `ONEDRIVE_CLIENT_ID` — Microsoft app registration client ID (app must allow public client/device-code flow)
- `ONEDRIVE_TENANT_ID` — optional, defaults to `common`
- `ONEDRIVE_SCOPES` — optional, defaults to `Files.ReadWrite.AppFolder User.Read` (`offline_access`, `openid`, and `profile` are filtered because MSAL treats them as reserved)
- `ONEDRIVE_SYNC_LOCAL_BASE_ROOT` — optional, defaults to `/workspace`
- `ONEDRIVE_SYNC_JOB_HISTORY_MAX_JOBS` — optional, defaults to `250` (oldest jobs are pruned)
- `ONEDRIVE_SYNC_JOB_MAX_EVENTS` — optional, defaults to `200` (oldest events per job are pruned)
- `ONEDRIVE_MANAGER_LOG_LEVEL` — optional, defaults to `INFO`; set to `DEBUG` for per-request detail (visible via Server Admin's log viewer, service key `onedrive-sync`)

If you set no `POD_PASSWORD`, the pod generates one at first start. To read it, run `cat /workspace/server-admin/credentials.env` over SSH or in RunPod's web terminal.

### 3. Start the pod

Click **Start Pod**. Wait ~2 minutes for services to boot. RunPod will show proxy URLs for ports 8080, 8000, 9090, 8001, and 8002.

Done! All services are now running.

---

## Using the Services

### InvokeAI — Generate Images

InvokeAI v6 has no login, and RunPod's proxy links are public. So InvokeAI listens only inside the pod unless you choose otherwise:

- **SSH tunnel (private):** run `ssh -L 9090:localhost:9090 root@<pod-ip> -p <ssh-port>` on your computer, then open <http://localhost:9090>. This needs `22/tcp` exposed and a public IP.
- **Public link:** set `ALLOW_OPEN_INVOKEAI=1`, or set it on Server Admin's **Environment** page and restart InvokeAI. Anybody with the **9090** link can then use InvokeAI and see your images.

Then:

1. Open InvokeAI at one of those addresses
2. Enter a text prompt (e.g., "a cat wearing sunglasses")
3. Click **Generate**
4. Download your image or view history

[InvokeAI docs](https://invoke-ai.github.io/InvokeAI/) for advanced features.

### CivitAI Manager — Install Models

The CivitAI Manager lets you search and install models without leaving RunPod. Choose **Install** for direct installation, or **Download to folder** for large checkpoints.

#### Fast install (single-connection)

1. Click the **8000** proxy link (or `https://<pod-id>-8000.proxy.runpod.net`)
2. **Search** for a model (e.g., "Pony Diffusion")
3. Click the model to see versions and details
4. Click **Install** on a version — it downloads and registers with InvokeAI
5. Refresh InvokeAI and the model appears in the model selector

#### Download to folder (multi-connection, resumable)

For large checkpoints, use **Download to folder** instead — it queues the file with `aria2` (16-way segmented, resumable, checksum-verified) into `CIVITAI_DOWNLOAD_DIR` (default `/workspace/civitai-downloads`).

Then use the **Downloads** tab in the CivitAI Manager to:

- See all downloaded files and their metadata
- Check which files are already installed in InvokeAI
- Click **Install** to register a downloaded file with InvokeAI — this brings in the description and trigger words automatically (no manual annotation needed)

**Tip:** The CivitAI Manager respects your API token for faster downloads.

### Server Admin — System Control & Telemetry

A centralized dashboard for managing all services running on the pod.

1. Click the **8001** proxy link (or `https://<pod-id>-8001.proxy.runpod.net`)
2. View real-time GPU, network, and system telemetry
3. Start, stop, or restart services (InvokeAI, code-server, CivitAI Manager, the aria2 RPC daemon, OneDrive Sync Manager)
4. View live logs for each service for debugging

Settings saved on the **Environment** page are kept in `/workspace/server-admin/env-overrides.env`. Only the variables listed on that page are read from it.

### code-server — Terminal & Scripts

1. Click the **8080** proxy link (or `https://<pod-id>-8080.proxy.runpod.net`)
2. You're in VS Code. Open a terminal: `Ctrl+`` (backtick) or **Terminal** → **New Terminal**
3. Navigate to `/workspace` to access:
   - `/workspace/invokeai` — InvokeAI data, models, outputs
   - `/workspace` — scripts for downloading/uploading to S3, restarting InvokeAI, etc.

### OneDrive Sync Manager — Manual Sync

1. Open the **8002** proxy link (`https://<pod-id>-8002.proxy.runpod.net`).
2. Sign in with your local OneDrive Sync Manager credentials.
3. Click **Connect OneDrive**.
4. Complete Microsoft device-code sign-in using the code shown in the app.
5. Use **Dry-Run** and **Start Sync Job** for one-way local-to-OneDrive uploads.

All uploads are scoped to your app folder in OneDrive (`Apps/<your-app-name>`). The "remote folder" field is a subpath inside that app folder.

### OneDrive Sync Jobs — Lifecycle & Cancellation

- Lifecycle states: `queued` -> `running` -> `completed`.
- If cancellation is requested: `running` -> `cancelling` -> `cancelled`.
- Cancel from dashboard latest job, history table, or job detail page.
- History and detail pages auto-refresh every few seconds while jobs are active.
- Job history and event logs are automatically retention-bounded by the two `ONEDRIVE_SYNC_JOB_*` environment variables above.

---

## Common Tasks

### Download a model via CivitAI Manager (easiest)

See **Using the Services > CivitAI Manager** above.

### Download models from HuggingFace or external sources

Use code-server's terminal:

```bash
cd /workspace/invokeai/models/checkpoints

# HuggingFace (fast with HF_HUB_ENABLE_HF_TRANSFER=1, already set)
huggingface-cli download username/model-name model.safetensors --local-dir .

# Generic HTTP with aria2
aria2c -x 16 -s 16 "https://example.com/model.safetensors"
```

### Restart InvokeAI

If InvokeAI crashes or you need a clean reload:

```bash
bash /workspace/restart_invokeai.sh
```

### Backup models or images to S3

```bash
# Back up generated images
python /workspace/upload_images_to_s3.py --bucket my-bucket --prefix invokeai/images

# Back up models
python /workspace/upload_models_to_s3.py \
  --bucket my-bucket \
  --prefix invokeai/models \
  --source /workspace/invokeai/models
```

Requires AWS credentials (set `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` as env vars).

### Restore models from S3

```bash
python /workspace/download_from_s3_skip_existing.py \
  --bucket my-bucket \
  --prefix invokeai/models \
  --dest /workspace/invokeai/models
```

---

## Stopping & Restarting

### Stop the pod

Click **Stop Pod** in RunPod. Models, images, and all configuration persist on the volume disk — nothing is lost.

### Restart the pod

Click **Start Pod**. The same volume disk reattaches, and all services boot again with your models intact.

**⚠️ Important:** The volume disk is tied to a specific physical host. If you stop the pod and the 5090/4090 is fully rented out in that datacenter, you may not be able to restart on the same volume.

---

## Configuration

### CivitAI token injection

When the container starts, `start.sh` reads `CIVITAI_API_TOKEN` from the environment and writes it into `/workspace/invokeai/invokeai.yaml` so InvokeAI can download from CivitAI without auth issues. This happens automatically — you don't need to configure it manually.

### Memory/performance tuning

The image sets these environment variables by default:

| Var | Value | When to override |
| --- | --- | --- |
| `PYTORCH_CUDA_ALLOC_CONF` | `backend:cudaMallocAsync` | If you hit OOM errors, try `max_split_size_mb:512,expandable_segments:True` or `garbage_collection_threshold:0.8` |
| `MALLOC_MMAP_THRESHOLD_` | `1048576` | Mitigates a Linux glibc allocator issue where system RAM (not VRAM) climbs gradually across generations. Rarely needs overriding. |
| `CUDA_MODULE_LOADING` | `LAZY` | Rarely needed |
| `SD_USE_FP4` | `1` (5090 image only) | Rarely needed |
| `HF_HUB_ENABLE_HF_TRANSFER` | `1` | Already optimized for fast HF downloads |

To override, set them as RunPod env vars before starting the pod.

---

## Troubleshooting

### CivitAI Manager won't load / shows an error

1. Check that the pod is running and all required ports (8080, 8000, 9090, 8001, 8002) are exposed.
2. Wait ~30 seconds and refresh — services take time to boot.
3. Check the pod's **Logs** tab or the **Server Admin** service logs for errors.

### InvokeAI is slow to generate

- Ensure you're using the correct image variant for your GPU (`:main` for 5090, `:main-4090` for 4090).
- On first generation with a new model, warm-up is slow (compiling kernels). Subsequent generations are faster.
- Check **Settings** → **Performance** in InvokeAI to adjust batch size and memory allocation.

### Models keep disappearing after restart

Models are stored on the volume disk at `/workspace/invokeai/models`, so they should persist. If they're disappearing, the volume disk may have detached or reset. Check RunPod's volume status.

### I can't restart my pod on the same volume

The volume is tied to a specific physical host. If that host is fully booked, create a new pod with a different volume or contact RunPod support.

---

## Technical Details (For Developers)

### Image variants

Two Dockerfiles for different GPUs:

| Image | GPU | PyTorch | CUDA | Notes |
| --- | --- | --- | --- | --- |
| `stability-matrix-runpod:main` | RTX 5090 (Blackwell) | 2.9.1 | 13.0 | Supports sm_120 compute capability |
| `stability-matrix-runpod:main-4090` | RTX 4090 (Ada) | 2.7.1 | 12.8.1 | Stable, widely used |
| `stability-matrix-runpod:v7` | Any NVIDIA GPU from Turing onward | 2.13.0 | 13.0 | InvokeAI v7; built by `build-v7.yml`, see [README-V7.md](README-V7.md) |

### Build & deploy

Push to `main` → GitHub Actions builds and pushes the RTX 5090 image (`:main`) to GHCR. The RTX 4090 image (`:main-4090`) is manual-only, since the 5090 image covers the vast majority of usage:

```bash
# Trigger a 5090 build
git push origin main

# Trigger a 4090 build (also rebuilds 5090)
gh workflow run build.yml

# Check build status
gh run list --workflow=build.yml
```

After a build completes, update your RunPod template:

```bash
~/.local/bin/runpodctl template update --id <template-id> \
  --imageName ghcr.io/spitznasio/stability-matrix-runpod:main
```

### Volume disk architecture

- **Path:** `/workspace` is a RunPod-managed persistent volume disk
- **Data:** Models (`/workspace/invokeai/models`), outputs (`/workspace/invokeai/outputs`), config (`/workspace/invokeai/invokeai.yaml`) all live here
- **App code:** `civitai_manager`, `server_admin`, and `onedrive_sync_manager` are all installed at `/opt` (outside the volume mount) so they're not hidden when the volume attaches

---

## References

- [InvokeAI Documentation](https://invoke-ai.github.io/InvokeAI/)
- [CivitAI](https://civitai.com)
- [RunPod](https://www.runpod.io)
- [CLAUDE.md](CLAUDE.md) — technical architecture & file guide
- [IMPORTANT.md](IMPORTANT.md) — Blackwell/5090-specific gotchas and memory-tuning notes
