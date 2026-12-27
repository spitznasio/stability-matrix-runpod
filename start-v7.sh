#!/bin/bash
# Entrypoint for the InvokeAI v7 image (Dockerfile.v7). Runs under tini.

APPS_PYTHON=/opt/apps-venv/bin/python
INVOKE_PYTHON=/opt/venv/bin/python
SERVICES=(civitai-manager onedrive-sync invokeai code-server aria2-rpc)
WEB_PID=""

log() { echo "[start] $*"; }
service_ctl() { "$APPS_PYTHON" -m server_admin.supervisor "$@" > /dev/null; }

# Stop everything cleanly, so InvokeAI can finish its database writes.
shutdown() {
    trap '' TERM INT
    log "Stopping services"
    [ -n "$WEB_PID" ] && kill "$WEB_PID" 2> /dev/null
    local pids=() key
    for key in "${SERVICES[@]}"; do
        service_ctl stop "$key" &
        pids+=($!)
    done
    wait "${pids[@]}"
    log "Stopped"
    exit 0
}
trap shutdown TERM INT

# A container restarted after a crash keeps /tmp, and old PID files could point
# at unrelated processes.
rm -f /tmp/server-admin/*.pid

if ! { mkdir -p /workspace/server-admin && touch /workspace/server-admin/.write-test; }; then
    log "/workspace is not writable, so nothing can be saved. Check the pod's volume. Not starting any service."
    exit 1
fi
rm -f /workspace/server-admin/.write-test

# --- Settings and logins -----------------------------------------------------
# Values saved on Server Admin's Environment page win over the template's.
# Never source that file: whatever can write to the volume could run commands.
if overrides="$("$APPS_PYTHON" -m server_admin.env_vars)"; then
    eval "$overrides"
else
    log "Could not read the settings saved in Server Admin; using the template's"
fi
unset overrides

# Nothing may start without its login, so a failure here ends the boot.
if ! logins="$("$APPS_PYTHON" -m server_admin.credentials)"; then
    log "Could not set up logins; not starting any service."
    exit 1
fi
eval "$logins"
unset logins
ARIA2_RPC_SECRET="${ARIA2_RPC_SECRET:-$("$APPS_PYTHON" -c 'import secrets; print(secrets.token_hex(32))')}"
export ARIA2_RPC_SECRET

mkdir -p "$INVOKEAI_ROOT" "${CIVITAI_DOWNLOAD_DIR:-/workspace/civitai-downloads}"

# --- Shell environments --------------------------------------------------------
# SSH sessions don't inherit the container's environment. They get everything
# except secrets; pod-service gets everything.
write_environment() {
    local name
    while IFS= read -r name; do
        case "$name" in
            _ | PWD | OLDPWD | SHLVL | HOME | TERM | HOSTNAME) continue ;;
        esac
        if [ "$1" = public ] && [[ "$name" =~ (PASSWORD|TOKEN|SECRET|KEY|HASH|CREDENTIAL) ]]; then
            continue
        fi
        printf 'export %s=%q\n' "$name" "${!name}"
    done < <(compgen -e)
}
(
    umask 077
    write_environment all > /run/pod-environment
    write_environment public > /etc/rp_environment
)
cp /etc/rp_environment /etc/profile.d/00-pod-environment.sh
# First line, because Ubuntu's .bashrc returns early for `ssh host command`.
if ! grep -qs '/etc/rp_environment' ~/.bashrc; then
    touch ~/.bashrc
    printf '%s\n' 'source /etc/rp_environment' | cat - ~/.bashrc > /tmp/bashrc && mv /tmp/bashrc ~/.bashrc
fi

# --- SSH ---------------------------------------------------------------------
if [[ "${PUBLIC_KEY:-}" =~ [^[:space:]] ]]; then
    (
        umask 077
        mkdir -p ~/.ssh
        touch ~/.ssh/authorized_keys
        while read -r key; do
            if [ -n "$key" ] && ! grep -Fxq -- "$key" ~/.ssh/authorized_keys; then
                printf '%s\n' "$key" >> ~/.ssh/authorized_keys
            fi
        done <<< "${PUBLIC_KEY//$'\r'/}"
    )
    mkdir -p /run/sshd
    ssh-keygen -A > /dev/null
    /usr/sbin/sshd && log "SSH is ready"
else
    log "PUBLIC_KEY is not set, so SSH on port 22 is off"
fi

# --- Services that don't depend on InvokeAI ------------------------------------
"${UVICORN_EXECUTABLE}" server_admin.main:app --app-dir "$APPS_DIR" --host 0.0.0.0 --port 8001 &
WEB_PID=$!
service_ctl start code-server
service_ctl start aria2-rpc

# --- InvokeAI ----------------------------------------------------------------
"$APPS_PYTHON" -m server_admin.invoke_config || log "Could not add API tokens to invokeai.yaml"

# The container disk is wiped on every stop, so custom nodes' packages are
# reinstalled from this list. The constraints stop them replacing Invoke's own.
requirements="$INVOKEAI_ROOT/custom-node-requirements.txt"
if [ -s "$requirements" ]; then
    log "Installing packages from $requirements"
    timeout 900 uv pip install --python "$INVOKE_PYTHON" \
        --constraint /opt/invoke-constraints.txt -r "$requirements" \
        || log "Some custom-node packages were not installed (see above). InvokeAI will start without them."
fi

# The first visitor to a new InvokeAI becomes its administrator, and the proxy
# URL is public. The supervisor keeps InvokeAI on loopback until an
# administrator exists, so start it, create one, then start it again publicly.
has_admin() { "$APPS_PYTHON" -m server_admin.invoke_setup --check; }
if ! has_admin; then
    log "First InvokeAI start: creating the administrator privately"
    service_ctl start invokeai
    "$APPS_PYTHON" -m server_admin.invoke_setup
    service_ctl stop invokeai
fi
if has_admin; then
    service_ctl start invokeai
else
    log "InvokeAI was left stopped because it has no administrator (see above). Fix the cause, then restart the pod."
fi

service_ctl start civitai-manager
if [ -n "${ONEDRIVE_CLIENT_ID:-}" ]; then
    service_ctl start onedrive-sync
fi

log "InvokeAI :9090 | CivitAI Manager :8000 | Server Admin :8001 | OneDrive Sync :8002 | code-server :8080"

# `wait` rather than a foreground sleep, so the trap runs at once.
sleep infinity &
wait $!
