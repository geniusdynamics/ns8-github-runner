#!/usr/bin/env python3

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Supervisor of the ephemeral GitHub Actions runner.

Main process of github-runner.service (slot 1) and github-runner@N.service
(slot N), called by systemd as:

    run-runner.py RUNTIME_DIR STATE_DIR [SLOT]

It repeats one cycle: register a single-use runner on GitHub, run it in a
container, follow its console, remove what is left. Each container takes one
job. The console is the only place where the runner reports what it does:
run.sh exits with code 0 also after a fatal error, so neither the exit code
nor the systemd state tells whether the runner works.

The outcome is written to state/runner-status.json, shown by the UI. Slots
after the first have the slot number in the name of their files, volumes and
container.
"""

import collections
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pypkg"))
import github_runner_api as api  # noqa: E402
import github_runner_conf as conf  # noqa: E402

PODMAN = "/usr/bin/podman"

# Seconds the runner gets to say "Listening for Jobs"
START_TIMEOUT = 300
# The same when the container installs extra packages first
START_TIMEOUT_PACKAGES = 1200
# Seconds the runner gets to cancel its job when the service stops
STOP_TIMEOUT = 60
# Seconds the runner gets to exit by itself after its job
EXIT_TIMEOUT = 30
# Pause after a failure: doubles up to the maximum
RETRY_MIN = 10
RETRY_MAX = 300
# Pause while the administrator still has to install the GitHub App
RETRY_APP_INSTALL = 15
# Ask GitHub whether it still sees the runner
HEALTH_FIRST = 30
HEALTH_INTERVAL = 600
HEALTH_RECHECK = 60
# Seconds after which a connected runner counts as a working one
STABLE_AFTER = 120
RECENT_JOBS = 10

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
LISTENING_RE = re.compile(r"(?:^|: )Listening for Jobs\s*$")
JOB_START_RE = re.compile(r"^\S+ \S+: Running job: (.+)$")
JOB_END_RE = re.compile(r"^\S+ \S+: Job (.+) completed with result: (\w+)\s*$")
VERSION_RE = re.compile(r"^Current runner version: '([^']+)'")
CONNECT_ERROR_RE = re.compile(r"Runner connect error: (.+?)\.? Retrying until reconnected")
RECONNECTED_RE = re.compile(r"Runner reconnected\.")
UPDATING_RE = re.compile(r"Runner update in progress|Runner listener exit because of updating")
# Lines that never explain a failure
NOISE_RE = re.compile(
    r"^[\s\-|_\\/()'`,.]*$|GitHub Actions|Self-hosted runner|Connected to GitHub"
    r"|^Current runner version|^Runner listener exit|^Exiting runner|^Ephemeral runner exited"
    r"|^Restarting runner|Listening for Jobs|: Running job: | completed with result: "
)


def notify(message):
    """Send a message to systemd (sd_notify); a no-op outside of a unit."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode("utf-8"), address)
    except OSError:
        pass


def log(message):
    print(message, file=sys.stderr, flush=True)


def delegated_controllers(uid=None):
    """Cgroup controllers this user may limit, or None when unknown."""
    uid = os.getuid() if uid is None else uid
    path = "/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service/cgroup.controllers" % (uid, uid)
    try:
        return set(Path(path).read_text(encoding="ascii").split())
    except (OSError, ValueError):
        return None


def runner_image(env):
    image = (env.get("GITHUB_RUNNER_APP_IMAGE") or env.get("GITHUB_RUNNER_IMAGE") or "").strip()
    if not image:
        raise RuntimeError(
            "GITHUB_RUNNER_APP_IMAGE is not set; the module image environment is incomplete"
        )
    return image


def selinux_enabled():
    return os.path.exists("/sys/fs/selinux/enforce")


def network_args(find=None, exists=None):
    """Return the rootless network options of the runner container.

    Podman's rootless user-mode network defaults to a 65520-byte MTU on a
    node whose links are 1500: large downloads stall on PMTU discovery and
    long HTTP responses hit idle timeouts. Ask pasta or slirp4netns, whichever
    the node has, for 1500 and let TCP probe the path MTU. Nested podman and
    buildah in the job share this network namespace (containers.conf sets
    netns = host), so builds inherit both.
    """
    find = find or shutil.which
    exists = exists or os.path.exists
    for helper, option in (
        ("pasta", "pasta:--mtu,1500"),
        ("slirp4netns", "slirp4netns:mtu=1500"),
    ):
        if find(helper) or any(exists(os.path.join(d, helper)) for d in (
            "/usr/libexec/podman", "/usr/lib/podman", "/usr/bin", "/usr/sbin", "/usr/local/bin",
        )):
            return ["--network=%s" % option]
    return []


def build_podman_args(env, runtime_dir, state_dir, controllers=None, selinux=False, slot=1,
                      depcache=None, buildcache=None, build_volume=None, network=None):
    """Return (podman command, warning codes) for one runner container.

    depcache and buildcache are the host mount points of runner-depcache and
    the selected build cache volume of the slot (canonical or recovery);
    build_volume is its name. The standard dependency cache directories and
    the nested Podman/Buildah storage are bind-mounted from them, so they
    stay real directories and outlive the job. network is the list from
    network_args(), computed here when omitted.
    """
    ephemeral = conf.slot_file(state_dir, conf.EPHEMERAL_FILE, slot)
    if not ephemeral.is_file():
        raise RuntimeError("Missing %s: the runner has not been registered" % ephemeral)
    warnings = []
    settings = conf.display_settings(env)

    args = [
        PODMAN,
        "run",
        "--rm",
        "--replace",
        "--sdnotify=ignore",
        "--cgroups=no-conmon",
        # The supervisor already copies the console to the journal
        "--log-driver=none",
        "--name=%s" % conf.container_name(slot),
        # Map the container's runner user (UID 1000) to the module user so
        # named volumes and (when enabled) the rootless podman.sock are owned
        # by the process without root.
        "--userns=keep-id:uid=1000,gid=1000",
        "--user=1000",
        "--env-file=%s" % ephemeral,
        "--env=RUNNER_TOOL_CACHE=/home/runner/_work/_tool",
        "--env=CACHE_MAX_GB=%s" % (env.get("CACHE_MAX_GB") or conf.DEFAULT_CACHE_MAX_GB),
        "--env=RUNNER_SLOT=%d" % slot,
        "--env=RUNNER_SLOTS=%d" % settings["runner_slots"],
        "--env=DEPENDENCY_CACHE=%s" % ("true" if settings["dependency_cache"] else "false"),
        "--env=DEP_CACHE_MAX_GB=%d" % settings["dep_cache_max_gb"],
        "--env=EXTRA_PACKAGES=%s" % settings["extra_packages"].replace(",", " "),
        # Shared label (:z): get-configuration and clear-cache mount the same
        # volumes, and a private label (:Z) would take them away from a
        # running job on SELinux nodes.
        "--volume=%s:/home/runner/_work/_tool:z" % conf.slot_volume(conf.TOOL_VOLUME, slot),
        "--volume=%s:/home/runner/.buildx-cache:z" % (
            build_volume or conf.slot_volume(conf.BUILD_VOLUME, slot)),
        # Also without dependency cache: it holds the lock that keeps
        # clear-cache away from running jobs
        "--volume=%s:/home/runner/.depcache:z" % conf.DEP_VOLUME,
    ]
    if not buildcache:
        raise RuntimeError("The mount point of the build cache volume is missing")
    # Image storage of buildah and podman inside the job. It must not be on
    # the overlay of the container; a directory of the build cache volume
    # keeps the images and layers for the next job of this slot.
    args.append("--volume=%s:/home/runner/.local/share/containers:z"
                % os.path.join(buildcache, "containers"))
    if settings["dependency_cache"]:
        if not depcache:
            raise RuntimeError("The mount point of the dependency cache volume is missing")
        slot_dir = os.path.join(depcache, "slot-%d" % slot)
        for source, target in conf.DEPCACHE_BINDS:
            args.append("--volume=%s:/home/runner/%s:z" % (os.path.join(slot_dir, source), target))

    # Podman refuses to start a container with a limit that systemd has not
    # delegated to the module user: run without the limit and tell it.
    for option, key, controller in (
        ("--memory", "JOB_MEMORY_LIMIT", "memory"),
        ("--cpus", "JOB_CPU_LIMIT", "cpu"),
    ):
        value = str(env.get(key) or "").strip()
        if not value:
            continue
        if controllers is not None and controller not in controllers:
            warnings.append("%s_limit_unavailable" % controller)
            continue
        args.append("%s=%s" % (option, value))
    try:
        shm = int(env.get("SHM_SIZE_MB") or conf.DEFAULT_SHM_SIZE_MB)
    except (TypeError, ValueError):
        shm = conf.DEFAULT_SHM_SIZE_MB
    args.append("--shm-size=%sm" % shm)
    # A fixed 1500-byte MTU and PMTU probing for the job's network; see
    # network_args(). A node without either helper keeps Podman's default.
    args.extend(network_args() if network is None else network)
    args.append("--sysctl=net.ipv4.tcp_mtu_probing=1")

    if conf.parse_bool(env.get("EXPOSE_PODMAN_SOCKET"), False):
        args.extend([
            "--volume=%s/podman/podman.sock:/var/run/docker.sock" % runtime_dir,
            # Required on SELinux nodes to allow connecting to the mounted
            # rootless socket. The container stays inside the module user's
            # rootless user namespace.
            "--security-opt=label=disable",
            "--env=DOCKER_HOST=unix:///var/run/docker.sock",
        ])
    elif selinux:
        # The SELinux type made for containers that run buildah or podman. The
        # default one forbids some of the mounts they need in the container.
        args.append("--security-opt=label=type:container_engine_t")
        # Slots share a volume: without this each container would write files
        # with its own MCS categories, which the others cannot read.
        args.append("--security-opt=label=level:s0")

    args.append(runner_image(env))
    return args, warnings


class Status:
    """state/runner-status.json: what the runner is doing right now."""

    def __init__(self, state_dir, slot=1):
        self.path = conf.slot_file(state_dir, conf.RUNNER_STATUS_FILE, slot)
        old = conf.read_json(self.path)
        jobs = old.get("recent_jobs")
        self.data = {
            "phase": "starting",
            "since": conf.utc_now(),
            "message": "",
            "runner_name": "",
            "runner_version": str(old.get("runner_version") or ""),
            "registration": old.get("registration"),
            "job": None,
            "recent_jobs": jobs[:RECENT_JOBS] if isinstance(jobs, list) else [],
            "jobs_total": int(old.get("jobs_total") or 0),
            "jobs_failed": int(old.get("jobs_failed") or 0),
            "failures": 0,
            "next_retry_at": "",
            "github_status": "unknown",
            "github_checked_at": "",
            "warnings": [],
        }

    def __getitem__(self, key):
        return self.data[key]

    def update(self, **changes):
        if "phase" in changes and changes["phase"] != self.data["phase"]:
            changes.setdefault("since", conf.utc_now())
        if all(self.data.get(k) == v for k, v in changes.items()) and self.path.exists():
            return
        self.data.update(changes)
        try:
            conf.write_private_json(self.path, self.data)
        except OSError as exc:
            log("WARNING: cannot write %s: %s" % (self.path, exc))
        text = self.data["phase"]
        if self.data["job"]:
            text += ": " + self.data["job"]["name"]
        elif self.data["message"]:
            text += ": " + self.data["message"]
        notify("STATUS=" + text.replace("\n", " ")[:200])

    def job_finished(self, result):
        job = dict(self.data["job"] or {"name": "", "started_at": ""})
        job.update(result=result, finished_at=conf.utc_now())
        self.update(
            job=None,
            recent_jobs=[job] + self.data["recent_jobs"][: RECENT_JOBS - 1],
            jobs_total=self.data["jobs_total"] + 1,
            jobs_failed=self.data["jobs_failed"] + (0 if result == "Succeeded" else 1),
        )


class Cycle:
    """What one container has reported on its console."""

    def __init__(self):
        self.listened = False
        self.listened_at = 0.0
        self.job_started = False
        self.job_ended = False
        self.job_ended_at = 0.0
        self.recycled = ""
        self.tail = collections.deque(maxlen=4)


class Supervisor:
    def __init__(self, runtime_dir, state_dir, slot=1):
        self.runtime_dir = str(runtime_dir)
        self.state_dir = Path(state_dir)
        self.slot = slot
        self.last_error = conf.slot_file(state_dir, conf.LAST_ERROR_FILE, slot)
        self.status = Status(state_dir, slot)
        self.stopping = threading.Event()
        self.stopper = None
        self.failures = 0

    # -- signals and pauses

    def request_stop(self, _signum=None, _frame=None):
        self.stopping.set()
        self.stop_container()

    def stop_container(self):
        """Ask the container to stop, without waiting for it."""
        if self.stopper is not None and self.stopper.poll() is None:
            return
        self.stopper = subprocess.Popen(
            [PODMAN, "stop", "--ignore", "-t", str(STOP_TIMEOUT), conf.container_name(self.slot)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def pause(self, seconds):
        until = time.monotonic() + seconds
        while not self.stopping.is_set():
            left = until - time.monotonic()
            if left <= 0:
                return
            notify("WATCHDOG=1")
            self.stopping.wait(min(left, 30))

    # -- errors

    def record_error(self, message):
        try:
            conf.write_private_text(self.last_error, message.rstrip("\n") + "\n")
        except OSError:
            pass

    def clear_error(self):
        try:
            self.last_error.unlink()
        except OSError:
            pass

    def fail(self, message, code=""):
        """Record a failure and wait before the next cycle."""
        self.failures += 1
        waiting_app = code == "app_not_installed"
        if waiting_app:
            delay = RETRY_APP_INSTALL
        else:
            delay = min(RETRY_MAX, RETRY_MIN * 2 ** min(self.failures - 1, 10))
            self.record_error(message)
        log("%s Next attempt in %d seconds." % (message, delay))
        self.status.update(
            phase="waiting_app" if waiting_app else "error",
            message=message,
            job=None,
            failures=self.failures,
            next_retry_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + delay)),
        )
        self.pause(delay)

    # -- registration on GitHub

    def remove_leftover(self):
        """Remove the runner of a previous service run that was killed."""
        left = self.status["registration"]
        if not isinstance(left, dict):
            return
        try:
            session, env = api.open_session(self.state_dir)
            if (
                left.get("module_id") == env.get("MODULE_ID")
                and left.get("github_url") == session.info["url"]
                and left.get("runner_id")
            ):
                session.delete_runner(left["runner_id"])
        except api.GitHubError as exc:
            log("Cannot remove the previous runner from GitHub: %s" % exc)
        self.status.update(registration=None)

    def unregister(self, session, runner_id):
        """Remove a runner that has not taken a job, or it stays listed offline."""
        if runner_id:
            try:
                session.delete_runner(runner_id)
            except api.GitHubError as exc:
                log("Cannot remove runner %s from GitHub: %s" % (runner_id, exc))
                return
        self.status.update(registration=None)

    # -- one container

    def read_line(self, line, cycle):
        """Follow the runner console."""
        started = JOB_START_RE.match(line)
        ended = JOB_END_RE.match(line)
        version = VERSION_RE.match(line)
        lost = CONNECT_ERROR_RE.search(line)
        if started:
            cycle.job_started = True
            self.status.update(
                phase="busy",
                message="",
                job={"name": started.group(1)[:200], "started_at": conf.utc_now()},
            )
        elif ended:
            cycle.job_ended = True
            cycle.job_ended_at = time.monotonic()
            self.status.job_finished(ended.group(2))
            # GitHub has already dropped this single-use runner
            self.status.update(phase="connecting", registration=None)
        elif LISTENING_RE.search(line):
            cycle.listened = True
            cycle.listened_at = time.monotonic()
            self.clear_error()
            # The single-use configuration has been consumed
            conf.ensure_ephemeral(self.state_dir, truncate=True, slot=self.slot)
            self.status.update(
                phase="idle", message="", failures=0, next_retry_at="", github_status="online",
                github_checked_at=conf.utc_now(),
            )
        elif version:
            self.status.update(runner_version=version.group(1))
        elif lost:
            self.status.update(phase="reconnecting", message=lost.group(1)[:300])
        elif RECONNECTED_RE.search(line):
            busy = self.status["job"] is not None
            self.status.update(phase="busy" if busy else "idle", message="")
        elif UPDATING_RE.search(line):
            self.status.update(phase="updating", message="")
        if line.strip() and not NOISE_RE.search(line):
            cycle.tail.append(line.strip()[:300])

    def check_health(self, session, runner_id):
        """Ask GitHub for the runner state; unknown when it cannot answer."""
        try:
            state = session.runner_state(runner_id)
        except api.GitHubError as exc:
            log("Cannot read the runner state from GitHub: %s" % exc)
            return "unknown"
        self.status.update(github_status=state, github_checked_at=conf.utc_now())
        return state

    def run_container(self, args, session, runner_id, start_timeout=START_TIMEOUT):
        cycle = Cycle()
        lines = queue.Queue()
        child_env = {k: v for k, v in os.environ.items() if k != "NOTIFY_SOCKET"}
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=child_env,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )

        def pump():
            for raw in proc.stdout:
                lines.put(raw)
            lines.put(None)

        threading.Thread(target=pump, daemon=True).start()
        deadline = time.monotonic() + start_timeout
        next_check = None
        missed = 0
        while True:
            notify("WATCHDOG=1")
            try:
                raw = lines.get(timeout=2)
            except queue.Empty:
                raw = ""
            if raw is None:
                break
            if raw:
                line = ANSI_RE.sub("", raw).rstrip()
                log(line)
                self.read_line(line, cycle)
                continue

            now = time.monotonic()
            if self.stopping.is_set() or cycle.recycled:
                # Covers a stop that came before the container was created
                self.stop_container()
            elif cycle.job_ended:
                if now > cycle.job_ended_at + EXIT_TIMEOUT:
                    self.stop_container()
            elif not cycle.listened:
                if now > deadline:
                    cycle.recycled = "The runner did not connect to GitHub in %d seconds." % start_timeout
            elif next_check is None:
                next_check = now + HEALTH_FIRST
            elif now >= next_check and runner_id:
                state = self.check_health(session, runner_id)
                missed = missed + 1 if state in ("offline", "missing") else 0
                next_check = time.monotonic() + (HEALTH_RECHECK if missed else HEALTH_INTERVAL)
                if missed >= 2 and self.status["phase"] in ("idle", "reconnecting"):
                    cycle.recycled = "GitHub lists the runner as %s: starting a new one." % state
        proc.stdout.close()
        return cycle, proc.wait()

    def failure_message(self, cycle, code):
        if cycle.recycled:
            message = cycle.recycled
        elif code == 7:
            message = (
                "GitHub no longer accepts this version of the runner. Update the module."
            )
        elif code == 137:
            message = "The runner container was killed: the memory limit may be too low."
        elif cycle.listened:
            message = "The runner stopped before it took a job."
        else:
            message = "The runner did not start."
        if cycle.tail:
            message += " Last output: " + " / ".join(cycle.tail)
        return message

    def run_cycle(self):
        self.status.update(phase="connecting", message="", job=None, github_status="unknown")
        try:
            session, record = api.mint_jit_config(self.state_dir, self.slot)
        except api.GitHubError as exc:
            self.fail(str(exc), exc.code)
            return
        runner_id = record["runner_id"]
        self.status.update(
            runner_name=record["last_runner_name"],
            registration={k: record[k] for k in ("runner_id", "github_url", "module_id")},
        )
        log("Registered runner %s for %s" % (record["last_runner_name"], session.info["url"]))

        cycle, code, error = Cycle(), 0, ""
        try:
            env = dict(os.environ)
            env.update(conf.load_environment(self.state_dir))
            settings = conf.display_settings(env)
            depcache = None
            if settings["dependency_cache"]:
                depcache = conf.depcache_mountpoint(PODMAN)
                conf.prepare_depcache_binds(depcache, self.slot)
            image = str(env.get("GITHUB_RUNNER_APP_IMAGE") or env.get("GITHUB_RUNNER_IMAGE") or "").strip()
            build_volume, buildcache = conf.prepare_buildcache_volume(self.slot, PODMAN, image)
            if build_volume != conf.slot_volume(conf.BUILD_VOLUME, self.slot):
                log("WARNING: using recovery build cache volume %s for slot %d" % (
                    build_volume, self.slot))
            args, warnings = build_podman_args(
                env, self.runtime_dir, self.state_dir, delegated_controllers(), selinux_enabled(),
                self.slot, depcache, buildcache, build_volume,
            )
            self.status.update(warnings=warnings)
            for warning in warnings:
                log("WARNING: %s: this node does not delegate the cgroup controller" % warning)
            if not self.stopping.is_set():
                packages = settings["extra_packages"]
                cycle, code = self.run_container(
                    args, session, runner_id, START_TIMEOUT_PACKAGES if packages else START_TIMEOUT
                )
        except (OSError, RuntimeError) as exc:
            error = "Cannot run the runner container: %s" % exc

        if cycle.job_started and not cycle.job_ended:
            self.status.job_finished("Interrupted")
        if not cycle.job_ended:
            self.unregister(session, runner_id)
        # A runner that connects and dies at once is still a failure
        if cycle.job_ended or (
            cycle.listened and time.monotonic() - cycle.listened_at > STABLE_AFTER
        ):
            self.failures = 0
        if self.stopping.is_set() or cycle.job_ended:
            return
        self.fail(error or self.failure_message(cycle, code))

    def run(self):
        notify("READY=1")
        self.status.update(phase="starting")
        self.remove_leftover()
        while not self.stopping.is_set():
            try:
                self.run_cycle()
            except Exception as exc:  # noqa: BLE001 - the runner must come back
                self.fail("Unexpected error: %s: %s" % (type(exc).__name__, exc))
        notify("STOPPING=1")
        if self.stopper is not None:
            self.stopper.wait()
        self.status.update(phase="stopped", message="", job=None, next_retry_at="")


def main(argv):
    runtime_dir = argv[1] if len(argv) > 1 else os.environ.get(
        "XDG_RUNTIME_DIR", "/run/user/%d" % os.geteuid()
    )
    slot = int(argv[3]) if len(argv) > 3 else 1
    if slot not in conf.all_slots():
        log("Invalid slot: %d" % slot)
        return 2
    supervisor = Supervisor(runtime_dir, argv[2] if len(argv) > 2 else conf.state_dir(), slot)
    signal.signal(signal.SIGTERM, supervisor.request_stop)
    signal.signal(signal.SIGINT, supervisor.request_stop)
    supervisor.run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
