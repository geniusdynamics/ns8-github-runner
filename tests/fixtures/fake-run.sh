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
result=Failed
mkdir -p /home/runner/_work/_temp && touch /home/runner/_work/_tool/ci && result=Succeeded
# Once: build and run images inside the job, like the build script of a module
log=/home/runner/_work/_tool/build.log
if [ ! -e "$log" ]; then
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
        echo BUILD-OK
    ' > "$log" 2>&1 || result=Failed
fi
# Interruptible, like the runner
sleep 8 & wait $!
echo "$(now): Job ci probe completed with result: ${result}"
