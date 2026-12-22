#!/usr/bin/env python3

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

import base64
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "imageroot" / "pypkg"))

import github_runner_api as api  # noqa: E402
import github_runner_conf as conf  # noqa: E402

FIXTURE_KEY = (ROOT / "tests" / "fixtures" / "test_app_key.pem").read_text(encoding="utf-8")
FETCH_SCRIPT = ROOT / "imageroot" / "bin" / "fetch-jit-token.py"
RUN_SCRIPT = ROOT / "imageroot" / "bin" / "run-runner.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MockGitHub:
    """In-memory GitHub REST API mock for JIT config requests."""

    def __init__(self, pat="good-pat", install_token="install-token-1"):
        self.pat = pat
        self.install_token = install_token
        self.requests = []
        self.installed = True
        self.owner_type = "Organization"
        self.next_id = 42
        self.runners = {}
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _record(self, method):
                path = urlsplit(self.path).path
                headers = {k.lower(): v for k, v in self.headers.items()}
                with outer.lock:
                    outer.requests.append({"method": method, "path": path, "headers": headers, "payload": None})
                return path, headers.get("authorization", "")

            def do_DELETE(self):
                path, _auth = self._record("DELETE")
                if outer.runners.pop(int(path.rsplit("/", 1)[1]), None) is None:
                    self._reply(404, {"message": "Not Found"})
                    return
                self.send_response(204)
                self.end_headers()

            def do_GET(self):
                path, auth = self._record("GET")
                path = path.replace("/api/v3", "", 1)
                tokens = ("Bearer " + outer.pat, "Bearer " + outer.install_token)
                if path.startswith("/users/"):
                    self._reply(200, {"login": path[7:], "type": outer.owner_type})
                elif path == "/app":
                    self._reply(200, {"id": 123456, "slug": "ns8-runner-x",
                                      "owner": {"login": "my-org", "type": "Organization"}})
                elif path.endswith("/installation") and outer.installed:
                    self._reply(200, {"id": 555})
                elif path.endswith("/actions/runners") and auth in tokens:
                    self._reply(200, {"total_count": len(outer.runners), "runners": list(outer.runners.values())})
                elif "/actions/runners/" in path and int(path.rsplit("/", 1)[1]) in outer.runners:
                    self._reply(200, outer.runners[int(path.rsplit("/", 1)[1])])
                elif path == "/repos/owner/repo":
                    self._reply(200, {"private": False})
                else:
                    self._reply(404, {"message": "Not Found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    payload = json.loads(raw or b"{}")
                except ValueError:
                    payload = None
                headers = {k.lower(): v for k, v in self.headers.items()}
                path = urlsplit(self.path).path
                with outer.lock:
                    outer.requests.append({
                        "method": "POST",
                        "path": path,
                        "headers": headers,
                        "payload": payload,
                    })
                auth = headers.get("authorization", "")
                if path.endswith("/conversions"):
                    if path != "/api/v3/app-manifests/good-code/conversions":
                        self._reply(404, {"message": "Not Found"})
                        return
                    self._reply(201, {"id": 123456, "slug": "ns8-runner-x", "pem": FIXTURE_KEY,
                                      "owner": {"login": "my-org", "type": "Organization"}})
                    return
                if "/app/installations/404/" in path:
                    self._reply(404, {"message": "Not Found"})
                    return
                if path.endswith("/access_tokens") and "/app/installations/" in path:
                    if not auth.startswith("Bearer "):
                        self._reply(401, {"message": "Bad credentials"})
                        return
                    jwt = auth[len("Bearer "):]
                    parts = jwt.split(".")
                    if len(parts) != 3:
                        self._reply(401, {"message": "invalid JWT"})
                        return
                    try:
                        hdr = json.loads(base64.urlsafe_b64decode(parts[0] + "=" * (-len(parts[0]) % 4)))
                        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
                    except Exception:
                        self._reply(401, {"message": "invalid JWT encoding"})
                        return
                    if hdr.get("alg") != "RS256" or claims.get("iss") != "123456":
                        self._reply(401, {"message": "invalid JWT claims"})
                        return
                    self._reply(201, {"token": outer.install_token})
                    return
                if "/actions/runners/generate-jitconfig" in path:
                    accepted = ("Bearer " + outer.pat, "Bearer " + outer.install_token)
                    if auth not in accepted:
                        if auth == "Bearer forbidden-pat":
                            self._reply(403, {"message": "Resource not accessible by integration"})
                        else:
                            self._reply(401, {"message": "Bad credentials"})
                        return
                    if not headers.get("x-github-api-version"):
                        self._reply(400, {"message": "missing API version header"})
                        return
                    with outer.lock:
                        runner = {"id": outer.next_id, "name": (payload or {}).get("name"), "status": "online"}
                        outer.runners[outer.next_id] = runner
                        outer.next_id += 1
                    self._reply(201, {
                        "runner": runner,
                        "encoded_jit_config": "ENCODED-JIT-CONFIG-VALUE",
                    })
                    return
                self._reply(404, {"message": "Not Found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self):
        host, port = self.server.server_address
        return "http://%s:%s" % (host, port)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def write_env(path, mapping):
    path.write_text("".join("%s=%s\n" % (k, v) for k, v in mapping.items()), encoding="utf-8")


class ConfigTests(unittest.TestCase):
    def test_normalize_url(self):
        info, err = conf.normalize_github_url("https://github.com/geniusdynamics/ns8-github-runner.git/")
        self.assertIsNone(err)
        self.assertEqual(info["url"], "https://github.com/geniusdynamics/ns8-github-runner")
        self.assertEqual(info["scope"], "repository")
        self.assertEqual(info["segments"], ["geniusdynamics", "ns8-github-runner"])
        info, err = conf.normalize_github_url("github.com/geniusdynamics")
        self.assertIsNone(err)
        self.assertEqual(info["url"], "https://github.com/geniusdynamics")
        self.assertEqual(info["scope"], "organization")
        info, err = conf.normalize_github_url("https://ghe.example.org:8443/owner/repo")
        self.assertIsNone(err)
        self.assertEqual(conf.api_base_for(info), "https://ghe.example.org:8443/api/v3")
        self.assertEqual(conf.jit_endpoint_for(info), "/repos/owner/repo/actions/runners/generate-jitconfig")
        for bad in ["", "https://github.com", "https://github.com/owner/repo/extra",
                    "http://example.org/owner/repo", "ftp://github.com/owner/repo",
                    "https://user:pass@github.com/owner/repo", "https://github.com/owner/repo?x=1"]:
            self.assertIsNotNone(conf.normalize_github_url(bad)[1], bad)
        info, err = conf.normalize_github_url("http://127.0.0.1:18402/org")
        self.assertIsNone(err)
        self.assertEqual(info["scope"], "organization")
        self.assertEqual(conf.api_base_for(info), "http://127.0.0.1:18402/api/v3")

    def test_labels(self):
        self.assertEqual(conf.normalize_labels("Linux, ns8 ,ns8"), ["self-hosted", "Linux", "ns8"])
        self.assertEqual(conf.normalize_labels(""), conf.DEFAULT_LABELS.split(","))
        self.assertEqual(conf.normalize_labels("self-hosted,linux"), ["self-hosted", "linux"])
        with self.assertRaises(ValueError):
            conf.normalize_labels("x" * 65)

    def test_build_config_pat_preserve_and_validation(self):
        request = {
            "github_url": "https://github.com/owner/repo",
            "auth_mode": "pat",
            "github_pat": "github_pat_secret",
            "runner_labels": "self-hosted, linux, ns8",
            "expose_podman_socket": False,
        }
        result = conf.build_config(request, {}, {})
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["env"]["GITHUB_URL"], "https://github.com/owner/repo")
        self.assertEqual(result["env"]["RUNNER_LABELS"], "self-hosted,linux,ns8")
        self.assertEqual(result["env"]["JOB_MEMORY_LIMIT"], "4g")
        self.assertEqual(result["env"]["EXPOSE_PODMAN_SOCKET"], "false")
        self.assertEqual(result["secrets"], {"GITHUB_PAT": "github_pat_secret"})
        self.assertTrue(conf.is_configured(result["env"], result["secrets"]))

        # Blank secret preserves saved token; changed fields apply
        result2 = conf.build_config({
            "github_url": "https://github.com/owner/repo",
            "auth_mode": "pat",
            "github_pat": "",
            "runner_labels": "self-hosted,linux,ns8,big",
            "cache_max_gb": 0,
            "expose_podman_socket": True,
        }, result["env"], result["secrets"])
        self.assertEqual(result2["errors"], [])
        self.assertEqual(result2["secrets"]["GITHUB_PAT"], "github_pat_secret")
        self.assertEqual(result2["env"]["RUNNER_LABELS"], "self-hosted,linux,ns8,big")
        self.assertEqual(result2["env"]["CACHE_MAX_GB"], "0")
        self.assertEqual(result2["env"]["EXPOSE_PODMAN_SOCKET"], "true")

        missing = conf.build_config({"github_url": "https://github.com/o/r", "auth_mode": "pat"}, {}, {})
        self.assertEqual(missing["errors"][0]["error"], "github_pat_required")

        bad = conf.build_config({
            "github_url": "http://example.org/o/r",
            "auth_mode": "pat",
            "github_pat": "supersecret-pat-xyz",
            "job_memory_limit": "4gb",
            "job_cpu_limit": "0",
            "shm_size_mb": 32,
            "cache_max_gb": -1,
        }, {}, {})
        codes = {e["field"]: e["error"] for e in bad["errors"]}
        self.assertEqual(codes.get("github_url"), "invalid_github_url")
        self.assertEqual(codes.get("job_memory_limit"), "invalid_memory_limit")
        self.assertEqual(codes.get("job_cpu_limit"), "invalid_cpu_limit")
        self.assertEqual(codes.get("shm_size_mb"), "invalid_shm_size")
        self.assertEqual(codes.get("cache_max_gb"), "invalid_cache_max_gb")
        self.assertNotIn("supersecret-pat-xyz", json.dumps(bad["errors"]))

    def test_build_config_app_mode(self):
        request = {
            "github_url": "https://github.com/myorg",
            "auth_mode": "app",
            "github_app_id": "123456",
            "github_app_installation_id": "789012",
            "github_app_private_key": FIXTURE_KEY,
        }
        result = conf.build_config(request, {}, {})
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["env"]["GITHUB_APP_ID"], "123456")
        self.assertEqual(result["env"]["GITHUB_APP_INSTALLATION_ID"], "789012")
        self.assertNotIn("GITHUB_PAT", result["secrets"])
        decoded = conf.decode_private_key(result["secrets"])
        self.assertIn("BEGIN PRIVATE KEY", decoded)
        self.assertTrue(conf.is_configured(result["env"], result["secrets"]))

        # Blank private key keeps saved key
        result2 = conf.build_config({
            "github_url": "https://github.com/myorg",
            "auth_mode": "app",
            "github_app_id": "123456",
            "github_app_installation_id": "789012",
            "github_app_private_key": "",
        }, result["env"], result["secrets"])
        self.assertEqual(result2["errors"], [])
        self.assertEqual(result2["secrets"]["GITHUB_APP_PRIVATE_KEY_B64"], result["secrets"]["GITHUB_APP_PRIVATE_KEY_B64"])

        missing = conf.build_config({"github_url": "https://github.com/myorg", "auth_mode": "app"}, {}, {})
        fields = {e["field"] for e in missing["errors"]}
        self.assertEqual(fields, {"github_app_id", "github_app_private_key"})

        invalid_key = conf.build_config({
            "github_url": "https://github.com/myorg",
            "auth_mode": "app",
            "github_app_id": "1",
            "github_app_installation_id": "2",
            "github_app_private_key": "not a key",
        }, {}, {})
        self.assertEqual(invalid_key["errors"][0]["error"], "invalid_private_key")

    def test_prepare_state_permissions_and_truncate(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "ephemeral.env").write_text("ENCODED_JIT_CONFIG=OLD\n")
            os.chmod(base / "ephemeral.env", 0o644)
            (base / "last-error").write_text("boom\n")
            conf.prepare_state(base)
            self.assertEqual(oct(os.stat(base / "ephemeral.env").st_mode & 0o777), "0o600")
            self.assertEqual((base / "ephemeral.env").read_text(), "")
            self.assertEqual(oct(os.stat(base / "passwords.env").st_mode & 0o777), "0o600")
            self.assertFalse((base / "last-error").exists())

    def test_display_settings_defaults_and_invalid_values(self):
        d = conf.display_settings({})
        self.assertEqual(d["auth_mode"], "pat")
        self.assertEqual(d["runner_labels"], conf.DEFAULT_LABELS)
        self.assertEqual(d["job_memory_limit"], "4g")
        self.assertEqual(d["job_cpu_limit"], "2")
        self.assertEqual(d["shm_size_mb"], 512)
        self.assertEqual(d["cache_max_gb"], 15)
        d2 = conf.display_settings({"GITHUB_URL": "https://github.com/o/r", "AUTH_MODE": "app", "SHM_SIZE_MB": "nope"})
        self.assertEqual(d2["scope"], "repository")
        self.assertEqual(d2["auth_mode"], "app")
        self.assertEqual(d2["shm_size_mb"], 512)


class FetchJitTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockGitHub()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.mock.stop()
        self.tmp.cleanup()

    def run_fetch(self, env_vars=None, secrets=None):
        base = self.base
        envmap = {
            "GITHUB_URL": self.mock.base + "/owner/repo",
            "AUTH_MODE": "pat",
            "RUNNER_LABELS": "self-hosted,linux,x64,ns8",
            "RUNNER_GROUP_ID": "1",
            "MODULE_ID": "github-runner1",
        }
        if env_vars:
            envmap.update(env_vars)
        write_env(base / "environment", envmap)
        write_env(base / "passwords.env", secrets if secrets is not None else {"GITHUB_PAT": "good-pat"})
        os.chmod(base / "passwords.env", 0o600)
        run_env = dict(os.environ)
        for key in list(run_env):
            if key.startswith("GITHUB_") or key.startswith("RUNNER_") or key in ("AUTH_MODE", "MODULE_ID"):
                run_env.pop(key, None)
        return subprocess.run(
            [sys.executable, str(FETCH_SCRIPT), str(base)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=run_env,
            timeout=30,
        )

    def test_pat_repository_jit_config(self):
        proc = self.run_fetch()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        eph = self.base / "ephemeral.env"
        self.assertEqual(oct(os.stat(eph).st_mode & 0o777), "0o600")
        self.assertEqual(eph.read_text(), "ENCODED_JIT_CONFIG=ENCODED-JIT-CONFIG-VALUE\n")
        self.assertFalse((self.base / "last-error").exists())
        reqs = self.mock.requests
        self.assertEqual(len(reqs), 1)
        req = reqs[0]
        self.assertEqual(req["path"], "/api/v3/repos/owner/repo/actions/runners/generate-jitconfig")
        self.assertEqual(req["headers"]["authorization"], "Bearer good-pat")
        self.assertEqual(req["headers"]["x-github-api-version"], "2022-11-28")
        payload = req["payload"]
        self.assertEqual(payload["runner_group_id"], 1)
        self.assertEqual(payload["labels"], ["self-hosted", "linux", "x64", "ns8"])
        self.assertEqual(payload["work_folder"], "_work")
        self.assertTrue(payload["name"].startswith("github-runner1-"))
        self.assertEqual(len(payload["name"].rsplit("-", 1)[1]), 8)
        status = json.loads((self.base / "jit-status.json").read_text())
        self.assertEqual(status["last_runner_name"], payload["name"])
        self.assertEqual(status["scope"], "repository")

    def test_pat_organization_jit_config(self):
        proc = self.run_fetch({"GITHUB_URL": self.mock.base + "/my-org"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.mock.requests[0]["path"], "/api/v3/orgs/my-org/actions/runners/generate-jitconfig")
        status = json.loads((self.base / "jit-status.json").read_text())
        self.assertEqual(status["scope"], "organization")

    def test_app_installation_jwt_and_jit_config(self):
        key_b64 = base64.b64encode(FIXTURE_KEY.encode()).decode()
        proc = self.run_fetch(
            env_vars={
                "GITHUB_URL": self.mock.base + "/my-org",
                "AUTH_MODE": "app",
                "GITHUB_APP_ID": "123456",
                "GITHUB_APP_INSTALLATION_ID": "789012",
            },
            secrets={"GITHUB_APP_PRIVATE_KEY_B64": key_b64},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        paths = [r["path"] for r in self.mock.requests]
        self.assertEqual(paths[0], "/api/v3/app/installations/789012/access_tokens")
        self.assertEqual(paths[1], "/api/v3/orgs/my-org/actions/runners/generate-jitconfig")
        self.assertEqual(self.mock.requests[1]["headers"]["authorization"], "Bearer install-token-1")
        eph = self.base / "ephemeral.env"
        self.assertIn("ENCODED_JIT_CONFIG=", eph.read_text())
        self.assertNotIn("install-token-1", eph.read_text())

    def test_auth_failure_writes_error_and_empty_ephemeral(self):
        proc = self.run_fetch(secrets={"GITHUB_PAT": "bad-pat"})
        self.assertNotEqual(proc.returncode, 0)
        err = (self.base / "last-error").read_text()
        self.assertIn("HTTP 401", err)
        self.assertIn("authentication failed", err)
        self.assertNotIn("bad-pat", err)
        eph = self.base / "ephemeral.env"
        self.assertEqual(eph.read_text(), "")
        self.assertEqual(oct(os.stat(eph).st_mode & 0o777), "0o600")

    def test_permission_error_mentions_required_permissions(self):
        proc = self.run_fetch(secrets={"GITHUB_PAT": "forbidden-pat"})
        self.assertNotEqual(proc.returncode, 0)
        err = (self.base / "last-error").read_text()
        self.assertIn("HTTP 403", err)
        self.assertIn("Administration: Read & Write", err)
        self.assertIn("Self-hosted runners: Read & Write", err)

    def test_runner_name_unique_per_call(self):
        self.assertEqual(self.run_fetch().returncode, 0)
        self.assertEqual(self.run_fetch().returncode, 0)
        names = [r["payload"]["name"] for r in self.mock.requests]
        self.assertEqual(len(names), 2)
        self.assertNotEqual(names[0], names[1])


class RunRunnerTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("run_runner", RUN_SCRIPT)
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        (self.state / "ephemeral.env").write_text("ENCODED_JIT_CONFIG=abc\n")
        os.chmod(self.state / "ephemeral.env", 0o600)

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_args_default_and_socket_enabled(self):
        env = {
            "GITHUB_RUNNER_APP_IMAGE": "ghcr.io/geniusdynamics/github-runner-app:v1",
            "CACHE_MAX_GB": "15",
            "JOB_MEMORY_LIMIT": "4g",
            "JOB_CPU_LIMIT": "2",
            "SHM_SIZE_MB": "512",
            "EXPOSE_PODMAN_SOCKET": "false",
        }
        args, warnings = self.mod.build_podman_args(env, "/run/user/1005", self.state, {"cpu", "memory"})
        self.assertEqual(warnings, [])
        self.assertEqual(args[0], "/usr/bin/podman")
        self.assertIn("--userns=keep-id:uid=1000,gid=1000", args)
        self.assertIn("--user=1000", args)
        self.assertIn("--log-driver=none", args)
        # The init of the node cannot run with the SELinux type set below
        self.assertNotIn("--init", args)
        self.assertIn("--env-file=%s" % (self.state / "ephemeral.env"), args)
        self.assertIn("--env=CACHE_MAX_GB=15", args)
        self.assertIn("--memory=4g", args)
        self.assertIn("--cpus=2", args)
        self.assertIn("--shm-size=512m", args)
        self.assertIn("--volume=runner-cache:/home/runner/_work/_tool:z", args)
        self.assertIn("--volume=runner-buildcache:/home/runner/.buildx-cache:z", args)
        self.assertIn("--volume=/home/runner/.local/share/containers", args)
        self.assertFalse(any(a.startswith("--security-opt") for a in args))
        args, _warnings = self.mod.build_podman_args(env, "/run/user/1005", self.state, None, True)
        self.assertIn("--security-opt=label=type:container_engine_t", args)
        self.assertEqual(args[-1], "ghcr.io/geniusdynamics/github-runner-app:v1")

        env["EXPOSE_PODMAN_SOCKET"] = "true"
        env["JOB_MEMORY_LIMIT"] = ""
        env["JOB_CPU_LIMIT"] = ""
        args2, _warnings = self.mod.build_podman_args(env, "/run/user/1005", self.state)
        self.assertIn("--volume=/run/user/1005/podman/podman.sock:/var/run/docker.sock", args2)
        self.assertIn("--security-opt=label=disable", args2)
        self.assertIn("--env=DOCKER_HOST=unix:///var/run/docker.sock", args2)
        self.assertFalse(any(a.startswith("--memory=") for a in args2))
        self.assertFalse(any(a.startswith("--cpus=") for a in args2))

    def test_limits_need_delegated_controllers(self):
        env = {"GITHUB_RUNNER_APP_IMAGE": "x", "JOB_MEMORY_LIMIT": "4g", "JOB_CPU_LIMIT": "2"}
        args, warnings = self.mod.build_podman_args(env, "/run/user/1", self.state, {"memory", "pids"})
        self.assertIn("--memory=4g", args)
        self.assertFalse(any(a.startswith("--cpus") for a in args))
        self.assertEqual(warnings, ["cpu_limit_unavailable"])

    def test_missing_ephemeral_or_image_fails(self):
        os.unlink(self.state / "ephemeral.env")
        with self.assertRaises(RuntimeError):
            self.mod.build_podman_args({"GITHUB_RUNNER_APP_IMAGE": "x"}, "/run/user/1", self.state)
        (self.state / "ephemeral.env").write_text("ENCODED_JIT_CONFIG=abc\n")
        with self.assertRaises(RuntimeError):
            self.mod.build_podman_args({}, "/run/user/1", self.state)


class ApiTests(unittest.TestCase):
    CALLBACK = "https://node.example.org/cluster-admin/apps/github-runner1/github-app-callback.html"

    def setUp(self):
        self.mock = MockGitHub()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.mock.stop()
        self.tmp.cleanup()

    def save(self, url="/my-org", mode="app", installation="", pat="good-pat"):
        write_env(self.base / "environment", {
            "GITHUB_URL": self.mock.base + url, "AUTH_MODE": mode, "GITHUB_APP_ID": "123456",
            "GITHUB_APP_INSTALLATION_ID": installation, "RUNNER_GROUP_ID": "1", "MODULE_ID": "github-runner1",
        })
        write_env(self.base / "passwords.env", {
            "GITHUB_PAT": pat,
            "GITHUB_APP_PRIVATE_KEY_B64": base64.b64encode(FIXTURE_KEY.encode()).decode(),
        })

    def paths(self):
        return [r["path"].replace("/api/v3", "") for r in self.mock.requests]

    def test_installation_is_looked_up(self):
        self.save()
        _session, record = api.mint_jit_config(self.base)
        self.assertEqual(self.paths(), [
            "/orgs/my-org/installation",
            "/app/installations/555/access_tokens",
            "/orgs/my-org/actions/runners/generate-jitconfig",
        ])
        self.assertEqual(record["runner_id"], 42)

    def test_stale_installation_id_recovers(self):
        self.save(installation="404")
        api.mint_jit_config(self.base)
        self.assertIn("/app/installations/555/access_tokens", self.paths())

    def test_app_not_installed(self):
        self.mock.installed = False
        self.save(url="/owner/repo")
        with self.assertRaises(api.GitHubError) as ctx:
            api.mint_jit_config(self.base)
        self.assertEqual(ctx.exception.code, "app_not_installed")
        self.assertEqual(self.paths(), ["/repos/owner/repo/installation"])
        result = api.check_connection(self.base)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "app_not_installed")
        self.assertFalse(result["app"]["installed"])
        self.assertTrue(result["app"]["install_url"].endswith("/github-apps/ns8-runner-x/installations/new"))

    def test_check_connection(self):
        self.save(url="/owner/repo", mode="pat")
        result = api.check_connection(self.base)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["warnings"], ["public_repository"])
        self.save(url="/owner/repo", mode="pat", pat="wrong-pat")
        self.assertFalse(api.check_connection(self.base)["ok"])
        self.mock.owner_type = "User"
        self.save(url="/someone", mode="pat")
        self.assertEqual(api.check_connection(self.base)["error"], "personal_account")

    def test_manifest_asks_only_for_the_needed_permission(self):
        form, setup = api.build_app_setup(self.mock.base + "/my-org", self.CALLBACK, "github-runner1")
        manifest = json.loads(form["manifest"])
        self.assertEqual(manifest["default_permissions"], {"organization_self_hosted_runners": "write"})
        self.assertFalse(manifest["public"])
        self.assertFalse(manifest["hook_attributes"]["active"])
        self.assertLessEqual(len(manifest["name"]), 34)
        self.assertEqual(form["action_url"], "%s/organizations/my-org/settings/apps/new?state=%s"
                         % (self.mock.base, setup["state"]))
        # A repository runner needs the repository permission instead
        self.mock.owner_type = "User"
        form, _setup = api.build_app_setup(
            self.mock.base + "/a-user-with-a-really-long-login-name/repo", self.CALLBACK, "github-runner1")
        manifest = json.loads(form["manifest"])
        self.assertEqual(manifest["default_permissions"], {"administration": "write"})
        self.assertLessEqual(len(manifest["name"]), 34)
        self.assertTrue(form["action_url"].startswith(self.mock.base + "/settings/apps/new?state="))
        for bad in ("javascript:alert(1)", "https://evil.example.org/other.html", ""):
            with self.assertRaises(api.GitHubError):
                api.build_app_setup(self.mock.base + "/my-org", bad, "github-runner1")

    def test_callback_must_match_the_pending_setup(self):
        setup = {"state": "abc", "github_url": self.mock.base + "/my-org", "created_at": 1000}
        self.assertEqual(api.verify_app_setup(setup, "abc", now=1100)["segments"], ["my-org"])
        for data, state, now, code in (
            (setup, "abd", 1100, "invalid_state"),
            (setup, "", 1100, "invalid_state"),
            ({}, "", 1100, "invalid_state"),
            (setup, "abc", 1000 + 3601, "setup_expired"),
        ):
            with self.assertRaises(api.GitHubError) as ctx:
                api.verify_app_setup(data, state, now=now)
            self.assertEqual(ctx.exception.code, code)

    def test_code_conversion(self):
        info, _err = conf.normalize_github_url(self.mock.base + "/my-org")
        app = api.convert_app_code(info, "good-code")
        self.assertEqual(app["pem"], FIXTURE_KEY)
        self.assertEqual(api.app_links(info, app)["settings_url"],
                         self.mock.base + "/organizations/my-org/settings/apps/ns8-runner-x")
        for code, expected in (("used-code", "setup_expired"), ("../../x", "invalid_code"), ("", "invalid_code")):
            with self.assertRaises(api.GitHubError) as ctx:
                api.convert_app_code(info, code)
            self.assertEqual(ctx.exception.code, expected)


class SupervisorTests(unittest.TestCase):
    """Run the supervisor against the mock API and a scripted podman."""

    def setUp(self):
        self.mock = MockGitHub()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        write_env(self.base / "environment", {
            "GITHUB_URL": self.mock.base + "/owner/repo", "AUTH_MODE": "pat", "RUNNER_GROUP_ID": "1",
            "MODULE_ID": "github-runner1", "GITHUB_RUNNER_APP_IMAGE": "x",
        })
        write_env(self.base / "passwords.env", {"GITHUB_PAT": "good-pat"})
        self.mod = load_module("run_runner", RUN_SCRIPT)
        self.podman = self.base / "podman"
        self.mod.PODMAN = str(self.podman)

    def tearDown(self):
        self.mock.stop()
        self.tmp.cleanup()

    def script(self, body):
        self.podman.write_text("#!/bin/bash\n[ \"$1\" = stop ] && { touch %s/stop; exit 0; }\n%s"
                               % (self.base, textwrap.dedent(body)))
        self.podman.chmod(0o755)

    def cycle(self, body):
        """Run one cycle; a pause ends it."""
        self.script(body)
        sup = self.mod.Supervisor("/run/user/1", self.base)
        self.delays = []
        sup.pause = self.delays.append
        sup.run_cycle()
        return sup, json.loads((self.base / "runner-status.json").read_text())

    def test_job_is_recorded_and_no_pause_follows(self):
        _sup, status = self.cycle("""
            echo "Current runner version: '2.339.1'"
            echo "2026-12-22 10:00:00Z: Listening for Jobs"
            echo "2026-12-22 10:00:05Z: Running job: build (x64)"
            echo "2026-12-22 10:00:09Z: Job build (x64) completed with result: Failed"
        """)
        self.assertEqual(self.delays, [])
        self.assertEqual(status["runner_version"], "2.339.1")
        self.assertEqual((status["jobs_total"], status["jobs_failed"]), (1, 1))
        self.assertEqual(status["recent_jobs"][0]["name"], "build (x64)")
        self.assertEqual(status["recent_jobs"][0]["result"], "Failed")
        self.assertIsNone(status["job"])
        self.assertIsNone(status["registration"])
        # The single-use configuration does not outlive its use
        self.assertEqual((self.base / "ephemeral.env").read_text(), "")

    def test_fatal_start_with_exit_code_zero_is_an_error(self):
        # run.sh ends with 0 also after a fatal error
        _sup, status = self.cycle("""
            echo "Fail to create and validate runner's work directory '/home/runner/_work'."
            echo "Runner listener exit with terminated error, stop the service, no retry needed."
            echo "Exiting runner..."
        """)
        self.assertEqual(self.delays, [10])
        self.assertEqual(status["phase"], "error")
        self.assertIn("work directory", status["message"])
        self.assertNotIn("no retry needed", status["message"])
        self.assertIn("work directory", (self.base / "last-error").read_text())
        # The runner that never worked is not left offline on GitHub
        self.assertEqual(self.mock.runners, {})

    def test_deprecated_version_and_interrupted_job(self):
        _sup, status = self.cycle("exit 7\n")
        self.assertIn("Update the module", status["message"])
        _sup, status = self.cycle("""
            echo "2026-12-22 10:00:00Z: Listening for Jobs"
            echo "2026-12-22 10:00:05Z: Running job: build"
            exit 137
        """)
        self.assertEqual(status["recent_jobs"][0]["result"], "Interrupted")
        self.assertIn("memory limit", status["message"])

    def test_pause_grows_and_app_install_is_polled(self):
        self.script("exit 1\n")
        sup = self.mod.Supervisor("/run/user/1", self.base)
        delays = []
        sup.pause = delays.append
        for _ in range(8):
            sup.run_cycle()
        self.assertEqual(delays, [10, 20, 40, 80, 160, 300, 300, 300])
        sup.fail("not installed", "app_not_installed")
        self.assertEqual(delays[-1], 15)
        self.assertEqual(sup.status["phase"], "waiting_app")

    def test_stop_removes_the_idle_runner_even_after_new_settings(self):
        self.script("""
            echo "2026-12-22 10:00:00Z: Listening for Jobs"
            while [ ! -e %s/stop ]; do sleep 0.1; done
        """ % self.base)
        sup = self.mod.Supervisor("/run/user/1", self.base)
        thread = threading.Thread(target=sup.run)
        thread.start()
        deadline = time.time() + 20
        while sup.status["phase"] != "idle" and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(sup.status["phase"], "idle")
        self.assertEqual(len(self.mock.runners), 1)
        write_env(self.base / "passwords.env", {"GITHUB_PAT": "another-pat"})
        sup.request_stop()
        thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.mock.runners, {})
        self.assertEqual(sup.status["phase"], "stopped")

    def test_leftover_registration(self):
        def leftover(module_id):
            self.mock.runners = {7: {"id": 7, "status": "offline"}}
            (self.base / "runner-status.json").write_text(json.dumps({"registration": {
                "runner_id": 7, "github_url": self.mock.base + "/owner/repo", "module_id": module_id}}))
            sup = self.mod.Supervisor("/run/user/1", self.base)
            sup.remove_leftover()
            return self.mock.runners
        self.assertEqual(leftover("github-runner1"), {})
        # A clone must not remove the runner of its source
        self.assertEqual(list(leftover("github-runner9")), [7])
        conf.prepare_state(self.base)
        self.assertTrue((self.base / "runner-status.json").exists())
        conf.prepare_state(self.base, new_identity=True)
        self.assertFalse((self.base / "runner-status.json").exists())


if __name__ == "__main__":
    unittest.main()
