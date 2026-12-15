# ns8-github-runner

Ephemeral, rootless **GitHub Actions runner** for [NethServer 8](https://github.com/NethServer/ns8-core).

Each NS8 module instance runs under its own Linux user with its own rootless Podman storage and its own
runner. Multiple instances can be installed on the same node or spread over worker nodes to run jobs in parallel.

## Features

- **One job per container, JIT registration**: before every start a single-use
  `encoded_jit_config` is minted through the GitHub REST API. The runner starts with
  `./run.sh --jitconfig`, executes exactly one job, exits, and the container filesystem is
  destroyed. systemd immediately starts a fresh container with a new token.
- **Rootless isolation**: no Docker daemon, no root, no privileged container; one dedicated
  module user per runner instance.
- **Dual authentication**: fine-grained personal access token or GitHub App installation.
- **Multi-instance and multi-node**: install or clone the module to add parallel runners.
- **Optional rootless Podman socket**: expose the module user's `podman.sock` as
  `/var/run/docker.sock` so workflows can use the Docker CLI and BuildKit for image builds.
  Off by default; see the security section before enabling it.
- **Persistent local caches**: the tool cache and BuildKit layer cache survive ephemeral
  containers, are excluded from NS8 backups, and are visible (and purgeable) from the UI.
- **Per-instance resource limits**: CPU, memory, `/dev/shm` size and BuildKit cache size.
- **No exposed ports**: the runner only makes outbound HTTPS connections. Traefik, firewall
  openings and certificates are not needed.
- **Secrets never reach Redis**: the PAT / GitHub App key live only in a 0600 file; the UI receives
  boolean `*_set` flags and never the secret values.

## Requirements

- NethServer 8 core **3.20.1 or newer**.
- `amd64` or `arm64`.
- Outbound HTTPS to `github.com`, `api.github.com` (or your GitHub Enterprise Server), and to
  the container registries used by your workflows.
- A **dedicated worker node** is strongly recommended for CI runners. Never attach this runner to
  a public repository: workflow code from forks can execute on the node.

The runner application is pinned in the module image (`actions/runner` **2.339.0**,
Ubuntu 24.04 base, Docker CLI 29.x + Buildx). The module image declares the app image in
`org.nethserver.images`, so NS8 pulls it automatically on install and update.

## Install

From the NS8 Software Center search for **GitHub Runner**, click **Install** and select the target
node. Repeat **Install** (or clone an existing instance) to add parallel runners.

From the CLI:

```bash
add-module ghcr.io/geniusdynamics/github-runner:latest 1
```

The command prints the instance name, for example `github-runner1`.

## GitHub authentication and minimum permissions

The module talks to the GitHub REST API to mint a JIT configuration before every job. Use either a
fine-grained personal access token or a GitHub App. Use a **dedicated token or App** for the runner,
not a personal admin token.

### Option A: Fine-grained personal access token (PAT)

Create a fine-grained PAT in GitHub **Settings → Developer settings → Personal access tokens →
Fine-grained tokens**.

The required permissions depend on the runner target:

| Runner target | Required permission |
| :--- | :--- |
| **Repository runner** (`https://github.com/owner/repo`) | **Administration: Read & Write** (repository permission) |
| **Organization runner** (`https://github.com/org`) | **Self-hosted runners: Read & Write** (organization permission) |

Select only the repositories/organization that need the runner, then copy the token
(`github_pat_...`). Classic PATs are not recommended; their broader scopes grant more access than
the runner needs.

### Option B: GitHub App (recommended for organizations)

Create a GitHub App (organization or personal account) with the organization permission
**Self-hosted runners: Read & Write**, install it on the organization/account that owns the target
repositories, and generate a private key.

You need:

- **App ID** (numeric, on the App settings page),
- **Installation ID** (numeric, from the installation URL or
  `GET /app/installations`),
- **Private key** in PEM format (`-----BEGIN ... PRIVATE KEY-----`).

The module stores the private key Base64-encoded inside `state/passwords.env` (mode 0600) so it can
be passed safely through NS8 state files. It uses the host `openssl` command to sign the short-lived
App JWT; no extra Python packages are required.

The GitHub App permission required by this module is **Self-hosted runners: Read & Write**. The App
must be installed on the organization/account with access to the repositories whose workflows will
use the runner. Fine-grained PATs use **Administration: Read & Write** for repository runners or
**Self-hosted runners: Read & Write** for organization runners, as documented above.

## Configure

### From the NS8 UI

Open the instance **Settings** and fill in:

- **Repository or organization URL**: `https://github.com/owner/repo` for a repository runner, or
  `https://github.com/org` for an organization runner. GitHub Enterprise Server URLs are accepted.
- **Authentication**: PAT or GitHub App, then the corresponding secret fields. A secret already
  saved is kept when its field is left blank.
- **Runner labels**: comma-separated custom labels. `self-hosted` is added automatically. The default
  is `self-hosted,linux,x64,ns8`, so a workflow can use
  `runs-on: [self-hosted, linux, ns8]`.
- **Runner name** (optional): base name; a unique suffix is appended for every ephemeral job.
- **Resource limits**, **runner group ID**, **BuildKit cache size** and optional **Podman socket**
  under **Resource limits and advanced options**.

The Save action writes the settings and restarts the runner. A GitHub API error (wrong token,
missing permission, unreachable server) does not roll back the saved settings: it is shown in the
Settings page and stored in `state/last-error`; fix the credentials and save again.

### From the CLI

PAT with a repository target:

```bash
api-cli run module/github-runner1/configure-module --data '{
  "github_url": "https://github.com/geniusdynamics/ns8-github-runner",
  "auth_mode": "pat",
  "github_pat": "github_pat_...",
  "runner_labels": "self-hosted,linux,x64,ns8",
  "expose_podman_socket": false,
  "job_cpu_limit": "2",
  "job_memory_limit": "4g",
  "shm_size_mb": 512,
  "cache_max_gb": 15
}'
```

GitHub App with an organization target:

```bash
PEM_CONTENT=$(cat /path/to/private-key.pem)
api-cli run module/github-runner1/configure-module --data "$(jq -n \
  --arg url "https://github.com/my-org" \
  --arg app_id "123456" \
  --arg inst_id "78901234" \
  --arg pem "$PEM_CONTENT" \
  '{
    github_url: $url,
    auth_mode: "app",
    github_app_id: $app_id,
    github_app_installation_id: $inst_id,
    github_app_private_key: $pem,
    runner_labels: "self-hosted,linux,x64,ns8",
    expose_podman_socket: false,
    job_cpu_limit: "4",
    job_memory_limit: "8g"
  }')"
```

Read back the non-secret configuration, live service state and cache usage:

```bash
api-cli run module/github-runner1/get-configuration --data '{}'
```

Secret values are never returned. The PAT and private key are reported only as
`has_pat` / `has_private_key`.

## Use in a workflow

The default labels are `self-hosted,linux,x64,ns8`:

```yaml
name: Build on NS8
on:
  push:
    branches: [main]

jobs:
  build:
    runs-on: [self-hosted, linux, ns8]
    steps:
      - uses: actions/checkout@v4
      - run: make test
```

To use the per-instance rootless Podman socket and the persistent BuildKit cache, enable
**Expose rootless Podman socket to jobs**, then use the Docker CLI from a shell step. The cache
directory `/home/runner/.buildx-cache` is persistent and is excluded from NS8 backups:

```yaml
      - name: Build and push an image
        run: |
          echo "${{ secrets.REGISTRY_TOKEN }}" | \
            docker login ghcr.io -u "${{ github.actor }}" --password-stdin
          docker buildx build \
            --cache-from type=local,src=/home/runner/.buildx-cache \
            --cache-to type=local,dest=/home/runner/.buildx-cache-new,mode=max \
            -t ghcr.io/${{ github.repository }}:latest --push .
          rm -rf /home/runner/.buildx-cache
          mv /home/runner/.buildx-cache-new /home/runner/.buildx-cache
```

`docker pull`, `docker build`, `docker buildx build` and `docker push` talk to the module user's
rootless Podman daemon. GitHub **container actions** (`uses: docker://...`) and **service containers**
may not work with this setup: they bind-mount paths inside the ephemeral runner container (for
example `/home/runner/_work/...`) that the host Podman daemon cannot see. Use shell steps and image
builds for those workflows, or run the required tools directly in the runner image. The socket is
off by default.

## Ephemeral lifecycle

1. systemd starts `github-runner.service` and runs `ExecStartPre=fetch-jit-token.py`.
2. The script authenticates (PAT or GitHub App), requests a **single-use** JIT configuration for
   one runner, and writes `state/ephemeral.env` with mode 0600.
3. `run-runner.py` starts the app image with `--jitconfig`. The runner is ephemeral, accepts one
   job, and exits.
4. The container is removed (`--rm`); systemd `Restart=always` starts a new cycle with a new token.

The runner container never stores long-lived GitHub credentials. `state/ephemeral.env` is truncated
to an empty 0600 file before each GitHub request, so a failed start cannot reuse an old token.

### State files and backups

| Path | Contents | Backup |
| :--- | :--- | :--- |
| `state/environment` | non-secret settings (URL, labels, limits, App ID) | always included by NS8 core |
| `state/passwords.env` | PAT or Base64 GitHub App private key (0600) | included via `state-include.conf` |
| `state/ephemeral.env` | single-use JIT config (0600) | **not included** (transient) |
| `state/last-error`, `state/jit-status.json` | last error / last token metadata | **not included** (transient) |
| `runner-cache` volume | tool cache (`/home/runner/_work/_tool`) | **not included** (cache) |
| `runner-buildcache` volume | BuildKit cache (`/home/runner/.buildx-cache`) | **not included** (cache) |

**Clone/restore race protection:** `state/ephemeral.env` must exist before Podman reads
`--env-file=%S/state/ephemeral.env`. `ExecStartPre` writes it immediately before `ExecStart`, but a
clone (`clone-module`) or restore (`restore-module`) can start the unit while the state directory is
being assembled. The module therefore creates `state/` and an empty `state/ephemeral.env` with mode
0600 in `create-module`, `configure-module`, the clone and restore hooks, and again in the unit's
first `ExecStartPre`. Podman never sees a missing env-file, even if the very first start happens
during cloning or restoration.

## Cache management

The Settings page shows the current tool cache and BuildKit cache size (live `podman unshare du`
inside the module user namespace). The cache limit can be changed under advanced options; when the
BuildKit cache exceeds it, the container entrypoint prunes it before a new job.

Purge both cache volumes and dangling container images of this module user:

```bash
api-cli run module/github-runner1/clear-cache --data '{}'
```

The same action is available from the **Clear cache** button. Run it while no CI job is active.
The volumes themselves are preserved; their contents and dangling images are removed. Tagged
base images and the runner app image stay cached for fast restarts.

## Security

- **Never attach a self-hosted runner to a public repository.** Workflow code from forks and
  pull requests can execute arbitrary commands. Ephemeral containers limit persistence, not the
  trust you place in the repository's workflows.
- Prefer a **dedicated worker node** with no other sensitive services.
- **Podman socket exposure is a trust boundary.** With `expose_podman_socket=true`, a workflow can
  control the module user's rootless Podman daemon. That daemon can bind-mount the module state
  directory, including `state/passwords.env` and the GitHub credential. Enable it only for private
  repositories whose workflow changes are reviewed. Keep it disabled for shell-only CI.
- The runner is unprivileged and rootless. Do not add privileged containers or host mounts to the
  app image.
- Secrets are stored only in 0600 files, never in Redis or `state/environment`. The UI receives only
  boolean flags. `state/passwords.env` is included in NS8 backups; protect the backup repository.
- The GitHub JIT token is single-use and short-lived. It exists only in the runner container's
  memory/arguments for the duration of one job.
- Use resource limits (`job_cpu_limit`, `job_memory_limit`, `shm_size_mb`) to reduce the impact of
  a runaway build; they are not a security boundary.

## Operations

```bash
# service state
runagent -m github-runner1 systemctl --user status github-runner.service

# logs (JIT registration, container output, errors)
journalctl --user -u github-runner.service -f

# last recorded error
runagent -m github-runner1 cat last-error

# clear caches
api-cli run module/github-runner1/clear-cache --data '{}'

# remove the instance
remove-module --no-preserve github-runner1
```

A runner keeps retrying with `RestartSec=10` if GitHub is temporarily unreachable. Fix incorrect
credentials in Settings and save; the unit is restarted with the new settings.

## Development and testing

Python unit tests cover URL/credential validation, secret preservation, JIT PAT/App flows against a
mock GitHub API, file permissions, and the Podman argument builder:

```bash
python3 -m unittest discover -s tests/unit -v
```

The QEMU CI suite installs the module, checks defaults and validation, verifies secrets and cache
files are 0600, exercises `configure-module` without live GitHub credentials, runs the JIT fetcher
against a local mock API for both PAT and App modes, tests cache clearing, and removes the module:

```bash
robot --dryrun --output NONE --report NONE --log NONE tests/*.robot
```

Publish both images with `build-images.sh` (the `github-runner-app` workload image and the
`github-runner` module metadata image). CI publishes branch/tag images and runs Trivy scans.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).

The GitHub Actions runner is distributed by GitHub under its own license; this module downloads and
packages the official runner release in the workload image.
