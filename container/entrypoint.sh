#!/usr/bin/env bash
#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Entrypoint of the ephemeral GitHub Actions runner container.
# Validates ENCODED_JIT_CONFIG, prepares the persistent cache directories,
# prunes the BuildKit cache if over CACHE_MAX_GB, wires docker -> rootless
# Podman socket when present, and runs ./run.sh --jitconfig until one job
# finishes. The supervisor (run-runner.py) then starts a new container.

set -euo pipefail

if [[ -z "${ENCODED_JIT_CONFIG:-}" ]]; then
    echo "ERROR: ENCODED_JIT_CONFIG is missing. The supervisor must register the runner before it starts the container." >&2
    exit 1
fi

if [[ ! -w /home/runner/_work ]]; then
    echo "ERROR: the work directory /home/runner/_work is not writable by $(id -un)." >&2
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

# The Android SDK is in the tool cache, which starts empty and can be cleared.
# Offer sdkmanager at its usual path; it downloads itself when a job needs it.
ANDROID_TOOLS=/home/runner/_work/_tool/android-sdk/cmdline-tools/latest/bin
if [[ ! -e "${ANDROID_TOOLS}/sdkmanager" ]]; then
    mkdir -p "${ANDROID_TOOLS}" \
        && ln -sf /usr/local/lib/android/bootstrap/sdkmanager "${ANDROID_TOOLS}/sdkmanager" \
        || echo "WARNING: cannot prepare the Android SDK directory" >&2
fi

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
# socket as /var/run/docker.sock and sets DOCKER_HOST. Podman has no built-in
# BuildKit, so image builds need a builder container. It stays up between jobs
# and keeps its layer cache; default-load makes "docker build" store the image
# like it does with Docker.
if [[ -S "/var/run/docker.sock" ]]; then
    export DOCKER_HOST="${DOCKER_HOST:-unix:///var/run/docker.sock}"
    if docker buildx create --name ns8-builder --driver docker-container \
        --driver-opt default-load=true >/dev/null; then
        export BUILDX_BUILDER=ns8-builder
    else
        echo "WARNING: cannot prepare the image builder; docker build may fail" >&2
    fi
fi

cd /home/runner

# Keep the single-use JIT config out of the environment of the job.
jit_config="${ENCODED_JIT_CONFIG}"
unset ENCODED_JIT_CONFIG

# exec, not a background job: bash starts background jobs with SIGINT ignored,
# and SIGINT is how run.sh stops the runner. It would then sit there until it
# is killed, without cancelling its job.
exec ./run.sh --jitconfig "${jit_config}"
