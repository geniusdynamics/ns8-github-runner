#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""GitHub REST API client of the NS8 GitHub Actions runner module.

Everything that talks to GitHub lives here: authentication (fine-grained PAT
or GitHub App), JIT runner registration and removal, the connection check, and
the GitHub App manifest flow that creates an App with one click.

Only the Python standard library and the host openssl command are used.
Error messages never contain a token or a private key.
"""

import base64
import json
import os
import re
import secrets as pysecrets
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid

import github_runner_conf as conf

API_VERSION = "2022-11-28"
USER_AGENT = "ns8-github-runner"
REQUEST_TIMEOUT = 20

PROJECT_URL = "https://github.com/geniusdynamics/ns8-github-runner"
# GitHub refuses App names longer than this
APP_NAME_MAX = 34
# GitHub accepts the manifest code for one hour
SETUP_TTL = 3600
CALLBACK_PAGE = "github-app-callback.html"


class GitHubError(Exception):
    """A failed GitHub operation, with a message fit for the administrator."""

    def __init__(self, message, status=0, code="github_error"):
        super().__init__(message)
        self.status = status
        self.code = code


# Name used by the first release
FetchError = GitHubError


# --- HTTP -------------------------------------------------------------------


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
            "GitHub refused the request (HTTP 403)%s. Check the permissions of the "
            "token or GitHub App: repository runners need the repository permission "
            "Administration: Read & Write, organization runners need the "
            "organization permission Self-hosted runners: Read & Write." % suffix
        )
    if status == 404:
        return (
            "GitHub target not found (HTTP 404)%s. Check the repository or "
            "organization URL, and that the token or GitHub App can access it." % suffix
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
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise GitHubError(format_http_error(exc.code, url, body), status=exc.code)
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise GitHubError(
            "Cannot reach GitHub API at %s: %s" % (url, reason), code="github_unreachable"
        )
    except (TimeoutError, socket.timeout):
        raise GitHubError("Timed out calling GitHub API at %s" % url, code="github_unreachable")
    except OSError as exc:
        raise GitHubError(
            "Network error calling GitHub API at %s: %s" % (url, exc), code="github_unreachable"
        )
    if not body.strip():
        return {}
    try:
        return json.loads(body)
    except ValueError:
        raise GitHubError("GitHub API returned a non-JSON response")


# --- Authentication ---------------------------------------------------------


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
        raise GitHubError("openssl is required to sign the GitHub App JWT but was not found")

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
            raise GitHubError("Cannot sign the GitHub App JWT: %s" % detail[:200])
        signature = proc.stdout
    finally:
        try:
            os.unlink(key_path)
        except OSError:
            pass
    return "%s.%s.%s" % (header, claims, b64url(signature))


class Session:
    """Authenticated access to one runner target.

    It keeps its own copy of the credentials, so the supervisor can still
    remove a runner it registered after the settings have been changed.
    """

    def __init__(self, env, secrets):
        info, url_err = conf.normalize_github_url(env.get("GITHUB_URL", ""))
        if url_err or info is None:
            raise GitHubError(
                "The configured GitHub URL is missing or invalid (%s). Save the "
                "module settings again." % (url_err or "invalid_github_url"),
                code="invalid_github_url",
            )
        self.info = info
        self.api = conf.api_base_for(info)
        self.auth_mode = str(env.get("AUTH_MODE") or "pat").strip().lower()
        self._bearer = ""
        self._bearer_until = 0.0
        if self.auth_mode == "pat":
            self._pat = conf.clean_token(secrets.get("GITHUB_PAT", ""))
            if not self._pat:
                raise GitHubError(
                    "No GitHub PAT is configured. Save a fine-grained PAT in the "
                    "module settings.",
                    code="not_configured",
                )
        elif self.auth_mode == "app":
            self.app_id = str(env.get("GITHUB_APP_ID") or "").strip()
            self.installation_id = str(env.get("GITHUB_APP_INSTALLATION_ID") or "").strip()
            self._key = conf.decode_private_key(secrets)
            if not self.app_id or not self._key:
                raise GitHubError(
                    "GitHub App credentials are incomplete. Create the App from the "
                    "module settings, or set its App ID and private key.",
                    code="not_configured",
                )
        else:
            raise GitHubError("Unsupported AUTH_MODE: %s" % self.auth_mode)

    # -- GitHub App

    def app_jwt(self):
        return generate_app_jwt(self.app_id, self._key)

    def app_info(self):
        """Return the App itself: proves that App ID and private key match."""
        return request_json("GET", self.api + "/app", token=self.app_jwt())

    def find_installation(self):
        """Look up the installation of the App on the runner target."""
        parts = self.info["segments"]
        if self.info["scope"] == "organization":
            path = "/orgs/%s/installation" % parts[0]
        else:
            path = "/repos/%s/%s/installation" % (parts[0], parts[1])
        try:
            found = request_json("GET", self.api + path, token=self.app_jwt())
        except GitHubError as exc:
            if exc.status == 404:
                raise GitHubError(
                    "The GitHub App is not installed on %s yet. Install it from the "
                    "module settings; the runner connects by itself afterwards."
                    % "/".join(parts),
                    status=404,
                    code="app_not_installed",
                )
            raise
        return str(found.get("id") or "")

    def _installation_token(self, installation_id):
        resp = request_json(
            "POST",
            "%s/app/installations/%s/access_tokens" % (self.api, installation_id),
            token=self.app_jwt(),
            payload={},
        )
        token = str(resp.get("token") or "").strip()
        if not token:
            raise GitHubError("GitHub App installation token response did not contain a token")
        return token

    # -- requests on the runner target

    def bearer(self):
        if self.auth_mode == "pat":
            return self._pat
        if self._bearer and time.time() < self._bearer_until:
            return self._bearer
        token = ""
        if self.installation_id:
            try:
                token = self._installation_token(self.installation_id)
            except GitHubError as exc:
                # A stale ID (App reinstalled) must not stop the runner: ask
                # GitHub for the current installation instead.
                if exc.status != 404:
                    raise
        if not token:
            token = self._installation_token(self.find_installation())
        # Installation tokens last one hour
        self._bearer = token
        self._bearer_until = time.time() + 50 * 60
        return token

    def call(self, method, path, payload=None):
        return request_json(method, self.api + path, token=self.bearer(), payload=payload)

    def runners_path(self):
        return conf.runners_path_for(self.info)

    def delete_runner(self, runner_id):
        """Remove a runner registration; an already removed one is fine."""
        try:
            self.call("DELETE", "%s/%d" % (self.runners_path(), int(runner_id)))
        except GitHubError as exc:
            if exc.status != 404:
                raise

    def runner_state(self, runner_id):
        """Return online, offline or missing for a registered runner."""
        try:
            found = self.call("GET", "%s/%d" % (self.runners_path(), int(runner_id)))
        except GitHubError as exc:
            if exc.status == 404:
                return "missing"
            raise
        return "online" if found.get("status") == "online" else "offline"

    def register_runner(self, name, labels, group_id):
        resp = self.call(
            "POST",
            self.runners_path() + "/generate-jitconfig",
            payload={
                "name": name,
                "runner_group_id": group_id,
                "labels": labels,
                "work_folder": "_work",
            },
        )
        encoded = str(resp.get("encoded_jit_config") or "").strip()
        if not encoded:
            raise GitHubError("GitHub JIT configuration response did not contain encoded_jit_config")
        runner = resp.get("runner") or {}
        return encoded, int(runner.get("id") or 0)


def open_session(base):
    env = dict(os.environ)
    env.update(conf.load_environment(base))
    return Session(env, conf.load_secrets(base)), env


# --- JIT runner registration ------------------------------------------------


def mint_jit_config(base, slot=1):
    """Register a single-use runner and write state/ephemeral.env (0600).

    Slots after the first have their own files, see conf.slot_file().

    Returns (session, record): the session that owns the registration and a
    record with runner_id and runner_name.
    """
    session, env = open_session(base)
    try:
        labels = conf.normalize_labels(env.get("RUNNER_LABELS", conf.DEFAULT_LABELS))
    except ValueError:
        raise GitHubError("The configured runner labels are invalid")
    try:
        group_id = int(env.get("RUNNER_GROUP_ID", str(conf.DEFAULT_RUNNER_GROUP_ID)))
    except (TypeError, ValueError):
        group_id = conf.DEFAULT_RUNNER_GROUP_ID
    if group_id < 1:
        raise GitHubError("RUNNER_GROUP_ID must be a positive integer")

    module_id = str(env.get("MODULE_ID") or "github-runner")
    name = "%s%s-%s" % (
        conf.runner_name_base(env, module_id, socket.gethostname()),
        "" if slot == 1 else "-s%d" % slot,
        uuid.uuid4().hex[:8],
    )
    encoded, runner_id = session.register_runner(name, labels, group_id)
    conf.write_private_envfile(conf.slot_file(base, conf.EPHEMERAL_FILE, slot), {"ENCODED_JIT_CONFIG": encoded})
    record = {
        "last_token_at": conf.utc_now(),
        "last_runner_name": name,
        "runner_id": runner_id,
        "module_id": module_id,
        "github_url": session.info["url"],
        "scope": session.info["scope"],
        "auth_mode": session.auth_mode,
    }
    conf.write_private_json(conf.slot_file(base, conf.JIT_STATUS_FILE, slot), record)
    return session, record


# --- Connection check -------------------------------------------------------


def owner_type(info):
    """Return User or Organization for the owner in the URL."""
    found = request_json("GET", "%s/users/%s" % (conf.api_base_for(info), info["segments"][0]))
    return "Organization" if found.get("type") == "Organization" else "User"


def require_runner_target(info):
    """GitHub has no account-level runners for personal accounts."""
    kind = owner_type(info)
    if info["scope"] == "organization" and kind == "User":
        raise GitHubError(
            "%s is a personal account. GitHub offers runners for repositories and "
            "organizations only: use the URL of a repository."
            % info["segments"][0],
            code="personal_account",
        )
    return kind


def app_links(info, app):
    """Links to the pages of an App, from its API representation."""
    slug = str(app.get("slug") or "")
    owner = app.get("owner") or {}
    web = conf.web_base_for(info)
    if not re.match(r"^[A-Za-z0-9._-]+$", slug):
        return {"slug": "", "install_url": "", "settings_url": ""}
    settings_path = "/settings/apps/" + slug
    login = str(owner.get("login") or "")
    if owner.get("type") == "Organization" and re.match(r"^[A-Za-z0-9._-]+$", login):
        settings_path = "/organizations/%s%s" % (login, settings_path)
    # GitHub Enterprise Server serves App pages under /github-apps/
    app_path = "/apps/" if conf.is_github_com(info) else "/github-apps/"
    return {
        "slug": slug,
        "install_url": "%s%s%s/installations/new" % (web, app_path, slug),
        "settings_url": web + settings_path,
    }


def check_connection(base):
    """Verify credentials, permissions and target; never raises GitHubError."""
    result = {
        "ok": False,
        "error": "",
        "message": "",
        "app": {"slug": "", "install_url": "", "settings_url": "", "installed": False},
        "online_runners": 0,
        "total_runners": 0,
        "warnings": [],
    }
    try:
        session, env = open_session(base)
        info = session.info
        if session.auth_mode == "app":
            result["app"].update(app_links(info, session.app_info()))
        try:
            require_runner_target(info)
        except GitHubError as exc:
            # The lookup is anonymous and rate limited: only its answer counts
            if exc.code == "personal_account":
                raise
        # Needs the same permission family that registering a runner needs
        listing = session.call("GET", session.runners_path() + "?per_page=100")
        result["app"]["installed"] = session.auth_mode == "app"
        runners = listing.get("runners") or []
        result["total_runners"] = int(listing.get("total_count") or len(runners))
        result["online_runners"] = sum(1 for r in runners if r.get("status") == "online")
        result["warnings"] = _target_warnings(session, env)
        result["ok"] = True
    except GitHubError as exc:
        result["error"] = exc.code
        result["message"] = str(exc)
    return result


def _target_warnings(session, env):
    """Conditions that leave jobs queued or expose the node; best effort."""
    warnings = []
    parts = session.info["segments"]

    def probe(path):
        try:
            return session.call("GET", path)
        except GitHubError:
            return {}

    if session.info["scope"] == "repository":
        repo = "/repos/%s/%s" % (parts[0], parts[1])
        if probe(repo).get("private") is False:
            warnings.append("public_repository")
        if probe(repo + "/actions/permissions").get("enabled") is False:
            warnings.append("actions_disabled")
    else:
        group_id = str(env.get("RUNNER_GROUP_ID") or conf.DEFAULT_RUNNER_GROUP_ID)
        group = probe("/orgs/%s/actions/runner-groups/%s" % (parts[0], group_id))
        if group.get("allows_public_repositories") is False:
            warnings.append("group_excludes_public")
        elif group.get("allows_public_repositories") is True:
            warnings.append("group_allows_public")
        if group.get("visibility") == "selected":
            warnings.append("group_selected_repositories")
    return warnings


# --- GitHub App manifest flow -----------------------------------------------


def build_app_setup(github_url, redirect_url, module_id):
    """Prepare the one-click App creation.

    Returns (form, setup): the form the browser posts to GitHub, and the record
    kept in the state directory to verify the callback.
    """
    info, err = conf.normalize_github_url(github_url)
    if err or info is None:
        raise GitHubError("Invalid GitHub URL", code=err or "invalid_github_url")
    if not re.match(r"^https?://[^\s?#]+/%s$" % re.escape(CALLBACK_PAGE), redirect_url or ""):
        raise GitHubError("Invalid redirect URL", code="invalid_redirect_url")
    kind = require_runner_target(info)
    owner = info["segments"][0]
    if info["scope"] == "organization":
        permissions = {"organization_self_hosted_runners": "write"}
    else:
        permissions = {"administration": "write"}

    # App names are unique on the whole of GitHub
    tail = "-" + pysecrets.token_hex(3)
    name = ("ns8-runner-" + owner)[: APP_NAME_MAX - len(tail)].rstrip("-") + tail
    state = pysecrets.token_urlsafe(32)
    manifest = {
        "name": name,
        "url": PROJECT_URL,
        "description": "Registers the NethServer 8 runner %s" % module_id,
        # The runner polls GitHub: no webhook is needed. GitHub wants a URL
        # even for an inactive hook.
        "hook_attributes": {"url": PROJECT_URL, "active": False},
        "redirect_url": redirect_url,
        "setup_url": redirect_url,
        "public": False,
        "default_permissions": permissions,
        "default_events": [],
    }
    path = "/settings/apps/new"
    if kind == "Organization":
        path = "/organizations/%s%s" % (owner, path)
    form = {
        "action_url": "%s%s?state=%s" % (conf.web_base_for(info), path, state),
        "manifest": json.dumps(manifest),
        "state": state,
        "app_name": name,
    }
    setup = {"state": state, "github_url": info["url"], "created_at": int(time.time())}
    return form, setup


def verify_app_setup(setup, state, now=None):
    """Return the runner target of a pending setup, or raise."""
    now = time.time() if now is None else now
    expected = str(setup.get("state") or "")
    if not expected or not pysecrets.compare_digest(expected.encode(), str(state or "").encode()):
        raise GitHubError(
            "This GitHub App callback does not belong to a setup started here.",
            code="invalid_state",
        )
    if now - float(setup.get("created_at") or 0) > SETUP_TTL:
        raise GitHubError("The GitHub App setup has expired. Start it again.", code="setup_expired")
    info, err = conf.normalize_github_url(setup.get("github_url"))
    if err or info is None:
        raise GitHubError("Invalid GitHub URL", code="invalid_github_url")
    return info


def convert_app_code(info, code):
    """Exchange the one-time manifest code for the App credentials."""
    if not re.match(r"^[A-Za-z0-9_-]{1,255}$", code or ""):
        raise GitHubError("Invalid GitHub App code", code="invalid_code")
    try:
        app = request_json(
            "POST", "%s/app-manifests/%s/conversions" % (conf.api_base_for(info), code), payload={}
        )
    except GitHubError as exc:
        if exc.status == 404:
            raise GitHubError(
                "GitHub does not recognize the App code: it was already used or it "
                "has expired. Start the setup again.",
                status=404,
                code="setup_expired",
            )
        raise
    if not app.get("id") or not conf.pem_is_valid_syntax(app.get("pem")):
        raise GitHubError("GitHub returned an incomplete App registration")
    return app
