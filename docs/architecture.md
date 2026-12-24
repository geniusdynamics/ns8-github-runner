# Architecture

`ns8-github-runner` is an agent-only NS8 module with one workload container per
job slot (1 to 8 slots per instance). There is no Traefik route, no exposed
TCP/UDP port, and no authorization to call another module's actions.

## Components

```
                     GitHub REST API
                           ^
                           | HTTPS (PAT or GitHub App JWT)
                           |
  NS8 module user (github-runnerN)
  ├── systemd --user
  │   ├── github-runner.service (slot 1), github-runner@2..8.service
  │   │   └── run-runner.py   supervisor of one slot, one cycle per job:
  │   │                       register -> podman run --jitconfig -> clean up
  │   └── podman.socket (optional, exposed only when enabled)
  ├── state/
  │   ├── environment          non-secret settings (backed up)
  │   ├── passwords.env        PAT / App key, 0600 (backed up)
  │   ├── ephemeral.env        single-use JIT config, 0600 (transient)
  │   ├── runner-status.json   phase, current and recent jobs (transient)
  │   ├── last-error           transient error text
  │   ├── jit-status.json      last registration (transient)
  │   └── github-app-setup.json  pending App creation, 0600 (transient)
  └── volumes/
      ├── runner-cache[-N]     tool cache, one per slot (not backed up)
      ├── runner-buildcache[-N] build cache, one per slot (not backed up):
      │                        BuildKit export, nested podman/buildah
      │                        storage (containers), Buildah cache (tmp)
      ├── runner-buildcache-recovery[-N] fallback build cache (not backed up)
      └── runner-depcache      dependency caches, all slots (not backed up)
```

The module image contains `imageroot/` (actions, host scripts, systemd units,
hooks) and the compiled Vue UI. Its `org.nethserver.images` label points to
`github-runner-app`, the workload image, so NS8 pulls both automatically.

## Job slots

`RUNNER_SLOTS` sets how many jobs the instance runs at once. Slot 1 keeps the
unit `github-runner.service`, the container `github-runner` and the state file
names it had before there were slots, so an existing instance upgrades without
migration. Slot `N` above 1 is the template instance `github-runner@N.service`
with the container `github-runner-N`, state files with the suffix `-N` and the
volumes `runner-cache-N` and `runner-buildcache-N`. The slot units have no
dependency on each other: one that fails must not cancel the jobs of the rest.
`bin/start-runner` enables and restarts the units of the configured slots and
stops and disables the ones above.

Only slot 1's volumes and `runner-depcache` are declared in
`org.nethserver.volumes`, so only they can be placed on an additional disk.

## Supervisor

Each slot unit is a `Type=notify` unit whose main process,
`bin/run-runner.py`, lives across jobs. It replaces a unit that ran one
container per start, which could not tell a working runner from a broken one:
`run.sh` exits with code 0 also after a fatal error, so systemd restarted it
forever and reported success.

Each cycle:

1. `github_runner_api.mint_jit_config` authenticates and registers a
   single-use runner. A PAT is used directly. For a GitHub App the
   installation is looked up on the target, unless an ID is set, and a
   short-lived installation token is requested.
2. `podman run` starts the app image:
   - `--userns=keep-id:uid=1000,gid=1000` and `--user=1000` map the runner user
     to the module user;
   - CPU and memory limits, only if systemd delegates the cgroup controller to
     the module user, because Podman refuses to start otherwise;
   - volumes `runner-cache` and `runner-buildcache` with a shared SELinux label
     (`:z`): `get-configuration` and `clear-cache` mount them too, and a private
     label would lock a running job out;
   - an unnamed volume for the storage of `buildah` and `podman` inside the job,
     removed with the container;
   - on SELinux nodes the type `container_engine_t`, made for containers that
     run other containers;
   - optional rootless `podman.sock` mount plus `DOCKER_HOST`.
3. The supervisor parses the console of the runner, the only reliable source,
   and writes `state/runner-status.json`. The phases are `starting`,
   `connecting`, `waiting_app`, `idle`, `busy`, `updating`, `reconnecting`,
   `error` and `stopped`.
4. After a job the next cycle starts at once. After a failure the runner is
   removed from GitHub, the last console lines become the error message, and the
   pause doubles from 10 seconds to 5 minutes.

The runner container is started with `--network=pasta:--mtu,1500` when the node
has pasta, else `--network=slirp4netns:mtu=1500`, and with
`--sysctl=net.ipv4.tcp_mtu_probing=1`. Podman's rootless default MTU is 65520
bytes, which made long downloads stall on nodes whose links are 1500. The
image's `containers.conf` sets `[containers] netns = host` for nested Podman,
so nested builds and containers share the job network namespace and inherit
the MTU and sysctl. `XDG_RUNTIME_DIR` is set to `/home/runner/.run/user/<uid>`
(mode 0700) in the container before `run.sh`; it was missing, and
`podman --runroot "$XDG_RUNTIME_DIR/..."` failed.

An idle runner is checked on GitHub every ten minutes and replaced when GitHub
reports it offline or missing twice in a row. The unit has a watchdog, so
systemd restarts a supervisor that hangs.

On stop, SIGTERM reaches the supervisor only (`KillMode=mixed`). It stops the
container, which lets the runner cancel its job, and removes the registration
with the credentials it was created with, even if the settings have changed.

The app image must contain `/home/runner/_work`, owned by the runner. It is the
parent of the `runner-cache` mount point: Podman creates a missing parent owned
by root, and then the runner comes online but fails every job. The same holds
for the parents and mount points of the dependency cache binds.

## GitHub App creation

The GitHub App manifest flow needs a page that GitHub can send the browser to.
It is `github-app-callback.html`, a static file of the module UI, so the node
needs no public address and no extra route:

1. `prepare-github-app` returns the form with the App manifest, and saves a
   random state value and the target in `state/github-app-setup.json`.
2. The browser posts the form to GitHub in a new tab. After the confirmation,
   GitHub redirects it to the callback page with a one-time code.
3. The callback page hands code and state to the Settings page through
   `localStorage` (same origin) and removes them from the address bar.
4. `complete-github-app` verifies the state (single use, one hour), exchanges
   the code for the App ID and private key, saves them and starts the runner.
5. The runner is in phase `waiting_app` until the App is installed. The
   supervisor retries every 15 seconds.

## State and backup model

`state/environment` is always included by NS8 core. `state/passwords.env` is
listed in `imageroot/etc/state-include.conf`. `state/ephemeral.env`,
`last-error` and `jit-status.json` are deliberately not listed, so a backup
never contains a JIT token. The cache volumes are also not listed, keeping
backups small.

Core restore excludes `state/environment` from the snapshot because the new
module identity is generated during `add-module`. `restore-module/06copyenv`
copies the module's own non-secret keys from the restore request; the secrets
file comes from the backup. Clone and restore hooks recreate an empty
`ephemeral.env` with mode 0600 and drop `runner-status.json`: it names the runner registered by
the source instance, which the copy must not remove.

## Lifecycle hooks

- `create-module/20prepare_state`: creates empty 0600 `passwords.env` and
  `ephemeral.env`.
- `configure-module/20configure`: validates/merges settings, writes secrets,
  environment, and a fresh empty `ephemeral.env`.
- `bin/start-runner`: enables and restarts the slot units of a configured
  instance, without waiting for them. It is the `80start_services` step of every action
  below; a GitHub outage does not roll back the saved configuration.
- `get-runner-status`: what the UI polls; reads local state only.
- `check-connection`: verifies credentials, permissions and target on GitHub.
- `restart-runner`: skips the pause after a failure.
- `clone-module/50prepare_state`, `clone-module/80start_services`: discard the
  source JIT token, repair permissions, and start a configured clone.
- `restore-module/06copyenv`, `50prepare_state`, `80start_services`: restore
  the non-secret settings, recreate `ephemeral.env`, and start the unit.
- `update-module.d/20restart`: refresh permissions and restart configured
  instances on module upgrade.
- `destroy-module/20destroy`: stop and disable the unit, remove transient
  token/status files.

## Cache model

- `/home/runner/_work/_tool` -> `runner-cache[-N]`, one per slot: the
  `setup-*` actions replace a tool directory without any lock.
- `/home/runner/.buildx-cache` -> `runner-buildcache[-N]`, one per slot: a
  local BuildKit cache export is not safe for two writers.
  - `containers/` of the volume is bind-mounted at
    `/home/runner/.local/share/containers`: the nested Podman/Buildah store
    (images, layers, Buildah cache storage) persists across jobs of the slot
    instead of living in the container overlay. `prepare_buildcache()` creates
    it before each start. Before a job the entrypoint removes containers and
    networks left by earlier jobs (`buildah rm --all`, `podman container prune
    -f`, `podman network prune -f`) and keeps images and layers; the
    `containers` directory is kept and emptied when the volume is pruned or
    cleared, because a waiting container has it mounted.
  - `tmp/` is `TMPDIR` of the job. Buildah's `--mount=type=cache` directories
    live in `$TMPDIR/buildah-cache-<uid>/` and therefore persist. The
    entrypoint removes other temporary files of earlier jobs. On first use
    `ns8-runner-prepare-build` copies `~/.npm` into
    `.../buildah-cache-<uid>/root/.npm` only when that directory is absent or
    empty; a populated Buildah cache is never overwritten (overwriting it
    made npm fail with EMFILE).
  - When the volume exceeds `cache_max_gb`, the entrypoint empties the BuildKit
    export, `containers/` and `tmp/` contents, keeping those directories.
    `clear-cache` does the same for the build cache volumes of all slots.
  - `prepare_buildcache_volume(slot)` in `github_runner_conf.py` prepares the
    canonical volume before each container start. A healthy volume is only
    inspected and its `containers/` directory is ensured, as before. On a
    permission or missing-directory error, it tries in order: fixing owner and
    mode as root of the module user's user namespace with `podman unshare`;
    the same through a one-shot root-in-userns container of the app image
    (which can also relabel); removing and recreating the canonical volume;
    and finally using the recovery volume `runner-buildcache-recovery[-N]` for
    that slot. The recovery volume is selected in `build_podman_args` for both
    the `~/.buildx-cache` mount and the `containers/` bind source,
    `cache_volumes()` lists it, `cache_kind()` classifies it as build,
    `clear-cache` clears it and removes it with unused slots, and
    `state-filter-rules.rsync` excludes it from clone/move. The tool and
    dependency cache volumes are never modified. If all attempts fail, the
    error includes the volume, the failed attempts and the owner/mode facts of
    the paths involved where they are readable.
- `/home/runner/.depcache` -> `runner-depcache`, all slots.
  - The standard directories of npm, Maven, Gradle, Cargo, Yarn, node-gyp and
    Electron are real directories inside `slot-N/` of the volume, bind-mounted
    at their path under `$HOME` by the supervisor (`DEPCACHE_BINDS` in
    `github_runner_conf.py`). The supervisor inspects the volume, creates the
    directories and passes their host paths to Podman; the image contains the
    mount points and their parents owned by the runner.
  - `container/caches.sh` points pip, uv, pnpm, Go, Playwright, Corepack and
    the other per-slot tools at the volume with environment variables or
    settings files.

  A tool shares a directory between slots only when it locks or writes
  atomically inside that directory; the others get `slot-N/`. Nothing in
  `$HOME` is a symlink into the volume, so tar-based actions such as
  `actions/cache` and the cache options of `setup-java` or `setup-node`
  archive and restore real directories: their contents come from and land in
  the persistent cache of the slot, and an archive restored on another runner
  holds real files.

### The cache lock

`runner-depcache/.lock` is a `flock` that works across the containers of the
slots, because they share the kernel and the file system.

- A running job holds it **shared**: the runner calls
  `job-started.sh` (`ACTIONS_RUNNER_HOOK_JOB_STARTED`), which leaves a small
  process with the lock until the job ends.
- Pruning before a runner starts and the `clear-cache` action need it
  **exclusive** and never wait for it: with a job running they do nothing. A
  job that starts while they work waits in the hook.

An idle runner holds no lock, so maintenance is not blocked by the other slots
waiting for work. Ownership repair returns files created by a job with
`sudo -E` to the runner: the slot's own directory is repaired at every start,
also while another slot holds the shared lock, and the whole cache under the
exclusive lock when no job runs. Pruning keeps the directories inside `slot-N`
that are bind-mounted into containers (it empties them), and `clear-cache` does
the same, so a container that is already waiting for a job keeps a valid mount
point and its next job can write to the emptied cache.

`get-configuration` measures the volumes and `clear-cache` empties them from a
container of the app image as root of the user namespace, which also removes
read-only Go modules and files that jobs created with `sudo`. Both run in a
named container; when the client times out the action removes that container,
so less than one keeps deleting files or holding the lock unseen. `clear-cache`
removes the volumes of slots that are no longer configured and prunes dangling
images of the module user's rootless storage. The module app image and tagged
base images are preserved for fast restarts.

### Clone and move

`imageroot/etc/state-filter-rules.rsync` excludes the cache volumes from the
transfer done by `clone-module` and `transfer-state`, so a copied or moved
instance starts with empty caches and does not wait for gigabytes of
downloads. State files and the module's other volumes are copied as before.

## Extra packages

`EXTRA_PACKAGES` is validated by the module and again by the entrypoint, which
installs the packages with `sudo apt-get` before the runner connects. The
runner user has had passwordless `sudo` in its container all along, as on
GitHub-hosted runners, so this adds no privilege. A package that cannot be
installed stops the start, and the status shows the `apt-get` message.

## SELinux

With the Podman socket not exposed, job containers run as `container_engine_t`
at level `s0`. Containers of different slots share volumes; with the default
per-container categories, a file that one creates could not be read by another.
