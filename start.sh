#!/bin/bash

# Values saved on Server Admin's Environment page win over the template's. Loaded
# first, so every later export and service sees them. Never source the file:
# whatever can write to the volume could then run commands here.
if overrides="$(python3 -m server_admin.env_vars)"; then
    eval "$overrides"
else
    echo "Could not read the settings saved in Server Admin; using the template's"
fi
unset overrides

mkdir -p /workspace/invokeai
mkdir -p /workspace/civitai-downloads

# Full SSH (public IP, key auth, SCP/SFTP-capable) per RunPod's docs:
# https://docs.runpod.io/pods/configuration/use-ssh#full-ssh-via-public-ip-with-key-authentication
# RunPod injects the account's SSH public key(s) into $PUBLIC_KEY — sshd
# itself isn't started by our custom ENTRYPOINT (it replaces whatever the
# base image's own entrypoint would have done), so it has to be started here.
# No-op if $PUBLIC_KEY is unset (e.g. local/non-RunPod runs).
if [ -n "$PUBLIC_KEY" ]; then
    mkdir -p ~/.ssh
    chmod 700 ~/.ssh
    echo "$PUBLIC_KEY" >> ~/.ssh/authorized_keys
    chmod 600 ~/.ssh/authorized_keys
    # sshd refuses to start without this ("Missing privilege separation
    # directory") — /var/run is often not persisted into the built image layer.
    mkdir -p /var/run/sshd
    service ssh start
fi

# Every app needs a login: its own variables, else POD_USERNAME / POD_PASSWORD,
# else a password generated once and kept on the volume. Without them nothing may
# start, but SSH above stays up so the cause can be fixed.
if ! logins="$(python3 -m server_admin.credentials)"; then
    echo "Could not set up logins; not starting any service."
    sleep infinity
fi
eval "$logins"
unset logins

# Secret shared between the aria2 RPC daemon and CivitAI Manager (the only
# client that talks to it). Generated per boot if not set as a RunPod env
# var; exported before any supervised process starts so both the aria2c
# process and civitai-manager inherit the same value via os.environ.
export ARIA2_RPC_SECRET="${ARIA2_RPC_SECRET:-$(python3 -c 'import secrets; print(secrets.token_hex(32))')}"

# InvokeAI's own downloader reads tokens only from invokeai.yaml, so add
# CIVITAI_API_TOKEN / HF_TOKEN there before it starts.
CONFIG_SCHEMA_VERSION=4.0.2 python3 -m server_admin.invoke_config \
    || echo "Could not add API tokens to invokeai.yaml"

# code-server (8080), InvokeAI (9090), CivitAI Manager (8000), and OneDrive
# Sync Manager (8002) are started and supervised by the Server Admin app's
# process supervisor, so they get PID tracking, log capture, and
# start/stop/restart control from its UI.
# InvokeAI v6 has no login, and RunPod's links are public, so it only listens
# inside the pod unless ALLOW_OPEN_INVOKEAI=1.
python3 -m server_admin.supervisor start code-server
python3 -m server_admin.supervisor start invokeai
python3 -m server_admin.supervisor start aria2-rpc
python3 -m server_admin.supervisor start civitai-manager
python3 -m server_admin.supervisor start onedrive-sync

# Server Admin web app on port 8001. It can stop and start every other service.
uvicorn server_admin.main:app \
    --app-dir /opt \
    --host 0.0.0.0 \
    --port 8001 &

# OneDrive Sync Manager web app on port 8002, started above via the Server
# Admin supervisor (key: onedrive-sync) for PID tracking, log capture, and
# start/stop/restart control from its UI.

echo "Services started:"
echo "  code-server     : http://0.0.0.0:8080"
echo "  CivitAI Manager : http://0.0.0.0:8000"
case "${ALLOW_OPEN_INVOKEAI,,}" in
    1 | true | yes) echo "  InvokeAI        : http://0.0.0.0:9090 (open to anybody with the link)" ;;
    *) echo "  InvokeAI        : http://127.0.0.1:9090 (inside the pod only; it has no login. ALLOW_OPEN_INVOKEAI=1 opens it)" ;;
esac
echo "  Server Admin    : http://0.0.0.0:8001"
echo "  OneDrive Sync   : http://0.0.0.0:8002"

# Keep container alive regardless of subprocess exit codes
sleep infinity
