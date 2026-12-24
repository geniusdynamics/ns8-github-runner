#!/bin/bash
#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Stands in for run.sh of the GitHub runner in the QEMU test: it prints the
# same lines and needs the same access to the workspace.

now() { date -u "+%Y-%m-%d %H:%M:%SZ"; }

[ "$1" = --jitconfig ] && [ -n "$2" ] || exit 1
echo "Current runner version: '0.0.0'"
echo "$(now): Listening for Jobs"
sleep 1
echo "$(now): Running job: ci probe"
result=Succeeded
mkdir -p /home/runner/_work/_temp && touch /home/runner/_work/_tool/ci
tools=/home/runner/_work/_tool

# Environment of the runner container: private XDG_RUNTIME_DIR, TMPDIR on the
# build cache, 1500-byte MTU and PMTU probing on the job's own network.
{
    bad=0
    if [ -n "${XDG_RUNTIME_DIR:-}" ] && [ -d "$XDG_RUNTIME_DIR" ] && [ -w "$XDG_RUNTIME_DIR" ] \
        && [ "$(stat -c %a "$XDG_RUNTIME_DIR")" = 700 ]; then echo XDG-OK; else echo XDG-BAD; bad=1; fi
    if [ "${TMPDIR:-}" = /home/runner/.buildx-cache/tmp ] && [ -w "$TMPDIR" ]; then echo TMPDIR-OK; else echo TMPDIR-BAD; bad=1; fi
    if [ "$(cat /proc/sys/net/ipv4/tcp_mtu_probing)" = 1 ]; then echo MTU-PROBING-OK; else echo MTU-PROBING-BAD; bad=1; fi
    mtu_bad=0
    for i in /sys/class/net/*; do
        [ "${i##*/}" = lo ] && continue
        echo "mtu ${i##*/}=$(cat "$i/mtu")"
        [ "$(cat "$i/mtu")" = 1500 ] || mtu_bad=1
    done
    if [ "$mtu_bad" = 0 ]; then echo MTU-OK; else echo MTU-BAD; bad=1; fi
    [ "$bad" = 0 ]
} > "$tools/job-env.log" 2>&1 || result=Failed

# Once: build and run images inside the job, like the build script of a module
log="$tools/build.log"
first=0
[ ! -e "$log" ] && first=1
if [ "$first" = 1 ]; then
    cd /home/runner/_work/_temp && echo hello > file.txt
    bash -exc '
        base=quay.io/prometheus/busybox:latest
        c=$(buildah from scratch)
        buildah add "$c" file.txt /file.txt
        buildah commit "$c" localhost/module
        buildah from --name builder -v "$PWD:/usr/src:Z" "$base"
        buildah run --workingdir=/usr/src builder sh -c "cat file.txt > built.txt && chown 33:33 built.txt"
        test -s built.txt
        printf "FROM $base\\nCOPY file.txt /f\\nRUN chown 1234:1234 /f\\n" > Containerfile
        podman build -t localhost/app .
        test "$(podman run --rm localhost/app cat /f)" = hello
        sdkmanager --version
        # Buildah cache mount: seed it from the persistent npm cache of the job
        mkdir -p "$HOME/.npm/_cacache" && echo seeded > "$HOME/.npm/_cacache/qemu-seed"
        ns8-runner-prepare-build
        printf "FROM $base\\nRUN --mount=type=cache,target=/root/.npm sh -c \"test -f /root/.npm/_cacache/qemu-seed && echo NPM-SEEDED > /npm-seeded\"\\n" > Containerfile.npm
        podman build -t localhost/npmseed -f Containerfile.npm .
        test "$(podman run --rm localhost/npmseed cat /npm-seeded)" = NPM-SEEDED
        echo BUILD-OK
    ' > "$log" 2>&1 || result=Failed
fi

# The second job: images, the Buildah cache and a clean container list persist
# in the nested Podman/Buildah store and TMPDIR, all on the build cache volume.
if [ "$first" = 0 ] && [ ! -e "$tools/store-check.log" ]; then
    bash -exc '
        # Containers left by the first job are removed before this one starts
        test -z "$(podman ps -a -q)"
        test -z "$(buildah containers -q)"
        podman image exists localhost/app
        podman image exists virtual/no-such-image 2>/dev/null && exit 1
        test -f "$TMPDIR/buildah-cache-$(id -u)/root/.npm/_cacache/qemu-seed"
        cd /home/runner/_work/_temp
        printf "FROM localhost/npmseed\\nRUN --mount=type=cache,target=/root/.npm sh -c \"test -f /root/.npm/_cacache/qemu-seed && echo NPM-CACHE-PERSISTED > /cache-kept\"\\n" > Containerfile.reuse
        podman build --pull=never -t localhost/npmseed2 -f Containerfile.reuse .
        test "$(podman run --rm localhost/npmseed2 cat /cache-kept)" = NPM-CACHE-PERSISTED
        # Nested podman and buildah share the job network namespace
        test "$(podman run --rm --network host localhost/app cat /f)" = hello
        echo STORE-OK
    ' > "$tools/store-check.log" 2>&1 || result=Failed
fi

# Interruptible, like the runner
sleep 8 & wait $!
echo "$(now): Job ci probe completed with result: ${result}"
