# ns8-github-runner

Ephemeral, rootless **GitHub Actions runner** for [NethServer 8](https://github.com/NethServer/ns8-core).

Each NS8 module instance runs under its own Linux user with its own rootless Podman storage and its own
runner. Multiple instances can be installed on the same node or spread over worker nodes to run jobs in parallel.

## Features

- **One job per container, JIT registration**: before every start a single-use
  `encoded_jit_config` is minted through the GitHub REST API. The runner starts with
  `./run.sh --jitconfig`, executes exactly one job, exits, and the container filesystem is
  destroyed. A supervisor immediately starts a fresh container with a new registration.
- **One-click GitHub App**: the Settings page creates a private GitHub App with the single
  permission it needs, and saves its ID and private key. No copy and paste.
- **Live status**: the UI shows whether the runner is connected, which job it is running, the last
  jobs, and what went wrong when it is not working.
- **Rootless isolation**: no Docker daemon, no root, no privileged container; one dedicated
  module user per runner instance.
- **Dual authentication**: GitHub App or fine-grained personal access token.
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

The runner application is pinned in the module image (`actions/runner` **2.339.1**, Ubuntu 24.04
base). Jobs find the usual tools: git, git-lfs, a C/C++ toolchain, Python 3, jq, rsync, the GitHub
CLI, `buildah`, `podman` and `skopeo`, Java 17, the Android SDK manager, the Docker CLI with Buildx and
Compose, and passwordless `sudo` to install more with `apt-get`.
It is not a copy of the GitHub-hosted image: languages come from actions such as `setup-node`, whose
downloads stay in the tool cache. GitHub stops accepting old runner versions after some months, so
keep the module updated. The module image declares the app image in
`org.nethserver.images`, so NS8 pulls it automatically on install and update.

## Install

From the NS8 Software Center search for **GitHub Runner**, click **Install** and select the target
node. Repeat **Install** (or clone an existing instance) to add parallel runners.

From the CLI:

```bash
add-module ghcr.io/geniusdynamics/github-runner:latest 1
```

The command prints the instance name, for example `github-runner1`.

## GitHub authentication

The module calls the GitHub REST API to register a single-use runner before every job. The
permission it needs depends on the target, not on the kind of credential:

| Runner target | Required permission |
| :--- | :--- |
| **Repository** (`https://github.com/owner/repo`) | repository permission **Administration: Read and write** |
| **Organization** (`https://github.com/org`) | organization permission **Self-hosted runners: Read and write** |

GitHub has no account-level runners for personal accounts: use the URL of a repository.

### Option A: GitHub App (recommended)

In **Settings**, enter the repository or organization URL and click **Create the GitHub App**:

1. GitHub opens in a new tab with a private App ready to be created, with the permission above only
   and no webhook. Confirm. For a target owned by an organization you must be one of its owners.
2. Back in Settings, click **Install the App on GitHub** and choose the repository or organization.
3. The runner connects by itself in a few seconds.

GitHub sends your browser back to the cluster-admin page, not to the node: the node needs no public
address. The browser hands over a one-time code, which the module exchanges for the App ID and
private key.

To use an App you already have, open **Use a GitHub App you already have** and enter its App ID and
private key. The installation ID is optional: it is looked up on GitHub.

### Option B: Fine-grained personal access token

In **Settings**, enter the URL, choose the token option and click **Create the token on GitHub**. The
GitHub page opens with name, owner, expiration and permission already filled in. For a repository
runner, select the repository under **Repository access**. Generate the token and paste it in
Settings. A token stops working when it expires, and when its owner leaves the organization.

## Configure

### From the NS8 UI

Open the instance **Settings** and fill in:

- **Repository or organization URL**: `https://github.com/owner/repo` for a repository runner, or
  `https://github.com/org` for an organization runner. GitHub Enterprise Server URLs are accepted.
- **Authentication**: see above. A secret already saved is kept when its field is left blank.
- **Runner labels**: comma-separated custom labels. `self-hosted` is added automatically. The default
  is `self-hosted,linux,x64,ns8`, so a workflow can use
  `runs-on: [self-hosted, linux, ns8]`.
- **Runner name** (optional): base name; a unique suffix is appended for every ephemeral job.
- **Resource limits**, **runner group ID**, **BuildKit cache size** and optional **Podman socket**
  under **Resource limits and advanced options**.

Save writes the settings and restarts the runner; a job in progress is cancelled. The status box at
the top of the page then shows whether the runner has connected, and the reason when it has not.
**Check connection** verifies credentials and permissions on GitHub and warns about conditions that
leave jobs queued, such as a runner group that excludes public repositories.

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
  --arg pem "$PEM_CONTENT" \
  '{
    github_url: $url,
    auth_mode: "app",
    github_app_id: $app_id,
    github_app_private_key: $pem,
    runner_labels: "self-hosted,linux,x64,ns8",
    expose_podman_socket: false,
    job_cpu_limit: "4",
    job_memory_limit: "8g"
  }')"
```

Read back the non-secret configuration, what the runner is doing, and the result of a check on
GitHub:

```bash
api-cli run module/github-runner1/get-configuration --data '{}'
api-cli run module/github-runner1/get-runner-status --data '{}'
api-cli run module/github-runner1/check-connection --data '{}'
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

### Container images

`buildah`, `podman build`, `podman run` and `skopeo` work in every job, without the Podman socket and
without extra privileges. The `build-images.sh` script of an NS8 module runs as it is:

```yaml
      - uses: actions/checkout@v4
      - run: |
          echo "${{ secrets.GITHUB_TOKEN }}" | \
            buildah login -u "${{ github.actor }}" --password-stdin ghcr.io
          ./build-images.sh
```

They run inside the job container and their images are deleted with it, so each job pulls its base
images again. Containers started by a job share its network: ports need no publishing.

### Docker commands

The node has no Docker engine. To use the `docker` command with the Podman of the module user, enable
**Expose rootless Podman socket to jobs**. `docker build`,
`docker compose build` and `docker buildx build` then work as they do with Docker:

```yaml
      - name: Build and push an image
        run: |
          echo "${{ secrets.REGISTRY_TOKEN }}" | \
            docker login ghcr.io -u "${{ github.actor }}" --password-stdin
          docker build -t ghcr.io/${{ github.repository }}:latest .
          docker push ghcr.io/${{ github.repository }}:latest
```

Podman has no built-in BuildKit, so the runner keeps a builder container (`buildx_buildkit_ns8-builder0`)
in the storage of the module user. It stays up between jobs and holds the layer cache.

### Android apps

`sdkmanager`, `ANDROID_HOME` and `ANDROID_SDK_ROOT` are where GitHub-hosted runners have them
(`/usr/local/lib/android/sdk`), and Java 17 is the default:

```yaml
      - uses: actions/checkout@v4
      - run: |
          yes | sdkmanager --licenses > /dev/null
          sdkmanager "platforms;android-35" "build-tools;35.0.0"
      - run: ./gradlew assembleRelease
```

The Android command line tools are downloaded from Google the first time a job calls `sdkmanager`. They
and the SDK packages stay in the tool cache for the next jobs. You accept the licences of Google, as in
the example; the module does not accept them for you. Large apps need more than the default memory
limit of 4 GB: raise it in Settings when Gradle is killed. The Android build tools exist for `amd64`
only, and emulators need KVM, which is not available.

### Limits

**Not supported**: `container:` jobs, `services:` and `uses: docker://...`. They bind-mount the
workspace, which exists only inside the ephemeral runner container, where the Podman of the node
cannot see it. Virtual machines (KVM) are not available either.

## Ephemeral lifecycle

`github-runner.service` runs a supervisor (`run-runner.py`), which repeats this cycle:

1. It authenticates (GitHub App or PAT), registers a **single-use** runner, and writes its
   configuration to `state/ephemeral.env` with mode 0600.
2. It starts the app image with `--jitconfig` and follows the console of the runner: connected,
   running a job, job completed. The file is emptied as soon as the runner has connected.
3. The runner accepts one job and exits; the container is removed (`--rm`).
4. The next cycle starts at once after a job, or after a pause of 10 seconds to 5 minutes when
   something failed.

While the runner waits for a job, the supervisor asks GitHub every ten minutes whether it is still
online, and replaces it when it is not. A runner that has not taken a job is removed from GitHub when
the service stops, so that no offline runners pile up.

The runner container never stores long-lived GitHub credentials. `state/ephemeral.env` is truncated
to an empty 0600 file before each GitHub request, so a failed start cannot reuse an old token.

### State files and backups

| Path | Contents | Backup |
| :--- | :--- | :--- |
| `state/environment` | non-secret settings (URL, labels, limits, App ID) | always included by NS8 core |
| `state/passwords.env` | PAT or Base64 GitHub App private key (0600) | included via `state-include.conf` |
| `state/ephemeral.env` | single-use JIT config (0600) | **not included** (transient) |
| `state/runner-status.json` | phase, current job, recent jobs | **not included** (transient) |
| `state/last-error`, `state/jit-status.json` | last error / last registration | **not included** (transient) |
| `runner-cache` volume | tool cache (`/home/runner/_work/_tool`) | **not included** (cache) |
| `runner-buildcache` volume | BuildKit cache (`/home/runner/.buildx-cache`) | **not included** (cache) |

A clone or a restored instance starts without the transient files of its source, so it never removes
the runner that the source has registered.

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
- The runner is unprivileged and rootless. `sudo` gives a job root inside its own container, which is
  an unprivileged subordinate UID on the node. Do not add privileged containers or host mounts to the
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

# what the runner is doing, recent jobs and last error
api-cli run module/github-runner1/get-runner-status --data '{}'

# restart the runner now
api-cli run module/github-runner1/restart-runner --data '{}'

# clear caches
api-cli run module/github-runner1/clear-cache --data '{}'

# remove the instance
remove-module --no-preserve github-runner1
```

### Troubleshooting

- **The runner is Ready but a job stays queued**: compare `runs-on` with the labels in Settings; the
  runner must have all of them. For organization runners, run **Check connection**: the default runner
  group excludes public repositories.
- **Waiting for the GitHub App**: the App exists but is not installed on the target.
- **HTTP 403**: the token or App has the wrong permission for the target, see the table above. After
  you change the permissions of an App, accept them in its installation page too.
- **A limit is not applied**: the operating system does not delegate that cgroup controller to module
  users. The runner works without the limit.

## Development and testing

Python unit tests cover URL/credential validation, secret preservation, PAT/App flows and App
creation against a mock GitHub API, file permissions, and the supervisor with a scripted Podman:

```bash
python3 -m unittest discover -s tests/unit -v
```

The QEMU CI suite installs the module, checks defaults and validation, verifies secrets and cache
files are 0600, creates and connects a GitHub App against a local mock API, runs jobs in the real app
image with a scripted `run.sh`, tests error reporting and cache clearing, and removes the module:

```bash
robot --dryrun --output NONE --report NONE --log NONE tests/*.robot
```

Publish both images with `build-images.sh` (the `github-runner-app` workload image and the
`github-runner` module metadata image). CI publishes branch/tag images and runs Trivy scans.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).

The GitHub Actions runner is distributed by GitHub under its own license; this module downloads and
packages the official runner release in the workload image.
