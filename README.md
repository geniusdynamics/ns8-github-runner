# ns8-github-runner

Ephemeral, rootless **GitHub Actions runner** for [NethServer 8](https://github.com/NethServer/ns8-core).

Each NS8 module instance runs under its own Linux user with its own rootless Podman storage. One instance
runs up to eight jobs at the same time, and more instances can be installed on the same node or spread
over worker nodes.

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
- **Parallel job slots**: one instance runs 1 to 8 jobs at once, each in its own container with its own
  registration. Install or clone the module for other targets or nodes.
- **Optional rootless Podman socket**: expose the module user's `podman.sock` as
  `/var/run/docker.sock` so workflows can use the Docker CLI and BuildKit for image builds.
  Off by default; see the security section before enabling it.
- **Persistent local caches**: package manager downloads, language build caches, Playwright browsers,
  the tool cache, the BuildKit cache and the images and layers built by nested `podman build` /
  `buildah` survive ephemeral containers, are excluded from NS8 backups, and are visible (and
  purgeable) from the UI. No workflow change is needed.
- **Network that works on jumbo-MTU nodes**: the job's rootless network uses a 1500-byte MTU and TCP
  path-MTU probing, instead of Podman's 65520-byte default that makes large downloads stall.
- **Extra packages**: name the Debian packages that every job needs.
- **Resource limits per job**: CPU, memory and `/dev/shm` size; size limits for the caches.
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
- A current node kernel is recommended. Kernel `5.14.0-611.55.1.el9_7` has a libuv/overlayfs
  `ETXTBSY` race that fails nested builds; see [Troubleshooting](#troubleshooting).

The runner application is pinned in the module image (`actions/runner` **2.339.1**, Ubuntu 24.04
base). Jobs find the usual tools: git, git-lfs, a C/C++ toolchain, Python 3, jq, rsync, the GitHub
CLI, `buildah`, `podman` and `skopeo`, Java 17, the Android SDK manager, the Docker CLI with Buildx and
Compose, and passwordless `sudo` to install more with `apt-get`. They also find:

- database clients: `psql`, `pg_dump`, `createdb` and `dropdb` (PostgreSQL 16, with `libpq-dev`),
  `mariadb` / `mysql`, `redis-cli` and `sqlite3`;
- `pkg-config`, `python3-dev` and `python3 -m venv`;
- the fonts, `xvfb` and the libraries that headless Chromium needs for Playwright and Puppeteer. The
  browser itself is not in the image (Ubuntu ships it as a snap only): the first
  `npx playwright install chromium` downloads it into the persistent cache.

The image records its packages in `/usr/local/share/ns8-runner-packages.txt`.
It is not a copy of the GitHub-hosted image: languages come from actions such as `setup-node`, whose
downloads stay in the tool cache. GitHub stops accepting old runner versions after some months, so
keep the module updated. The module image declares the app image in
`org.nethserver.images`, so NS8 pulls it automatically on install and update.

## Install

From the NS8 Software Center search for **GitHub Runner**, click **Install** and select the target
node. To run several jobs at once, raise **Parallel job slots** in Settings; install the module again (or
clone it) for another repository, organization or node.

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
- **Parallel job slots** (`runner_slots`, 1 to 8, default 1).
- **Resource limits**, **runner group ID**, **cache sizes**, **dependency cache**, **extra packages**
  and optional **Podman socket** under **Resource limits and advanced options**.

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
  "cache_max_gb": 15,
  "runner_slots": 2,
  "dependency_cache": true,
  "dep_cache_max_gb": 30,
  "extra_packages": "cmake, libvips-dev"
}'
```

Fields that you leave out keep their saved value.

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

## Parallel job slots

Each slot is a runner of its own: its own registration on GitHub, container, systemd unit and status.
Slot 1 is `github-runner.service`; slots 2 to 8 are `github-runner@2.service` to `github-runner@8.service`.
All slots have the same labels, so GitHub gives a queued job to whichever is free.

- **Size the node for all slots.** The CPU and memory limits apply to each job: two slots with 4 GB need
  8 GB plus what the node itself uses. `/dev/shm` counts towards the memory of a job.
- Each slot has its own tool cache and BuildKit cache (`runner-cache-N`, `runner-buildcache-N`), so a new
  slot starts cold and uses its own disk space. Downloads of npm, pnpm, pip, uv, Go, Corepack and
  Playwright are shared.
- Lowering the number stops the slots above it and cancels their jobs. Their caches stay until the next
  **Clear cache**.
- Saving the settings restarts all slots and cancels their jobs.
- Jobs that use the exposed Podman socket share one Podman daemon: give containers, networks and published
  ports names that include `${{ runner.name }}`, or two jobs collide.
- Only the volumes of slot 1 and the dependency cache can be placed on an additional disk at install time.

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

### Node.js with `npm ci`

`npm` and `npx` already use `~/.npm`, a real directory of the slot's persistent cache. Do not turn on
the cache options of `actions/setup-node` (the `cache:` option, or `package-manager-cache` which is on by
default in setup-node v5 and later for npm): they upload and download the persistent cache whenever the
lock file changes, which is slower than the copy on the node.

```yaml
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v5
        with:
          node-version: 24
          package-manager-cache: false
      - run: npm ci --prefer-offline --no-audit --no-fund
      - run: npm test
```

The first job of a slot downloads every package; later jobs in the same slot, also of other repositories,
take them from the node. The npm cache is private to the slot, because parallel `npx` calls are not safe
on one npm cache. The pnpm store, pip, uv, Go, Playwright and Corepack caches are shared by all slots;
Yarn, Maven, Gradle, Cargo and the other caches listed in [Cache management](#cache-management) are per
slot too. `setup-pnpm`, `setup-python` and `setup-go` have similar cache options: turn them off as well.
For Go this matters twice: unpacking a GitHub cache over the existing read-only module cache fails with
many `File exists` errors, and the module cache is already on the node:

```yaml
      - uses: actions/setup-go@v5
        with:
          go-version: stable
          cache: false
```

The cache options of `actions/cache@v4` and `setup-java` work on these paths: they are real directories,
so their archives contain the cached files, and a restore writes into the persistent directory of the
slot. They are still a second, slower copy of what is already on the node.

### Playwright

```yaml
      - run: npm ci --prefer-offline
      - run: npx playwright install chromium
      - run: npx playwright test
```

`playwright install` downloads a browser once per Playwright version; later jobs, in any slot, find it
and return at once. The browsers are in the shared part of the persistent cache
(`PLAYWRIGHT_BROWSERS_PATH`). `--with-deps` is not needed for Chromium. For Firefox or WebKit add
`--with-deps`, or name their libraries under **Extra packages** so that they are not installed during the
job. Browsers of other Playwright versions are kept (`PLAYWRIGHT_SKIP_BROWSER_GC=1`) until the cache is
pruned or cleared.

### A PostgreSQL service in a job

`services:` is not supported (see [Limits](#limits)). Start the database with `podman` inside the job and
use `--network host`: it then listens on `127.0.0.1` of the job, without publishing ports. Two jobs in two
slots can both use port 5432, because each job has its own network.

```yaml
      - name: Start PostgreSQL
        run: |
          podman run -d --name pg --network host \
            -e POSTGRES_PASSWORD=ci docker.io/library/postgres:16-alpine
          until pg_isready -h 127.0.0.1 -U postgres; do sleep 1; done
      - run: createdb app_test && ./run-tests.sh
        env:
          PGHOST: 127.0.0.1
          PGUSER: postgres
          PGPASSWORD: ci
```

The database container is deleted with the job. Its image stays in the persistent Podman store of the
slot, so only the first job of a slot pulls it. The included client tools are version 16; for a newer
server run `pg_dump` inside its container.

With the **Podman socket** exposed, `docker run` starts the container next to the job, not inside it. A
published port (`-p 5432:5432`) is then **not** reachable at `127.0.0.1` from the job. Use the recipe
above for services; keep the socket for image builds.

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

The nested Podman/Buildah store (`/home/runner/.local/share/containers`) is the `containers` directory
of the slot's build cache volume, not the ephemeral overlay of the job. Pulled base images, built images,
layers and the Buildah cache stay for later jobs of the same slot, so a build of an unchanged project is
warm. Containers and networks left by a finished job are removed before the next job. The store counts
towards the slot's build cache size (`cache_max_gb`, default 15 GB): when it is exceeded before a job,
or **Clear cache** is run, the BuildKit export and the nested images and layers are emptied. Other slots
have their own store. Containers started by a job share its network: ports need no publishing.

**Keep the default storage.** Do not pass `--root` (or set `graphroot`) to a directory such as
`$HOME/ci-images`: the file system of the job container is an overlay, and Podman cannot put another
overlay on it. The default storage is the persistent directory described above.

#### Build cache mounts and the npm cache

`TMPDIR` is `/home/runner/.buildx-cache/tmp`, on the slot's build cache volume, so Buildah's
`--mount=type=cache` directories persist between jobs of the slot:

```dockerfile
FROM node:24-slim
WORKDIR /app
RUN --mount=type=cache,target=/root/.npm npm ci --prefer-offline --no-audit --no-fund
```

On the first build the npm cache mount is empty. The runner seeds
`$TMPDIR/buildah-cache-$(id -u)/root/.npm` from the slot's persistent `~/.npm` once, when that mount is
absent or empty, and never overwrites a populated Buildah cache. Steps that ran `npm ci` in the job
before the build, or an earlier build, therefore warm it. A cold project still downloads everything:
allow `timeout-minutes: 120` on image-building jobs and `60` on image-publishing jobs. Workflows can
call `ns8-runner-prepare-build` themselves after populating `~/.npm` (it does nothing when the Buildah
cache is already seeded). Keep `TMPDIR` as provided: a workflow that sets its own loses these caches.

### Image builds with the Docker socket

Alternatively, build on the node through the Podman socket: enable **Expose rootless Podman socket to
jobs** (read [Security](#security) first). The node has no Docker engine, but `docker build`,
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
in the storage of the module user. It stays up between jobs, holds the layer cache and serves all slots.

A build can also export its cache to `/home/runner/.buildx-cache`
(`--cache-to type=local,dest=/home/runner/.buildx-cache`), on the same build cache volume. The
builder's layers already stay in the module user's Podman storage. Use either the nested `podman
build` / `buildah` path or the socket path; both survive jobs, and the nested store is available
without exposing the socket.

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

The unit of each slot runs a supervisor (`run-runner.py`), which repeats this cycle:

1. It authenticates (GitHub App or PAT), registers a **single-use** runner, and writes its
   configuration to `state/ephemeral.env` with mode 0600.
2. It starts the app image, which installs the extra packages, if any, and then the runner with
   `--jitconfig`. The supervisor follows the console of the runner: connected,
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
| `runner-buildcache` volume | Build cache of the slot: BuildKit cache export, nested Podman/Buildah images and layers (`containers`), Buildah cache mounts (`tmp`) | **not included** (cache) |
| `runner-buildcache-recovery` volume | Build cache fallback of the slot (`-recovery-N` for slot N) used only when the canonical volume cannot be repaired or recreated | **not included** (cache) |
| `runner-depcache` volume | dependency caches (`/home/runner/.depcache`) | **not included** (cache) |

Slot `N` above 1 has its own `ephemeral-N.env`, `runner-status-N.json`, `last-error-N`,
`jit-status-N.json`, `runner-cache-N` and `runner-buildcache-N`, with the same rules.

A clone or a restored instance starts without the transient files of its source, so it never removes
the runner that the source has registered. Cloning or moving an instance copies its settings and state
files, not the cache volumes: `imageroot/etc/state-filter-rules.rsync` excludes them from the transfer,
so the new instance starts with empty caches.

## Cache management

| Cache | Contents | Shared by slots | Limit |
| :--- | :--- | :--- | :--- |
| Tool cache | Node, Python, Go … installed by `setup-*` actions, Android SDK | no | none |
| Dependency cache | downloads and build caches of package managers, browsers | see below | `dep_cache_max_gb`, default 30 |
| Build cache | `/home/runner/.buildx-cache`: BuildKit export, nested Podman/Buildah images and layers (`containers`), Buildah cache mounts (`tmp`); recovery volume if the canonical one is unusable | no | `cache_max_gb`, default 15, per slot |

The dependency cache is one volume, `runner-depcache`. Its contents are real directories, never links:
the directories that package managers use at a standard path under `$HOME` are bind-mounted there by
the supervisor from the slot's directory of the volume. They are per slot. Tools with their own cache
location are pointed at the volume with environment variables; some of those directories are shared by
all slots, the others are per slot.

| Tool | Where it lives | How it is set up | Slots |
| :--- | :--- | :--- | :--- |
| npm, npx | `slot-N/npm` at `~/.npm` | bind mount | per slot |
| Maven | `slot-N/maven-repository`, `slot-N/maven-wrapper` at `~/.m2/repository`, `~/.m2/wrapper` | bind mounts | per slot |
| Gradle | `slot-N/gradle-caches`, `slot-N/gradle-wrapper` at `~/.gradle/caches`, `~/.gradle/wrapper` | bind mounts | per slot |
| Cargo | `slot-N/cargo-registry`, `slot-N/cargo-git` at `~/.cargo/registry`, `~/.cargo/git` | bind mounts | per slot |
| Yarn 1, Yarn 2+ | `slot-N/yarn` at `~/.cache/yarn`; `slot-N/yarn-berry` at `~/.yarn/berry` | bind mounts | per slot |
| node-gyp, Electron, electron-builder | `slot-N/…` at `~/.cache/node-gyp`, `~/.cache/electron`, `~/.cache/electron-builder` | bind mounts | per slot |
| Puppeteer, Cypress, Composer, NuGet, Bun, Deno | `slot-N/…` | `PUPPETEER_CACHE_DIR`, `CYPRESS_CACHE_FOLDER`, `COMPOSER_CACHE_DIR`, `NUGET_PACKAGES`, `BUN_INSTALL_CACHE_DIR`, `DENO_DIR` | per slot |
| pnpm | `pnpm-store` | `store-dir` in the pnpm settings | shared |
| pip, uv | `pip`, `uv` | `PIP_CACHE_DIR`, `UV_CACHE_DIR` | shared |
| Go modules and builds | `go/mod`, `go/build` | `GOMODCACHE`, `GOCACHE` | shared |
| Playwright, Corepack | `ms-playwright`, `corepack` | `PLAYWRIGHT_BROWSERS_PATH`, `COREPACK_HOME` | shared |

A tool shares a directory between slots only when it locks or writes atomically inside it. A workflow
that sets one of these variables itself wins. Settings and credential files next to the cache directories
(`~/.npmrc`, `~/.m2/settings.xml`, `~/.gradle/gradle.properties`, `~/.cargo/credentials.toml`) are outside
the bind mounts and stay in the job container, where they are deleted with it. Turn **Dependency cache**
off (`dependency_cache`) to give every job empty caches again.

Before a runner starts, the dependency cache is pruned when it is larger than `dep_cache_max_gb`: whole
tool directories are removed, largest first, until it fits. It is never pruned while a job runs, so with
several busy slots it can be over the limit for a while. `0` turns pruning off. At every start, files in the slot's own cache directory that belong to another
user (a job that ran a tool with `sudo -E`) are given back to the runner. When no job is running, the same
repair covers all slots and the shared directories; while another slot runs a job, shared root-owned files
are repaired at the next idle start. The build cache of a slot is emptied before a job when it exceeds
`cache_max_gb`: the BuildKit export, the nested Podman/Buildah images and layers and the Buildah cache
mounts go, while the `containers` and `tmp` directories stay in place. Pruning empties bind-mounted cache
directories instead of removing them.

Before every job the supervisor prepares the canonical build cache volume (`runner-buildcache` or
`runner-buildcache-N`). A healthy volume is used unchanged. If its `_data` or `containers` directory
cannot be accessed or created (bad owner or mode left by an older release or a root-in-userns job, or a
missing `_data` under an unwritable volume directory), the supervisor repairs the owner and mode as root
of the module user's namespace (`podman unshare`), retries with the app image as a root-in-userns helper,
then discards and recreates the empty canonical volume. If the canonical volume is still unusable it
uses the recovery volume `runner-buildcache-recovery` (`runner-buildcache-recovery-N` for slot N) for
that slot. The tool cache and dependency cache volumes are never touched. **Clear cache** and the sizes
in Settings include the recovery volume, and a clone or move never copies it. The recovery volume is
created on demand in the module user's default storage; it is not declared in `org.nethserver.volumes`
for additional-disk placement.
If the journal shows `WARNING: using recovery build cache volume ...`, the slot works from the recovery
volume; the broken canonical volume is left in place. Only when the canonical volume is owned by host
`root` (outside the module user's namespace) can the module not repair or remove it. Nothing else is
needed, but to reclaim its disk space later remove it once on the node as root, for example
`rm -rf /home/github-runner1/.local/share/containers/storage/volumes/runner-buildcache` followed by
`runagent -m github-runner1 podman volume rm -f runner-buildcache` (for slot N use the matching `-N`
volume).

The Settings page shows the size of the three caches. Clear them all and remove dangling container images
of this module user with the **Clear cache** button or:

```bash
api-cli run module/github-runner1/clear-cache --data '{}'
```

**Clear cache does nothing while a job runs** in any slot: it returns `"job_running": true` and an error
message. Run it again when the runner is idle. The result reports the `tool`, `dependency` and `build`
caches separately. Tagged base images and the runner app image stay cached for fast restarts. Clearing
keeps the per-slot directories that waiting runner containers have bind-mounted and only empties their
contents (other cache directories are removed and recreated when needed), so a waiting runner's next job
works and its writes go to the emptied cache. The same holds for `containers` and `tmp` of each build
cache volume.

## Security

- **Never attach a self-hosted runner to a public repository.** Workflow code from forks and
  pull requests can execute arbitrary commands. Ephemeral containers limit persistence, not the
  trust you place in the repository's workflows.
- **The caches are shared by every job of the runner**: all branches and pull requests of the
  repository, and for an organization runner all repositories that may use it. A job can put a
  modified package, build result, browser or tool into a cache, and a later job, for example a release
  build, runs it. Ephemeral containers do not protect against this. Use separate module instances for
  code that you trust differently, limit the runner group to those repositories, and turn the
  dependency cache off where this matters more than speed. The nested Podman/Buildah store and the
  Buildah cache mounts also persist in the slot's build cache, as images, layers and cached files.
- Prefer a **dedicated worker node** with no other sensitive services.
- **Podman socket exposure is a trust boundary.** With `expose_podman_socket=true`, a workflow can
  control the module user's rootless Podman daemon. That daemon can bind-mount the module state
  directory, including `state/passwords.env` and the GitHub credential. Enable it only for private
  repositories whose workflow changes are reviewed. Keep it disabled for shell-only CI.
- The runner is unprivileged and rootless. `sudo` gives a job root inside its own container, which is
  an unprivileged subordinate UID on the node. Do not add privileged containers or host mounts to the
  app image. Extra packages are installed with the same `sudo`, inside the job container only, from
  the Ubuntu, Docker and GitHub CLI repositories of the image.
- Slots of an instance run under the same module user. They are separate containers, but share the
  dependency cache and, when exposed, the Podman socket; on SELinux nodes they also share one SELinux
  level so that they can read each other's cache files. Run jobs that must not see each other on
  separate instances.
- Secrets are stored only in 0600 files, never in Redis or `state/environment`. The UI receives only
  boolean flags. `state/passwords.env` is included in NS8 backups; protect the backup repository.
- The GitHub JIT token is single-use and short-lived. It exists only in the runner container's
  memory/arguments for the duration of one job.
- Use resource limits (`job_cpu_limit`, `job_memory_limit`, `shm_size_mb`) to reduce the impact of
  a runaway build; they are not a security boundary.

## Operations

```bash
# service state of all slots
runagent -m github-runner1 systemctl --user status 'github-runner*.service'

# logs (JIT registration, container output, errors); slot 2: github-runner@2.service
runagent -m github-runner1 journalctl --user -u github-runner.service -f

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
- **The runner does not start after you add extra packages**: the status shows the message of
  `apt-get`. Use exact Ubuntu 24.04 package names. Installing takes place at every runner start and
  needs the package repositories; a slow or large installation delays the next job.
- **Large downloads stall or `npm ci` ends with `EIDLETIMEOUT`**: the job's network was using Podman's
  65520-byte MTU on a node whose links are 1500. The module asks pasta (or slirp4netns, whichever the
  node has) for a 1500-byte MTU and sets `net.ipv4.tcp_mtu_probing=1` in the job. Nested `podman` and
  `buildah` reuse that network namespace (`[containers] netns = host` in `/etc/containers/containers.conf`),
  so they inherit both. A nested container that explicitly selects another network
  (`--network=pasta` or a bridge network) does not: add `--network=pasta:--mtu,1500` or use
  `--network=host`. If the job has a non-loopback interface with another MTU, check
  `/sys/class/net/*/mtu` and `/proc/sys/net/ipv4/tcp_mtu_probing`. On the host, install `passt` or
  `slirp4netns` and, to help the node's own traffic, set `net.ipv4.tcp_mtu_probing = 1` through
  `/etc/sysctl.d/`; a newer server with 1500-byte links avoids the cause.
- **`ETXTBSY` from esbuild or another Node tool during a nested build**: host kernel
  `5.14.0-611.55.1.el9_7` has a libuv io_uring close race (fixed upstream between 5.15.85 and 5.15.90)
  and overlayfs writecount races; the job sees a transient "Text file busy" when a binary is executed
  right after being written. Update the node to a current kernel; until then retry the build step (the
  persistent build cache makes the retry warm). Do not ignore it: a retry loop hides genuine errors too.
- **A build still downloads on every job**: check that the workflow did not set `TMPDIR` away from the
  default, that it did not pass `--root` to `podman`, or that the slot's build cache was not just
  cleared or pruned over `cache_max_gb`. Builds in different slots do not share images.
- **`Cannot run the runner container: [Errno 13] Permission denied:
  '/home/github-runner1/.local/share/containers/storage/volumes/runner-buildcache/_data'`** (or the
  same for `-N`): the build cache volume has a wrong owner or mode or its `_data` is missing under an
  unwritable volume directory. Update to this release: the supervisor repairs it, recreates it, or
  switches the slot to `runner-buildcache-recovery[-N]` automatically. Check the journal for
  `WARNING: using recovery build cache volume` and see [Cache management](#cache-management). If the
  status error still includes `owner=` and `mode=` facts, only a host-root-owned volume outside the
  module user's namespace needs the one-time host command described there; nothing in the tool or
  dependency caches is affected.
- **`podman --runroot "$XDG_RUNTIME_DIR/..."` failed with permission denied**: `XDG_RUNTIME_DIR` is
  now set to `/home/runner/.run/user/1000`, a writable 0700 directory of the job. Older releases of the
  module left it empty; update the module, or use `$RUNNER_TEMP`.

## Development and testing

Python unit tests cover URL/credential validation, secret preservation, PAT/App flows and App
creation against a mock GitHub API, file permissions, the supervisor and the cache actions with a
scripted Podman, and the shell code of the runner container:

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
