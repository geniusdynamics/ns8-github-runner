#!/usr/bin/env bash
#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Run by the runner when a job starts (ACTIONS_RUNNER_HOOK_JOB_STARTED).
#
# Holds a shared lock on the cache volume for as long as the job runs, so that
# neither the pruning of another slot nor the clear-cache action removes files
# that the job uses. A small background process keeps the lock; it ends with
# the job, at the latest when the container is removed.
#
# A failure of this hook would fail the job, so it never exits with an error.

lock="${DEPCACHE_DIR:-/home/runner/.depcache}/.lock"
[[ -e "${lock}" ]] || exit 0
exec 9< "${lock}" || exit 0
# Waits while the cache is being pruned or cleared
if ! flock -s -w 900 9; then
    echo "WARNING: the cache lock is busy; the job runs without it"
    exit 0
fi
# The sleeper inherits file descriptor 9 and with it the lock. It must not keep
# the output of this hook open, or the runner would wait for it.
setsid sleep infinity < /dev/null > /dev/null 2>&1 &

# The cache may have been emptied since this runner started
here="$(dirname "${BASH_SOURCE[0]}")"
# shellcheck source=caches.sh
source "${here}/caches.sh" && restore_cache_dirs && prepare_android_sdk
exit 0
