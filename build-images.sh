#!/bin/bash

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

# Two images:
# - github-runner-app: GitHub Actions runner workload image (container/),
#   published and referenced by org.nethserver.images;
# - github-runner: the NS8 module image (imageroot + built Vue UI).

set -e

images=()
repobase="${REPOBASE:-ghcr.io/geniusdynamics}"
reponame="github-runner"
# renovate: datasource=npm packageName=corepack
corepack_version=0.36.0

echo "Building the runner application image..."
buildah build --layers --force-rm --tag "${repobase}/${reponame}-app" container
images+=("${repobase}/${reponame}-app")

container=$(buildah from scratch)
trap 'buildah rm "${container}" >/dev/null 2>&1 || true' EXIT

# Reuse existing nodebuilder-github-runner container, to speed up builds
if ! buildah containers --format "{{.ContainerName}}" | grep -q nodebuilder-github-runner; then
    echo "Pulling NodeJS runtime..."
    buildah from --name nodebuilder-github-runner -v "${PWD}:/usr/src:Z" docker.io/library/node:26.13.1-slim
    buildah run nodebuilder-github-runner sh -c "npm install -g corepack@${corepack_version} && corepack enable"
fi

echo "Build static UI files with node..."
buildah run \
    --workingdir=/usr/src/ui \
    --env="NODE_OPTIONS=--openssl-legacy-provider" \
    nodebuilder-github-runner \
    sh -c "yarn install && yarn build"

# Add imageroot directory (actions, bin, pypkg, systemd units, hooks) to the image
# Normalize executable bits and keep local bytecode out of the module image.
find imageroot -name "__pycache__" -type d -exec rm -rf {} +
find imageroot -name "*.pyc" -delete
find imageroot -type f -exec sed -i 's/\r$//' {} +
shopt -s nullglob
chmod +x imageroot/actions/*/[0-9]* imageroot/actions/*/*.sh imageroot/bin/* imageroot/update-module.d/*

buildah add "${container}" imageroot /imageroot
buildah add "${container}" ui/dist /ui

# Configure NS8 labels. The module is agent-only + one workload container:
# no exposed TCP ports, no Traefik route, and no org.nethserver.authorizations
# because it does not call actions of other modules.
buildah config --entrypoint=/ \
    --label="org.nethserver.rootfull=0" \
    --label="org.nethserver.min-core=3.20.1" \
    --label="org.nethserver.volumes=runner-cache runner-buildcache runner-depcache" \
    --label="org.nethserver.images=${repobase}/${reponame}-app:${IMAGETAG:-latest}" \
    "${container}"

buildah commit "${container}" "${repobase}/${reponame}"
images+=("${repobase}/${reponame}")

if [[ -n "${CI}" ]]; then
    printf "images=%s\n" "${images[*],,}" >> "${GITHUB_OUTPUT}"
else
    printf "Publish the images with:\n\n"
    for image in "${images[@],,}"; do
        printf "  buildah push %s docker://%s:%s\n" "${image}" "${image}" "${IMAGETAG:-latest}"
    done
    printf "\n"
fi
