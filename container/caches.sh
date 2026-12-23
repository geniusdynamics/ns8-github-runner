# shellcheck shell=bash
#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Persistent dependency caches and extra packages of the runner container.
# Sourced by entrypoint.sh.
#
# DEPCACHE_DIR is the volume runner-depcache, shared by all slots of the
# instance. Two jobs can therefore use it at the same time, so:
# - a tool gets one shared directory only when it locks or writes atomically
#   inside its cache directory (npm, pnpm, pip, uv, Go, Playwright, Corepack);
# - every other tool gets a directory per slot. Cargo, for example, keeps its
#   lock outside the registry it protects, and Gradle talks to the lock owner
#   over the loopback of its own container.

DEPCACHE_DIR="${DEPCACHE_DIR:-/home/runner/.depcache}"

# Download directories that have no setting of their own, as PATH_IN_HOME:NAME
# in the slot directory. Only these: their parents hold settings and
# credentials that workflows write, and those must not survive the job.
CACHE_LINKS=(
    .cache/yarn:yarn
    .yarn/berry:yarn-berry
    .m2/repository:maven
    .gradle/caches:gradle/caches
    .gradle/wrapper:gradle/wrapper
    .cargo/registry:cargo/registry
    .cargo/git:cargo/git
    .cache/node-gyp:node-gyp
    .cache/electron:electron
    .cache/electron-builder:electron-builder
)

# A job holds a shared lock on this file while it runs (job-started.sh).
# Removing cached files needs the exclusive lock.
depcache_lock_file() {
    local lock="${DEPCACHE_DIR}/.lock"
    [[ -e "${lock}" ]] || : >> "${lock}" 2>/dev/null || true
    printf '%s\n' "${lock}"
}

# Put a tool directory of HOME into the cache. The container is new, so there
# is nothing to move aside.
link_cache() { # link_cache PATH_IN_HOME CACHE_DIR
    local path="$1" target="$2"
    mkdir -p "${target}" "$(dirname "${path}")" || return 0
    if [[ -d "${path}" && ! -L "${path}" ]]; then
        rmdir "${path}" 2>/dev/null || return 0
    fi
    ln -sfn "${target}" "${path}"
}

# Point the usual package managers at the cache. Jobs inherit the environment
# of the runner, so no workflow has to change.
setup_dependency_caches() {
    [[ "${DEPENDENCY_CACHE:-true}" == "false" ]] && return 0
    local shared="${DEPCACHE_DIR}" slot="${DEPCACHE_DIR}/slot-${RUNNER_SLOT:-1}"
    mkdir -p "${shared}" "${slot}" || {
        echo "WARNING: the dependency cache is not writable: jobs run without it" >&2
        return 0
    }

    export npm_config_cache="${shared}/npm"
    export PIP_CACHE_DIR="${shared}/pip"
    export UV_CACHE_DIR="${shared}/uv"
    # The cache and the workspace are different file systems
    export UV_LINK_MODE=copy
    export GOMODCACHE="${shared}/go/mod"
    export GOCACHE="${shared}/go/build"
    export COREPACK_HOME="${shared}/corepack"
    export PLAYWRIGHT_BROWSERS_PATH="${shared}/ms-playwright"
    # Playwright removes browsers that no installed package refers to. The
    # workspaces are gone after each job, so it would remove the browsers of
    # other projects, also while another slot uses them.
    export PLAYWRIGHT_SKIP_BROWSER_GC=1
    # pnpm ignores the cache of another file system unless the store is set.
    # npm warns about unknown npm_config_ variables, hence the files.
    mkdir -p "${HOME}/.config/pnpm"
    printf 'store-dir=%s\n' "${shared}/pnpm-store" > "${HOME}/.config/pnpm/rc"
    printf 'storeDir: "%s"\n' "${shared}/pnpm-store" > "${HOME}/.config/pnpm/config.yaml"

    export PUPPETEER_CACHE_DIR="${slot}/puppeteer"
    export CYPRESS_CACHE_FOLDER="${slot}/cypress"
    export COMPOSER_CACHE_DIR="${slot}/composer"
    export NUGET_PACKAGES="${slot}/nuget"
    export BUN_INSTALL_CACHE_DIR="${slot}/bun"
    export DENO_DIR="${slot}/deno"
    local link
    for link in "${CACHE_LINKS[@]}"; do
        link_cache "${HOME}/${link%:*}" "${slot}/${link#*:}"
    done
}

# Recreate what the links point to. The cache can be pruned or cleared while a
# runner waits for its job, and a tool cannot create a directory through a link
# that points to nothing.
restore_cache_dirs() {
    local link path
    for link in "${CACHE_LINKS[@]}"; do
        path="${HOME}/${link%:*}"
        if [[ -L "${path}" ]]; then
            mkdir -p "$(readlink "${path}")" || echo "WARNING: cannot restore ${path}" >&2
        fi
    done
}

# The Android SDK is in the tool cache, which starts empty and can be cleared.
# Offer sdkmanager at its usual path; it downloads itself when a job needs it.
prepare_android_sdk() {
    local tools="${RUNNER_TOOL_CACHE:-/home/runner/_work/_tool}/android-sdk/cmdline-tools/latest/bin"
    if [[ ! -e "${tools}/sdkmanager" ]]; then
        mkdir -p "${tools}" \
            && ln -sf /usr/local/lib/android/bootstrap/sdkmanager "${tools}/sdkmanager" \
            || echo "WARNING: cannot prepare the Android SDK directory" >&2
    fi
}

# Remove whole tool directories, largest first, until the cache fits in
# DEP_CACHE_MAX_GB (0: never). Removing single files would leave the indexes of
# the tools pointing at nothing. Root in the container is needed for the
# read-only Go modules and for files that jobs created with sudo.
prune_dependency_cache() (
    local max_gb="${DEP_CACHE_MAX_GB:-30}" max_kb total_kb kb dir entry
    local -a units=()
    [[ "${max_gb}" =~ ^[0-9]+$ ]] && (( max_gb > 0 )) || return 0
    max_kb=$(( max_gb * 1024 * 1024 ))

    exec 9< "$(depcache_lock_file)" || return 0
    # A job is running in one of the slots: leave it for a later start
    flock -n -x 9 || return 0

    total_kb="$(sudo -n du -sk "${DEPCACHE_DIR}" 2>/dev/null | cut -f1)"
    total_kb="${total_kb:-0}"
    (( total_kb > max_kb )) || return 0
    echo "Pruning the dependency cache (${total_kb} KB, limit ${max_gb} GB)..."

    shopt -s nullglob dotglob
    for entry in "${DEPCACHE_DIR}"/*; do
        [[ -d "${entry}" ]] || continue
        if [[ "${entry##*/}" == slot-* ]]; then
            for dir in "${entry}"/*; do units+=("${dir}"); done
        else
            units+=("${entry}")
        fi
    done
    (( ${#units[@]} )) || return 0

    while read -r kb dir; do
        (( total_kb > max_kb )) || break
        echo "Removing ${dir} (${kb} KB)"
        sudo -n rm -rf -- "${dir}" && total_kb=$(( total_kb - kb ))
    done < <(sudo -n du -sk "${units[@]}" 2>/dev/null | sort -rn)
)

# Debian packages that the administrator wants in every job. The module
# validates the names; they are checked again because they reach a root shell.
install_extra_packages() {
    local -a packages=()
    local package names
    read -r -a packages <<< "${EXTRA_PACKAGES:-}"
    (( ${#packages[@]} )) || return 0

    for package in "${packages[@]}"; do
        if [[ ! "${package}" =~ ^[a-z0-9][a-z0-9+.-]{0,62}[a-z0-9+]$ ]]; then
            echo "ERROR: invalid extra package name: ${package}" >&2
            return 1
        fi
    done
    echo "Installing extra packages: ${packages[*]}"
    sudo -n apt-get -q update || return 1
    for package in "${packages[@]}"; do
        # apt-get reads an unknown name with dots as a regular expression
        # No pipe into grep: it stops at the first match, and with pipefail the
        # SIGPIPE of apt-cache would reject a package that exists
        names="$(apt-cache pkgnames "${package}")" || return 1
        if ! grep -qxF -- "${package}" <<< "${names}"; then
            echo "ERROR: unknown extra package: ${package}" >&2
            return 1
        fi
    done
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends \
        -o DPkg::Use-Pty=0 -- "${packages[@]}"
}
