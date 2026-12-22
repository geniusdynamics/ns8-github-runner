# Architecture

`ns8-github-runner` is an agent-only NS8 module with one workload container per
instance. There is no Traefik route, no exposed TCP/UDP port, and no
authorization to call another module's actions.

## Components

```
                     GitHub REST API
                           ^
                           | HTTPS (PAT or GitHub App JWT)
                           |
  NS8 module user (github-runnerN)
  ├── systemd --user
  │   ├── github-runner.service
  │   │   └── run-runner.py   supervisor, one cycle per job:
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
      ├── runner-cache         tool cache (not backed up)
      └── runner-buildcache    BuildKit cache (not backed up)
```

The module image contains `imageroot/` (actions, host scripts, systemd units,
hooks) and the compiled Vue UI. Its `org.nethserver.images` label points to
`github-runner-app`, the workload image, so NS8 pulls both automatically.

## Supervisor

`github-runner.service` is a `Type=notify` unit whose main process,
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

An idle runner is checked on GitHub every ten minutes and replaced when GitHub
reports it offline or missing twice in a row. The unit has a watchdog, so
systemd restarts a supervisor that hangs.

On stop, SIGTERM reaches the supervisor only (`KillMode=mixed`). It stops the
container, which lets the runner cancel its job, and removes the registration
with the credentials it was created with, even if the settings have changed.

The app image must contain `/home/runner/_work`, owned by the runner. It is the
parent of the `runner-cache` mount point: Podman creates a missing parent owned
by root, and then the runner comes online but fails every job.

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
- `bin/start-runner`: enables and restarts the unit of a configured instance,
  without waiting for it. It is the `80start_services` step of every action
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

- `/home/runner/_work/_tool` -> `runner-cache`.
- `/home/runner/.buildx-cache` -> `runner-buildcache`.
- `get-configuration` measures both with `podman unshare du -sm` so files
  owned by mapped sub-UIDs are counted correctly.
- `clear-cache` wipes the volumes through `podman unshare` and prunes dangling
  images of the module user's rootless storage. The module app image and tagged
  base images are preserved for fast restarts.
