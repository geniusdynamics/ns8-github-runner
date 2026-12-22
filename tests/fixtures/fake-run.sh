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
# Interruptible, like the runner
sleep 8 & wait $!
echo "$(now): Job ci probe completed with result: ${result}"
