# shellcheck shell=bash
#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Persistent dependency caches and extra packages of the runner container.
# Sourced by entrypoint.sh.
#
# DEPCACHE_DIR is the volume runner-depcache, shared by all slots of the
# instance. Two jobs can therefore use it at the same time.
#
# The directories of package managers whose standard path under $HOME matters
# to actions/cache and setup-* actions (npm, Maven, Gradle, Cargo, Yarn,
# node-gyp, Electron) live in the slot directory of the volume and are
# bind-mounted at that path by the supervisor (see DEPCACHE_BINDS in
# github_runner_conf.py). They are real directories, not links, so an archive
# made by actions/cache holds their contents.
#
# The tools below get a shared directory only when they lock or write
# atomically inside their cache directory; every other tool gets a directory
# per slot through an environment variable.

DEPCACHE_DIR="${DEPCACHE_DIR:-/home/runner/.depcache}"

# Directories in slot-N of the volume that are bind-mounted into the
# container (DEPCACHE_BINDS in github_runner_conf.py). They must stay: a
# waiting container has them mounted, and removing the directory makes writes
# to its mount point fail with ENOENT. Only their contents may be removed.
# Keep this list the same as DEPCACHE_BINDS.
SLOT_BIND_DIRS=(
    npm maven-repository maven-wrapper gradle-caches gradle-wrapper
    cargo-registry cargo-git yarn yarn-berry node-gyp electron electron-builder
)

# A job holds a shared lock on this file while it runs (job-started.sh).
# Removing cached files needs the exclusive lock.
depcache_lock_file() {
    local lock="${DEPCACHE_DIR}/.lock"
    [[ -e "${lock}" ]] || : >> "${lock}" 2>/dev/null || true
    printf '%s\n' "${lock}"
}

# Point the package managers at the cache. Jobs inherit the environment of
# the runner, so no workflow has to change.
setup_dependency_caches() {
    [[ "${DEPENDENCY_CACHE:-true}" == "false" ]] && return 0
    local shared="${DEPCACHE_DIR}" slot="${DEPCACHE_DIR}/slot-${RUNNER_SLOT:-1}"
    mkdir -p "${shared}" "${slot}" || {
        echo "WARNING: the dependency cache is not writable: jobs run without it" >&2
        return 0
    }

    # Shared by all slots: these tools lock or write atomically inside their
    # cache directory, or only read it after downloading to a temporary file.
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

    # One directory per slot: these tools have no lock inside the cache or
    # keep settings next to it (credentials stay in the container).
    export PUPPETEER_CACHE_DIR="${slot}/puppeteer"
    export CYPRESS_CACHE_FOLDER="${slot}/cypress"
    export COMPOSER_CACHE_DIR="${slot}/composer"
    export NUGET_PACKAGES="${slot}/nuget"
    export BUN_INSTALL_CACHE_DIR="${slot}/bun"
    export DENO_DIR="${slot}/deno"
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

# Give files owned by another user back to the runner. Root in the container
# is needed for files that jobs created with sudo -E; a tool such as npm
# refuses its cache when it finds them. Do not follow links (none are created
# now, an older volume may have some) and stay on the volume's file system.
repair_cache_ownership() {
    local dir="$1" uid gid
    [[ "${DEPENDENCY_CACHE:-true}" == "false" ]] && return 0
    [[ -d "${dir}" ]] || return 0
    uid="$(id -u)"
    gid="$(id -g)"
    if ! sudo -n find "${dir}" -xdev \
        \( ! -uid "${uid}" -o ! -gid "${gid}" \) \
        -exec chown -h "${uid}:${gid}" -- {} + 2>/dev/null; then
        echo "WARNING: cannot repair the ownership of ${dir}" >&2
    fi
}

is_slot_bind_dir() { # is_slot_bind_dir /path/slot-N/name
    local path="$1" parent="${1%/*}" name bind
    name="${path##*/}"
    [[ "${parent##*/}" == slot-* ]] || return 1
    for bind in "${SLOT_BIND_DIRS[@]}"; do
        [[ "${name}" == "${bind}" ]] && return 0
    done
    return 1
}

# Remove whole tool directories, largest first, until the cache fits in
# DEP_CACHE_MAX_GB (0: never), and repair ownership. Removing single files
# would leave the indexes of the tools pointing at nothing. Root in the
# container is needed for the read-only Go modules and files created with
# sudo; those would otherwise stop npm, pnpm or pip for all later jobs.
#
# Pruning needs the exclusive lock, because a running job uses the cache.
# Repairing ownership removes nothing: it covers the whole cache under the
# lock, or only this slot's own directory when another slot holds the lock
# (that job cannot use this slot's directory).
prune_dependency_cache() (
    local max_gb="${DEP_CACHE_MAX_GB:-30}" max_kb=0 total_kb kb dir entry slot
    local -a units=()
    slot="${RUNNER_SLOT:-1}"

    exec 9< "$(depcache_lock_file)" || return 0
    if ! flock -n -x 9; then
        repair_cache_ownership "${DEPCACHE_DIR}/slot-${slot}"
        return 0
    fi
    repair_cache_ownership "${DEPCACHE_DIR}"

    [[ "${max_gb}" =~ ^[0-9]+$ ]] && (( max_gb > 0 )) || return 0
    max_kb=$(( max_gb * 1024 * 1024 ))

    total_kb="$(sudo -n du -sk -- "${DEPCACHE_DIR}" 2>/dev/null | cut -f1)"
    [[ "${total_kb}" =~ ^[0-9]+$ ]] || total_kb=0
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

    # NUL-separated records: a file name can contain a newline, and the
    # directory names come from the cache that jobs write
    while IFS=$'\t' read -r -d '' kb dir; do
        [[ "${kb}" =~ ^[0-9]+$ ]] || continue
        [[ "${dir}" == "${DEPCACHE_DIR}/"* ]] || continue
        (( total_kb > max_kb )) || break
        if is_slot_bind_dir "${dir}"; then
            # Keep the directory: a waiting container has it bind-mounted
            echo "Clearing ${dir} (${kb} KB)"
            if sudo -n find "${dir}" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +; then
                total_kb=$(( total_kb - kb ))
            fi
        else
            echo "Removing ${dir} (${kb} KB)"
            if sudo -n rm -rf -- "${dir}"; then
                total_kb=$(( total_kb - kb ))
            fi
        fi
    done < <(sudo -n du -0 -sk -- "${units[@]}" 2>/dev/null | sort -z -rn)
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
