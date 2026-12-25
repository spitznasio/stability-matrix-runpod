# InvokeAI v7 RunPod image: design

**Status:** approved in conversation 2026-12-25

## Intent
A fresh-install InvokeAI v7 image, tuned for RunPod Pods, published beside the v6 images. One image serves every NVIDIA GPU from Turing onward.

**Non-goals:** upgrading v6 data; changing `:main` or `:main-4090`; Serverless.

**Would be a failure:** v7 opening a v6 database (the migration is one-way); any public port giving control without a login.

## Approaches
| Approach | Trade-off |
|---|---|
| **Invoke's official `v7.0.1-cuda` image + our apps (chosen)** | 4.25 GB compressed base with Invoke's locked dependencies. We own the RunPod startup. |
| `runpod/pytorch:3.1.1-cu1300-torch2130` + pip install | 9.73 GB base. Some hosts may have it cached, which RunPod does not guarantee. |
| Ubuntu + our own `uv sync` | Similar size to the chosen one, more to maintain. |

## Design
- **Image:** `Dockerfile.v7`, base pinned by tag and digest, published as `:v7` and `:v7-<sha>` by a manual workflow run.
- **Isolation:** our apps live in `/opt/apps` and run from `/opt/apps-venv`; Invoke keeps `/opt/venv` untouched.
- **Startup:** `start-v7.sh` replaces Invoke's entrypoint (which recursively chowns the data root on every boot). `tini` is PID 1. SIGTERM stops services through the supervisor. SSH is preinstalled.
- **Data:** `INVOKEAI_ROOT=/workspace/invokeai7`, on the volume disk.
- **One password by default:** `POD_USERNAME` (default `admin`) and `POD_PASSWORD` apply to every app; each app's own variables override them. If `POD_PASSWORD` is unset, one is generated once and stored mode 0600 in `/workspace/server-admin/credentials.env`. The pod log names the file, never the password.
- **InvokeAI sign-in:** on. On first boot InvokeAI starts on 127.0.0.1, the administrator is created, then it restarts on 0.0.0.0. If creation fails it is stopped, so no visitor can claim the account. CivitAI Manager signs in with the same account and renews its token on a 401. With no credentials set (v6) it behaves as today.
- **Other sign-ins:** code-server, Server Admin and CivitAI Manager always require a login in this image. OneDrive already does, and starts only when `ONEDRIVE_CLIENT_ID` is set.
- **Tuning:** no v6 allocator overrides; `INVOKEAI_HTTP_COMPRESSION_LEVEL=1`.
- **RunPod template:** CUDA floor 13.0, secrets for passwords and tokens, exact image tag.

## GPU support
- **Supported by the CUDA 13.0 build:** Turing, Ampere (A40, A100), Ada (4090, L4, L40S, RTX 6000 Ada), Hopper (H100, H200), Blackwell (5090, RTX PRO 4000 to 6000, B200, B300). Multi-GPU pods use every GPU.
- **Not supported:** V100 (too old for this build) and AMD MI300X/MI350X (need Invoke's separate ROCm image).
- **Host requirement:** R580 or newer driver, enforced by the CUDA 13.0 floor.

## Calls made by the builder
- CivitAI Manager holds the token in memory only.
- Services run as root, as in the v6 image.

## Acceptance
On a real pod: cold-start time, sign-in on every port, a CivitAI install, an image generation, stop/restart with data intact. Creating a pod needs the user's go and a quoted price.
