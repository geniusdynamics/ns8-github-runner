#!/usr/bin/env bash
#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Entrypoint of the ephemeral GitHub Actions runner container.
# Validates ENCODED_JIT_CONFIG, prepares the persistent cache directories,
# prunes the caches that are over their limit, installs the extra packages,
# wires docker -> rootless Podman socket when present, and runs
# ./run.sh --jitconfig until one job finishes. The supervisor (run-runner.py)
# then starts a new container.

set -euo pipefail

# shellcheck source=caches.sh
source /usr/local/lib/ns8-runner/caches.sh

if [[ -z "${ENCODED_JIT_CONFIG:-}" ]]; then
    echo "ERROR: ENCODED_JIT_CONFIG is missing. The supervisor must register the runner before it starts the container." >&2
    exit 1
fi

# Keep the single-use JIT config out of the environment of everything below
# and of the job.
jit_config="${ENCODED_JIT_CONFIG}"
unset ENCODED_JIT_CONFIG

# Tools and steps expect a private runtime directory. It did not exist in
# jobs, so podman --runroot "$XDG_RUNTIME_DIR/..." expanded to /... and
# failed. The container is new, so a private directory is created each job.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/home/runner/.run/user/$(id -u)}"
mkdir -p "${XDG_RUNTIME_DIR}"
chmod 0700 "${XDG_RUNTIME_DIR}"

if [[ ! -w /home/runner/_work ]]; then
    echo "ERROR: the work directory /home/runner/_work is not writable by $(id -un)." >&2
    exit 1
fi

# Persistent cache mounts may be owned by the host module user on first
# start. With keep-id they are normally writable; fall back to chown if not.
mkdir -p /home/runner/_work/_tool /home/runner/.buildx-cache 2>/dev/null || true
for dir in /home/runner/_work/_tool /home/runner/.buildx-cache "${DEPCACHE_DIR}"; do
    if [[ -d "${dir}" && ! -w "${dir}" ]]; then
        chown -R "$(id -u):$(id -g)" "${dir}" 2>/dev/null \
            || sudo /usr/bin/chown -R "$(id -u):$(id -g)" "${dir}" 2>/dev/null \
            || echo "WARNING: ${dir} is not writable" >&2
    fi
done

prepare_android_sdk

# Prune the persistent build cache (BuildKit cache export and the nested
# Podman/Buildah images and layers) before starting a new job when it exceeds
# CACHE_MAX_GB (0 disables automatic pruning). The `containers` directory is
# bind-mounted into the container and `tmp` is TMPDIR: keep both directories
# and empty their contents, so a waiting container keeps valid mounts.
CACHE_DIR="/home/runner/.buildx-cache"
CACHE_MAX_GB="${CACHE_MAX_GB:-15}"
if [[ "${CACHE_MAX_GB}" =~ ^[0-9]+$ ]] && (( CACHE_MAX_GB > 0 )); then
    MAX_CACHE_KB=$(( CACHE_MAX_GB * 1024 * 1024 ))
    CURRENT_KB="$(du -sk "${CACHE_DIR}" 2>/dev/null | awk '{print $1}' || echo 0)"
    CURRENT_KB="${CURRENT_KB:-0}"
    if (( CURRENT_KB > MAX_CACHE_KB )); then
        echo "Pruning build cache (${CURRENT_KB} KB > ${MAX_CACHE_KB} KB, limit ${CACHE_MAX_GB} GB)..."
        find "${CACHE_DIR}" -mindepth 1 -maxdepth 1 ! -name containers ! -name tmp \
            -exec rm -rf -- {} +
        for dir in "${CACHE_DIR}/containers" "${CACHE_DIR}/tmp"; do
            if [[ -d "${dir}" ]]; then
                find "${dir}" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + \
                    || echo "WARNING: cannot empty ${dir}" >&2
            fi
        done
    fi
fi

# TMPDIR lives on the build cache volume: Buildah keeps --mount=type=cache
# directories under $TMPDIR/buildah-cache-<uid>/, so they persist for the
# next job of this slot. Clean up temporary files of earlier jobs, not the
# Buildah caches.
BUILD_TMP="${CACHE_DIR}/tmp"
mkdir -p "${BUILD_TMP}"
find "${BUILD_TMP}" -mindepth 1 -maxdepth 1 ! -name 'buildah-cache-*' \
    -exec rm -rf -- {} + || echo "WARNING: cannot clean ${BUILD_TMP}" >&2
export TMPDIR="${BUILD_TMP}"

# The nested Podman/Buildah store is persistent. Containers of finished jobs
# would keep names and locks: remove them before the new job, keep images
# and layers. (buildah has its own container list, outside podman ps.)
if [[ -d /home/runner/.local/share/containers/storage ]]; then
    buildah rm --all >/dev/null 2>&1 || true
    podman container prune -f >/dev/null 2>&1 || true
    podman network prune -f >/dev/null 2>&1 || true
fi

# Caches of the package managers, and the lock that protects them while a job
# runs. The hook is set even without caches: clear-cache relies on the lock to
# see that a job is running.
prune_dependency_cache || echo "WARNING: cannot prune the dependency cache" >&2
setup_dependency_caches
depcache_lock_file > /dev/null
export ACTIONS_RUNNER_HOOK_JOB_STARTED=/usr/local/lib/ns8-runner/job-started.sh

if ! install_extra_packages; then
    echo "ERROR: cannot install the extra packages: ${EXTRA_PACKAGES}" >&2
    exit 1
fi

# Keep the Buildah npm cache mount useful from the first image build
ns8-runner-prepare-build || echo "WARNING: cannot seed the Buildah npm cache" >&2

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

# exec, not a background job: bash starts background jobs with SIGINT ignored,
# and SIGINT is how run.sh stops the runner. It would then sit there until it
# is killed, without cancelling its job.
exec ./run.sh --jitconfig "${jit_config}"
