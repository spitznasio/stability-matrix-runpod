#!/bin/bash
# Checks a built v7 image without a GPU: smoke-v7.sh <image> [base-image]
# Meant for GitHub Actions. It needs Docker, about 8 GB of RAM and a few minutes.
set -uo pipefail
IMAGE=$1
BASE=${2:-$(sed -n 's/^FROM //p' "$(dirname "$0")/../Dockerfile.v7")}
NAME=v7-smoke
VOLUME=v7-smoke-data
WORK=$(mktemp -d)
failures=0

pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1"; [ $# -gt 1 ] && echo "      got: ${2:0:600}"; failures=$((failures + 1)); }
check() { if [ "$2" = "$3" ]; then pass "$1"; else fail "$1 (wanted: $3)" "$2"; fi; }
contains() { if [[ "$2" == *"$3"* ]]; then pass "$1"; else fail "$1 (wanted: $3)" "$2"; fi; }
lacks() { if [[ "$2" == *"$3"* ]]; then fail "$1"; else pass "$1"; fi; }
in_pod() { docker exec "$NAME" "$@" 2>&1; }
code() { curl -s -o /dev/null -w '%{http_code}' -m 20 "$@"; }

# shellcheck disable=SC2329
cleanup() {
    if [ "$failures" -gt 0 ]; then
        echo "----- container log"; docker logs "$NAME" 2>&1 | tail -60
        echo "----- InvokeAI log"; docker exec "$NAME" tail -60 /tmp/server-admin/logs/invokeai.log 2>&1
    fi
    docker rm -f "$NAME" > /dev/null 2>&1
    docker volume rm "$VOLUME" > /dev/null 2>&1
    rm -rf "$WORK"
}
trap cleanup EXIT

start_pod() {
    docker run -d --name "$NAME" -v "$VOLUME:/workspace" -e PUBLIC_KEY="$(cat "$WORK/key.pub")" \
        -p 8000:8000 -p 8001:8001 -p 8080:8080 -p 9090:9090 "$@" "$IMAGE" > /dev/null
    for _ in $(seq 150); do
        if docker logs "$NAME" 2>&1 | grep -q '\[start\] InvokeAI :9090'; then break; fi
        sleep 2
    done
    for _ in $(seq 90); do
        if [ "$(code http://localhost:9090/api/v1/auth/status)" = 200 ] \
            && [ "$(code http://localhost:8000/health)" = 200 ]; then return; fi
        sleep 2
    done
    fail "services answered in time"
}

cookie() { sed -n 's/^set-cookie: \([^;]*\).*/Cookie: \1/Ip' "$WORK/$1" | head -1; }

invoke_login() {
    curl -s -m 20 -H 'Content-Type: application/json' \
        -d "{\"identifier\": \"admin\", \"password\": \"$1\"}" http://localhost:9090/api/v1/auth/login
}

echo "== Python environments"
docker volume rm "$VOLUME" > /dev/null 2>&1
run_in() { docker run --rm --entrypoint /bin/bash "$@" 2>&1; }
contains "torch is Invoke's build" \
    "$(run_in "$IMAGE" -c 'cd /tmp; /opt/venv/bin/python -c "import torch; print(torch.__version__)"')" "2.13.0+cu130"
arches=$(run_in "$IMAGE" -c '/opt/venv/bin/python -c "import torch; print(torch._C._cuda_getArchFlags())"')
# No sm_89: PyTorch runs the sm_86 code on RTX 40-series and L4/L40 cards.
for arch in sm_80 sm_86 sm_90 sm_100 sm_120; do contains "torch supports $arch" "$arches" "$arch"; done
contains "invokeai imports from Invoke's checkout" \
    "$(run_in "$IMAGE" -c 'cd /tmp; /opt/venv/bin/python -c "import invokeai.version as v; print(v.__file__)"')" \
    "/opt/invokeai/invokeai/version/"
contains "our apps are invisible to Invoke's Python" \
    "$(run_in "$IMAGE" -c 'cd /tmp; /opt/venv/bin/python -c "import server_admin"')" "ModuleNotFoundError"
freeze='uv pip freeze --python /opt/venv/bin/python | sort'
# Pulled first: the build doesn't leave the base in the local image list, and
# docker run's pull progress would end up in the comparison.
docker pull -q "$BASE" > /dev/null
base_packages=$(run_in "$BASE" -c "$freeze")
[ "$(wc -l <<< "$base_packages")" -gt 100 ] || fail "read the base image's packages" "$base_packages"
check "Invoke's packages are unchanged" "$(diff <(echo "$base_packages") <(run_in "$IMAGE" -c "$freeze"))" ""

echo "== First boot, no password set"
ssh-keygen -q -t ed25519 -N '' -f "$WORK/key"
start_pod
password=$(in_pod /opt/apps-venv/bin/python -c "
import shlex; print(shlex.split(open('/workspace/server-admin/credentials.env').read().split('=', 1)[1])[0])")
[ "${#password}" -ge 24 ] && pass "a password was generated" || fail "a password was generated"
check "credentials file is private" "$(in_pod stat -c %a /workspace/server-admin/credentials.env)" 600
log=$(docker logs "$NAME" 2>&1)
contains "log says where the password is" "$log" "/workspace/server-admin/credentials.env"
lacks "log does not contain the password" "$log" "$password"
lacks "process list does not contain the password" "$(in_pod bash -c 'cat /proc/[0-9]*/cmdline | tr "\0" " "')" "$password"

contains "InvokeAI was private until it had an administrator" \
    "$(in_pod grep -om1 -E '(127\.0\.0\.1|0\.0\.0\.0|localhost):9090' /tmp/server-admin/logs/invokeai.log)" "127.0.0.1:9090"

echo "== Logins"
contains "InvokeAI has its administrator" "$(curl -s http://localhost:9090/api/v1/auth/status)" '"setup_required":false'
check "InvokeAI refuses anonymous API calls" "$(code http://localhost:9090/api/v2/models/)" 401
contains "InvokeAI login works" "$(invoke_login "$password")" '"token"'
check "code-server redirects to login" "$(code http://localhost:8080/)" 302
check "code-server login works" "$(code -d "password=$password" http://localhost:8080/login)" 302
contains "code-server rejects a wrong password" "$(curl -s -d 'password=wrong' http://localhost:8080/login)" "Incorrect password"
for app in "8001 dashboard" "8000 installed"; do
    read -r port page <<< "$app"
    check "port $port redirects to login" "$(code "http://localhost:$port/$page")" 307
    check "port $port login works" "$(code -D "$WORK/$port" --data-urlencode username=admin \
        --data-urlencode "password=$password" "http://localhost:$port/login")" 303
    contains "port $port cookie is HTTPS-only" "$(tr '[:upper:]' '[:lower:]' < "$WORK/$port")" "; secure"
    # Sent by hand, because curl may keep an HTTPS-only cookie off plain HTTP.
    check "port $port opens after login" "$(code -H "$(cookie "$port")" "http://localhost:$port/$page")" 200
    check "port $port refuses another site's request" "$(code -H 'Sec-Fetch-Site: same-site' \
        --data-urlencode username=admin --data-urlencode "password=$password" "http://localhost:$port/login")" 403
done
installed=$(curl -s -m 30 -H "$(cookie 8000)" http://localhost:8000/installed)
for error in "rejected the request" "Could not reach" "timed out"; do
    lacks "CivitAI Manager reaches InvokeAI (no '$error')" "$installed" "$error"
done

echo "== SSH session"
docker cp -q "$WORK/key" "$NAME:/tmp/key"
in_pod bash -c 'chown root:root /tmp/key; chmod 600 /tmp/key'
session=$(in_pod ssh -i /tmp/key -o StrictHostKeyChecking=no -o BatchMode=yes root@localhost \
    'command -v python invokeai-web; env; pod-service status invokeai; /opt/apps-venv/bin/python -m server_admin.supervisor restart code-server')
contains "SSH finds Invoke's python" "$session" "/opt/venv/bin/python"
contains "SSH finds invokeai-web" "$session" "/opt/venv/bin/invokeai-web"
lacks "SSH environment has no password" "$session" "$password"
contains "pod-service works over SSH" "$session" "running=True"
contains "a service can't be restarted without its login" "$session" "use: pod-service"

echo "== Stop, then a new container on the same volume"
in_pod bash -c 'printf "cowsay==6.1\n" > "$INVOKEAI_ROOT/custom-node-requirements.txt"' > /dev/null
in_pod bash -c 'printf "touch /workspace/ran\nLD_PRELOAD=/workspace/x.so\nCIVITAI_MANAGER_LOG_LEVEL=WARNING\n" \
    > /workspace/server-admin/env-overrides.env' > /dev/null
docker stop -t 90 "$NAME" > /dev/null
check "stops cleanly" "$(docker inspect -f '{{.State.ExitCode}}' "$NAME")" 0
contains "services were stopped" "$(docker logs "$NAME" 2>&1)" "[start] Stopped"
docker rm "$NAME" > /dev/null
start_pod
lacks "administrator setup is skipped" "$(docker logs "$NAME" 2>&1)" "creating the administrator privately"
contains "a saved setting is applied" "$(in_pod cat /run/pod-environment)" "CIVITAI_MANAGER_LOG_LEVEL=WARNING"
lacks "an unknown saved setting is ignored" "$(in_pod cat /run/pod-environment)" "LD_PRELOAD"
check "the saved settings file is not executed" "$(in_pod bash -c 'ls /workspace/ran 2> /dev/null')" ""
contains "the same password still works" "$(invoke_login "$password")" '"token"'
contains "custom-node package was reinstalled" \
    "$(in_pod /opt/venv/bin/python -c 'import cowsay; print(cowsay.__file__)')" "/opt/venv/"

echo "== A custom node that wants another torch, and a supplied password"
in_pod bash -c 'printf "torch==2.7.1\n" > "$INVOKEAI_ROOT/custom-node-requirements.txt"' > /dev/null
docker rm -f "$NAME" > /dev/null
start_pod -e POD_PASSWORD="it's \$HOME \"q\""
contains "the conflicting package is refused" "$(docker logs "$NAME" 2>&1)" "Some custom-node packages were not installed"
contains "torch is untouched" "$(in_pod /opt/venv/bin/python -c 'import torch; print(torch.__version__)')" "2.13.0+cu130"
check "InvokeAI still starts" "$(code http://localhost:9090/api/v1/auth/status)" 200
check "a password with quotes and \$ works" "$(code --data-urlencode username=admin \
    --data-urlencode "password=it's \$HOME \"q\"" http://localhost:8001/login)" 303

echo
if [ "$failures" -gt 0 ]; then echo "$failures check(s) failed"; exit 1; fi
echo "All checks passed"
