#!/usr/bin/env python3

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Exec the ephemeral GitHub Actions runner container with this instance's limits.

Called by systemd as:
    run-runner.py RUNTIME_DIR STATE_DIR CIDFILE

Uses os.execv so podman replaces this process as the unit's main process and
receives NOTIFY_SOCKET directly (--sdnotify=conmon). The single-use JIT
configuration is passed only through the 0600 file state/ephemeral.env,
which ExecStartPre ensures exists before this process runs.
"""

import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "pypkg"))
import github_runner_conf as conf  # noqa: E402


def runner_image(env):
    image = (
        env.get("GITHUB_RUNNER_APP_IMAGE")
        or env.get("GITHUB_RUNNER_IMAGE")
        or ""
    ).strip()
    if not image:
        raise RuntimeError(
            "GITHUB_RUNNER_APP_IMAGE is not set; the module image environment "
            "is incomplete"
        )
    return image


def build_podman_args(env, runtime_dir, state_dir, cidfile=None):
    state_dir = Path(state_dir)
    runtime_dir = str(runtime_dir)
    ephemeral = state_dir / "ephemeral.env"
    if not ephemeral.is_file():
        raise RuntimeError(
            "Missing %s; the systemd ExecStartPre step must create it before podman runs"
            % ephemeral
        )
    if cidfile is None:
        cidfile = os.path.join(runtime_dir, "github-runner.ctr-id")

    args = [
        "/usr/bin/podman",
        "run",
        "--cidfile=%s" % cidfile,
        "--cgroups=no-conmon",
        "--rm",
        "--init",
        "--sdnotify=conmon",
        "--replace",
        "--name=github-runner",
        # Map the container's runner user (UID 1000) to the module user so
        # named volumes and (when enabled) the rootless podman.sock are owned
        # by the process without root.
        "--userns=keep-id:uid=1000,gid=1000",
        "--user=1000",
        "--env-file=%s" % ephemeral,
        "--env=RUNNER_TOOL_CACHE=/home/runner/_work/_tool",
        "--env=CACHE_MAX_GB=%s" % (env.get("CACHE_MAX_GB") or conf.DEFAULT_CACHE_MAX_GB),
        "--volume=runner-cache:/home/runner/_work/_tool:Z",
        "--volume=runner-buildcache:/home/runner/.buildx-cache:Z",
    ]

    memory = str(env.get("JOB_MEMORY_LIMIT") or "").strip()
    if memory:
        args.append("--memory=%s" % memory)
    cpu = str(env.get("JOB_CPU_LIMIT") or "").strip()
    if cpu:
        args.append("--cpus=%s" % cpu)
    try:
        shm = int(env.get("SHM_SIZE_MB") or conf.DEFAULT_SHM_SIZE_MB)
    except (TypeError, ValueError):
        shm = conf.DEFAULT_SHM_SIZE_MB
    args.append("--shm-size=%sm" % shm)

    if conf.parse_bool(env.get("EXPOSE_PODMAN_SOCKET"), False):
        args.extend([
            "--volume=%s/podman/podman.sock:/var/run/docker.sock" % runtime_dir,
            # Required on SELinux nodes to allow connecting to the mounted
            # rootless socket. The container stays inside the module user's
            # rootless user namespace.
            "--security-opt=label=disable",
            "--env=DOCKER_HOST=unix:///var/run/docker.sock",
        ])

    args.append(runner_image(env))
    return args


def main(argv):
    runtime_dir = argv[1] if len(argv) > 1 else os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.geteuid())
    state_dir = argv[2] if len(argv) > 2 else str(conf.state_dir())
    cidfile = argv[3] if len(argv) > 3 else None
    env = dict(os.environ)
    env.update(conf.load_environment(state_dir))
    try:
        args = build_podman_args(env, runtime_dir, state_dir, cidfile)
    except RuntimeError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    os.execv(args[0], args)
    return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv))
