#!/usr/bin/env python3

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Mint a single-use GitHub Actions JIT runner configuration.

Runs as systemd ExecStartPre before every ephemeral runner container start.
Reads non-secret settings from state/environment and credentials from the
0600 file state/passwords.env, calls the GitHub REST API and atomically
writes state/ephemeral.env (0600) with ENCODED_JIT_CONFIG=... so the
container can start with ./run.sh --jitconfig.

Supports personal access tokens and GitHub App installations.  On failure
the error (never containing a token or private key) is written to
state/last-error and the process exits non-zero, leaving ephemeral.env empty.
"""

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "pypkg"))
import github_runner_conf as conf  # noqa: E402

API_VERSION = "2022-11-28"
USER_AGENT = "ns8-github-runner"
REQUEST_TIMEOUT = 20


class FetchError(Exception):
    pass


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def generate_app_jwt(app_id, private_key_pem):
    """Create a short-lived RS256 GitHub App JWT using the openssl CLI."""
    now = int(time.time())
    header = b64url(
        json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    )
    claims = b64url(
        json.dumps(
            {"iat": now - 60, "exp": now + 540, "iss": str(app_id)},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = ("%s.%s" % (header, claims)).encode("ascii")

    openssl = shutil.which("openssl") or "/usr/bin/openssl"
    if not os.path.exists(openssl):
        raise FetchError("openssl is required to sign the GitHub App JWT but was not found")

    fd, key_path = tempfile.mkstemp(prefix="ns8-github-app-key-", suffix=".pem")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(private_key_pem)
        proc = subprocess.run(
            [openssl, "dgst", "-sha256", "-sign", key_path],
            input=signing_input,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", errors="replace").strip()
            raise FetchError("Cannot sign the GitHub App JWT: %s" % detail[:200])
        signature = proc.stdout
    finally:
        try:
            os.unlink(key_path)
        except OSError:
            pass
    return "%s.%s.%s" % (header, claims, b64url(signature))


def _json_message(body):
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError):
        return ""
    if isinstance(parsed, dict):
        msg = parsed.get("message") or parsed.get("errors") or ""
        if isinstance(msg, list):
            msg = "; ".join(str(x) for x in msg)
        return str(msg)[:400]
    return ""


def format_http_error(status, url, body):
    message = _json_message(body)
    suffix = (": " + message) if message else ""
    if status == 401:
        return (
            "GitHub authentication failed (HTTP 401)%s. Check the configured PAT "
            "or GitHub App credentials." % suffix
        )
    if status == 403:
        return (
            "GitHub refused the request (HTTP 403)%s. Check token permissions: a "
            "fine-grained PAT needs Administration: Read & Write for repository "
            "runners or Self-hosted runners: Read & Write for organization runners; "
            "a GitHub App needs Self-hosted runners: Read & Write." % suffix
        )
    if status == 404:
        return (
            "GitHub target not found (HTTP 404)%s. Check the repository or "
            "organization URL and, for GitHub Apps, that the App is installed on "
            "the target." % suffix
        )
    if status in (409, 422):
        return "GitHub rejected the runner configuration (HTTP %s)%s" % (status, suffix)
    return "GitHub API error (HTTP %s)%s" % (status, suffix)


def request_json(method, url, token=None, payload=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            if not body.strip():
                return {}
            try:
                return json.loads(body)
            except ValueError:
                raise FetchError("GitHub API returned a non-JSON response")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise FetchError(format_http_error(exc.code, url, body))
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise FetchError("Cannot reach GitHub API at %s: %s" % (url, reason))
    except (TimeoutError, socket.timeout):
        raise FetchError("Timed out calling GitHub API at %s" % url)
    except OSError as exc:
        raise FetchError("Network error calling GitHub API at %s: %s" % (url, exc))


def write_error(base, message):
    try:
        conf.write_private_text(base / "last-error", message.rstrip("\n") + "\n")
    except OSError:
        pass
    try:
        conf.ensure_ephemeral(base, truncate=True)
    except OSError:
        pass


def write_jit_status(base, payload):
    data = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    try:
        conf.write_private_text(base / "jit-status.json", data)
    except OSError as exc:
        print("WARNING: cannot write jit-status.json: %s" % exc, file=sys.stderr)


def fetch_jit_config(base):
    env = dict(os.environ)
    env.update(conf.load_environment(base))
    secrets = conf.load_secrets(base)

    info, url_err = conf.normalize_github_url(env.get("GITHUB_URL", ""))
    if url_err or info is None:
        raise FetchError(
            "The configured GitHub URL is missing or invalid (%s). Save the "
            "module settings again." % (url_err or "invalid_github_url")
        )
    api_base = conf.api_base_for(info)

    auth_mode = str(env.get("AUTH_MODE") or "pat").strip().lower()
    if auth_mode == "pat":
        bearer = conf.clean_token(secrets.get("GITHUB_PAT", ""))
        if not bearer:
            raise FetchError(
                "No GitHub PAT is configured. Save a fine-grained PAT in the "
                "module settings."
            )
    elif auth_mode == "app":
        app_id = str(env.get("GITHUB_APP_ID") or "").strip()
        installation_id = str(env.get("GITHUB_APP_INSTALLATION_ID") or "").strip()
        private_key = conf.decode_private_key(secrets)
        if not app_id or not installation_id or not private_key:
            raise FetchError(
                "GitHub App credentials are incomplete. Set the App ID, "
                "installation ID and private key in the module settings."
            )
        app_jwt = generate_app_jwt(app_id, private_key)
        token_resp = request_json(
            "POST",
            "%s/app/installations/%s/access_tokens" % (api_base, installation_id),
            token=app_jwt,
            payload={},
        )
        bearer = str(token_resp.get("token") or "").strip()
        if not bearer:
            raise FetchError("GitHub App installation token response did not contain a token")
    else:
        raise FetchError("Unsupported AUTH_MODE: %s" % auth_mode)

    try:
        labels = conf.normalize_labels(env.get("RUNNER_LABELS", conf.DEFAULT_LABELS))
    except ValueError:
        raise FetchError("The configured runner labels are invalid")
    try:
        runner_group_id = int(env.get("RUNNER_GROUP_ID", str(conf.DEFAULT_RUNNER_GROUP_ID)))
    except (TypeError, ValueError):
        runner_group_id = conf.DEFAULT_RUNNER_GROUP_ID
    if runner_group_id < 1:
        raise FetchError("RUNNER_GROUP_ID must be a positive integer")

    module_id = str(env.get("MODULE_ID") or "github-runner")
    base_name = conf.runner_name_base(env, module_id, socket.gethostname())
    unique_name = "%s-%s" % (base_name, uuid.uuid4().hex[:8])

    payload = {
        "name": unique_name,
        "runner_group_id": runner_group_id,
        "labels": labels,
        "work_folder": "_work",
    }
    endpoint = api_base + conf.jit_endpoint_for(info)
    jit_resp = request_json("POST", endpoint, token=bearer, payload=payload)
    encoded = str(jit_resp.get("encoded_jit_config") or "").strip()
    if not encoded:
        raise FetchError("GitHub JIT configuration response did not contain encoded_jit_config")

    conf.write_private_envfile(
        base / "ephemeral.env", {"ENCODED_JIT_CONFIG": encoded}
    )
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    write_jit_status(base, {
        "last_token_at": now,
        "last_runner_name": unique_name,
        "scope": info["scope"],
        "auth_mode": auth_mode,
    })
    last_error = base / "last-error"
    if last_error.exists():
        try:
            last_error.unlink()
        except OSError:
            pass
    print(
        "Minted ephemeral JIT runner configuration %s for %s (%s)"
        % (unique_name, info["url"], info["scope"]),
        file=sys.stderr,
    )


def main(argv):
    state_arg = argv[1] if len(argv) > 1 and argv[1] else None
    base = conf.state_dir(state_arg)
    try:
        base.mkdir(parents=True, exist_ok=True)
        # Clear any previous single-use token before calling GitHub.
        conf.ensure_ephemeral(base, truncate=True)
    except OSError as exc:
        print("ERROR: cannot prepare %s: %s" % (base, exc), file=sys.stderr)
        return 1
    try:
        fetch_jit_config(base)
        return 0
    except FetchError as exc:
        message = str(exc)
        write_error(base, message)
        print("ERROR: %s" % message, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        message = "Unexpected error fetching GitHub JIT configuration: %s" % exc
        write_error(base, message)
        print("ERROR: %s" % message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
