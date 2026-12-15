#!/usr/bin/env bash
#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Entrypoint of the ephemeral GitHub Actions runner container.
# Validates ENCODED_JIT_CONFIG, prepares the persistent cache directories,
# prunes the BuildKit cache if over CACHE_MAX_GB, wires docker -> rootless
# Podman socket when present, and runs ./run.sh --jitconfig until one job
# finishes (the container is then removed and systemd starts a new token).

set -euo pipefail

if [[ -z "${ENCODED_JIT_CONFIG:-}" ]]; then
    echo "ERROR: ENCODED_JIT_CONFIG is missing. Ensure fetch-jit-token.py ran before the container started." >&2
    exit 1
fi

# Persistent cache mounts may be owned by the host module user on first
# start. With keep-id they are normally writable; fall back to chown if not.
mkdir -p /home/runner/_work/_tool /home/runner/.buildx-cache 2>/dev/null || true
for dir in /home/runner/_work/_tool /home/runner/.buildx-cache; do
    if [[ -d "${dir}" && ! -w "${dir}" ]]; then
        chown -R "$(id -u):$(id -g)" "${dir}" 2>/dev/null \
            || sudo /usr/bin/chown -R "$(id -u):$(id -g)" "${dir}" 2>/dev/null \
            || echo "WARNING: ${dir} is not writable" >&2
    fi
done

# Prune the persistent BuildKit cache before starting a new job when it
# exceeds CACHE_MAX_GB (0 disables automatic pruning).
CACHE_DIR="/home/runner/.buildx-cache"
CACHE_MAX_GB="${CACHE_MAX_GB:-15}"
if [[ "${CACHE_MAX_GB}" =~ ^[0-9]+$ ]] && (( CACHE_MAX_GB > 0 )); then
    MAX_CACHE_KB=$(( CACHE_MAX_GB * 1024 * 1024 ))
    CURRENT_KB="$(du -sk "${CACHE_DIR}" 2>/dev/null | awk '{print $1}' || echo 0)"
    CURRENT_KB="${CURRENT_KB:-0}"
    if (( CURRENT_KB > MAX_CACHE_KB )); then
        echo "Pruning BuildKit cache (${CURRENT_KB} KB > ${MAX_CACHE_KB} KB, limit ${CACHE_MAX_GB} GB)..."
        find "${CACHE_DIR}" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
    fi
fi

# When expose_podman_socket is enabled the module mounts its rootless Podman
# socket as /var/run/docker.sock and sets DOCKER_HOST.
if [[ -S "/var/run/docker.sock" ]]; then
    export DOCKER_HOST="${DOCKER_HOST:-unix:///var/run/docker.sock}"
    if command -v docker >/dev/null 2>&1; then
        if ! docker buildx inspect ns8-builder >/dev/null 2>&1; then
            docker buildx create --name ns8-builder --driver docker --use >/dev/null 2>&1 || true
        else
            docker buildx use ns8-builder >/dev/null 2>&1 || true
        fi
    fi
fi

cleanup() {
    echo "Received shutdown signal; forwarding to GitHub Actions runner..." >&2
    if [[ -n "${RUNNER_PID:-}" ]]; then
        kill -TERM "${RUNNER_PID}" 2>/dev/null || true
        wait "${RUNNER_PID}" 2>/dev/null || true
    fi
}
trap cleanup SIGTERM SIGINT

cd /home/runner

# Keep the single-use JIT config in a shell variable, clear the exported
# environment variable, and pass it to the runner. The runner is ephemeral:
# it registers in memory, executes one job, then exits and is destroyed with
# the container.
jit_config="${ENCODED_JIT_CONFIG}"
unset ENCODED_JIT_CONFIG

./run.sh --jitconfig "${jit_config}" &
RUNNER_PID=$!
unset jit_config

set +e
wait "${RUNNER_PID}"
EXIT_CODE=$?
set -e
echo "Ephemeral runner exited with code ${EXIT_CODE}."
exit "${EXIT_CODE}"
