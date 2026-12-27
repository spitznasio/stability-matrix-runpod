# InvokeAI v7 on RunPod

`ghcr.io/spitznasio/stability-matrix-runpod:v7` runs InvokeAI 7.0.1 with CivitAI Manager, Server Admin, OneDrive Sync Manager and code-server. It is a fresh install: it does not read or change data from the v6 images (`:main`, `:main-4090`).

## Which GPU

| GPU | Works? |
| --- | --- |
| RTX PRO 4000 to 6000, RTX 50-series, B200, B300 | Yes |
| RTX 40-series, L4, L40, L40S, RTX Ada | Yes |
| H100, H200 | Yes |
| A40, A100, RTX A-series, RTX 30-series | Yes |
| V100 | No, too old for v7's CUDA build |
| AMD (MI300X, MI350X) | No, needs a different image |

This list follows InvokeAI's stated requirements. Not every card has been tested with this image.

## Set up the pod

- **CUDA filter:** 13.0 or later (under **Additional Filters**). Older hosts have drivers that v7 can't use.
- **Container disk:** 30 GB
- **Volume disk:** 100 GB or more, mounted at `/workspace`
- **HTTP ports:** `8000`, `8001`, `8002`, `8080`, `9090`
- **TCP port:** `22`, for SSH and file transfer
- **Image tag:** use an exact `:v7-<commit>` tag if you want the pod to stay the same until you change it.

Store passwords and tokens as [RunPod Secrets](https://docs.runpod.io/pods/templates/secrets) and refer to them as `{{ RUNPOD_SECRET_name }}`.

| Variable | Purpose |
| --- | --- |
| `POD_PASSWORD` | Password for every app. **Set this before the first start.** |
| `POD_USERNAME` | Username for every app. Default: `admin` |
| `CIVITAI_API_TOKEN` | CivitAI downloads |
| `HF_TOKEN` | Gated Hugging Face models |
| `ONEDRIVE_CLIENT_ID` | Turns on OneDrive Sync Manager |

To give one app its own login, set its variables: `CODE_SERVER_PASSWORD`, `INVOKE_ADMIN_USERNAME` / `INVOKE_ADMIN_PASSWORD`, `SERVER_ADMIN_USERNAME` / `SERVER_ADMIN_PASSWORD`, `CIVITAI_MANAGER_USERNAME` / `CIVITAI_MANAGER_PASSWORD`, `ONEDRIVE_MANAGER_USERNAME` / `ONEDRIVE_MANAGER_PASSWORD_HASH`.

## Signing in

RunPod's proxy links are public, so every app requires a login. code-server asks only for the password. Logins work only over HTTPS, as on RunPod's links; `ALLOW_HTTP_LOGIN=1` also allows plain HTTP, for example on the pod's public IP. After five wrong passwords, an app makes everybody wait up to 10 seconds between attempts.

**If you didn't set `POD_PASSWORD`,** the pod generated one. Open RunPod's web terminal and run:

```bash
cat /workspace/server-admin/credentials.env
```

**To change InvokeAI's password,** change it in InvokeAI first, then set `INVOKE_ADMIN_PASSWORD` to match and restart the pod. CivitAI Manager uses it to install models. Changing `POD_PASSWORD` alone does not change an existing InvokeAI account.

## Custom nodes

Put custom nodes in `/workspace/invokeai7/nodes`. If they need extra Python packages, list them in `/workspace/invokeai7/custom-node-requirements.txt`. The pod installs that list at every start, because packages installed by hand are lost when it stops. A package that would replace one of InvokeAI's own is refused, and InvokeAI starts without that list.

To install something for the current session only:

```bash
uv pip install --python /opt/venv/bin/python --constraint /opt/invoke-constraints.txt <package>
```

## Services and files

Use Server Admin, or run this from any terminal:

```bash
pod-service restart invokeai
```

The other names are `code-server`, `civitai-manager`, `onedrive-sync` and `aria2-rpc`.

- InvokeAI data: `/workspace/invokeai7`
- S3 and CivitAI scripts: `/opt/apps/tools`. Pass `/workspace/invokeai7/...` paths; their defaults point at the v6 folder.
- SSH sessions don't contain your tokens. RunPod's web terminal does.

**Network volumes** outlive the pod, unlike the volume disk, but InvokeAI's database may not be able to use its safest write mode on them. Back up `/workspace/invokeai7/databases` if you use one.

## If InvokeAI doesn't start

Open Server Admin's Logs page. If the pod log says InvokeAI "has no administrator", it was kept off the public port on purpose; fix the cause shown there and restart the pod. Starting it from Server Admin before then runs it privately, so its public link won't work.

This image doesn't allow `multiuser: false` or an external database, because it can't then confirm that InvokeAI needs a login.
