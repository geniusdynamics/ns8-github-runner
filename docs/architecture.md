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
  │   │   ├── ExecStartPre  fetch-jit-token.py  -> state/ephemeral.env (0600)
  │   │   └── ExecStart     run-runner.py       -> podman run --jitconfig
  │   └── podman.socket (optional, exposed only when enabled)
  ├── state/
  │   ├── environment          non-secret settings (backed up)
  │   ├── passwords.env        PAT / App key, 0600 (backed up)
  │   ├── ephemeral.env        single-use JIT config, 0600 (transient)
  │   ├── last-error           transient error text
  │   └── jit-status.json      last token metadata (transient)
  └── volumes/
      ├── runner-cache         tool cache (not backed up)
      └── runner-buildcache    BuildKit cache (not backed up)
```

The module image contains `imageroot/` (actions, host scripts, systemd units,
hooks) and the compiled Vue UI. Its `org.nethserver.images` label points to
`github-runner-app`, the workload image, so NS8 pulls both automatically.

## Ephemeral JIT cycle

1. `configure-module` stores non-secret settings in the NS8 environment and
   secrets in `state/passwords.env` (0600), creates an empty
   `state/ephemeral.env` (0600), enables `podman.socket`, and restarts the unit.
2. Every start runs `ExecStartPre=fetch-jit-token.py`. The script:
   - reads `state/environment` and `state/passwords.env`;
   - obtains a short-lived installation token for GitHub App mode, or uses the
     PAT directly;
   - calls `POST /repos/{owner}/{repo}/actions/runners/generate-jitconfig` or
     the organization equivalent;
   - atomically writes `ENCODED_JIT_CONFIG` to `state/ephemeral.env` (0600);
   - records the runner name/time in `state/jit-status.json` and clears
     `state/last-error` on success.
3. `run-runner.py` builds the `podman run` command and `exec`s podman:
   - app image from `GITHUB_RUNNER_APP_IMAGE` (set by NS8 core);
   - `--userns=keep-id:uid=1000,gid=1000` and `--user=1000`, so the container
     runner user maps to the host module user (named volumes and optional
     Podman socket are writable without root);
   - resource limits, `/dev/shm`, `--env-file=.../ephemeral.env`;
   - persistent volumes `runner-cache` and `runner-buildcache`;
   - optional rootless `podman.sock` mount plus `DOCKER_HOST`.
4. The container entrypoint validates the JIT config, prunes BuildKit cache if
   over `CACHE_MAX_GB`, configures Buildx when the socket is present, and runs
   `./run.sh --jitconfig`. The runner accepts exactly one job and exits.
5. `--rm` destroys the container, systemd `Restart=always` starts a new cycle
   with a new single-use JIT config. A job never sees the long-lived PAT/App
   private key.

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
`ephemeral.env` with mode 0600 before the unit can start, and the unit's first
`ExecStartPre` also does it. This closes the race where Podman would receive
`--env-file` pointing to a file created only after the unit starts.

## Lifecycle hooks

- `create-module/20prepare_state`: creates empty 0600 `passwords.env` and
  `ephemeral.env`.
- `configure-module/20configure`: validates/merges settings, writes secrets,
  environment, and a fresh empty `ephemeral.env`.
- `configure-module/80start_services`: enables the unit asynchronously; a
  temporary GitHub outage does not roll back the saved configuration.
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
