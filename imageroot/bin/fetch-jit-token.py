#!/usr/bin/env python3

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Register one single-use runner and write state/ephemeral.env.

The runner supervisor does this by itself before each job. This command does
the same step alone, to check credentials from a shell or from the tests:

    runagent -m github-runner1 fetch-jit-token.py

On failure the error is written to state/last-error and the exit code is 1.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pypkg"))
import github_runner_api as api  # noqa: E402
import github_runner_conf as conf  # noqa: E402


def main(argv):
    base = conf.state_dir(argv[1] if len(argv) > 1 and argv[1] else None)
    try:
        # Drop the previous single-use configuration before calling GitHub
        conf.ensure_ephemeral(base, truncate=True)
        session, record = api.mint_jit_config(base)
    except (api.GitHubError, OSError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        try:
            conf.write_private_text(base / "last-error", "%s\n" % exc)
        except OSError:
            pass
        return 1
    (base / "last-error").unlink(missing_ok=True)
    print(
        "Registered ephemeral runner %s for %s"
        % (record["last_runner_name"], session.info["url"]),
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
