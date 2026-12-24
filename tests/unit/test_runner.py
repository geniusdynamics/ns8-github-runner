#!/usr/bin/env python3

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

import base64
import fcntl
import importlib.util
import json
import os
import shutil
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
ACTIONS = ROOT / "imageroot" / "actions"
UNITS = ROOT / "imageroot" / "systemd" / "user"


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

    PAT_REQUEST = {"github_url": "https://github.com/o/r", "auth_mode": "pat", "github_pat": "s3cret"}

    def test_slot_and_cache_settings(self):
        result = conf.build_config(self.PAT_REQUEST, {}, {})
        self.assertEqual(result["errors"], [])
        new = ("RUNNER_SLOTS", "DEPENDENCY_CACHE", "DEP_CACHE_MAX_GB", "EXTRA_PACKAGES")
        self.assertEqual([result["env"][k] for k in new], ["1", "true", "30", ""])
        # Restore copies the variables in this list
        self.assertLessEqual(set(result["env"]), set(conf.ENV_KEYS))

        saved = conf.build_config(dict(
            self.PAT_REQUEST, runner_slots=3, dependency_cache=False, dep_cache_max_gb=0,
            extra_packages=" ffmpeg, g++\nlibfoo2.0-dev  ffmpeg,",
        ), {}, {})
        self.assertEqual(saved["errors"], [])
        # Absent fields and an empty secret keep what is saved
        kept = conf.build_config(
            {"github_url": "https://github.com/o/r", "auth_mode": "pat", "github_pat": ""},
            saved["env"], saved["secrets"])
        self.assertEqual(kept["errors"], [])
        self.assertEqual(kept["secrets"], {"GITHUB_PAT": "s3cret"})
        for env in (saved["env"], kept["env"]):
            self.assertEqual([env[k] for k in new], ["3", "false", "0", "ffmpeg,g++,libfoo2.0-dev"])
            shown = conf.display_settings(env)
            self.assertEqual(shown["runner_slots"], 3)
            self.assertIs(shown["dependency_cache"], False)
            self.assertEqual(shown["dep_cache_max_gb"], 0)
            self.assertEqual(shown["extra_packages"], "ffmpeg,g++,libfoo2.0-dev")
        shown = conf.display_settings({"RUNNER_SLOTS": "99", "EXTRA_PACKAGES": "a;b"})
        self.assertEqual((shown["runner_slots"], shown["extra_packages"]), (1, ""))

    def test_slot_and_cache_settings_validation(self):
        def codes(**fields):
            result = conf.build_config(dict(self.PAT_REQUEST, **fields), {}, {})
            self.assertNotIn("s3cret", json.dumps(result["errors"]))
            return [(e["field"], e["error"]) for e in result["errors"]]

        for value in (0, 9, -1, "x", None):
            self.assertEqual(codes(runner_slots=value), [("runner_slots", "invalid_runner_slots")])
        for value in (-1, 1001, "x"):
            self.assertEqual(codes(dep_cache_max_gb=value), [("dep_cache_max_gb", "invalid_dep_cache_max_gb")])
        for bad in ("foo;id", "-o", "--option", "sudo-", "a/b", "/tmp/x.deb", "./x", "pkg=1.0", "x:arm64",
                    "$(id)", "`id`", "foo&&id", "Foo", "x", "pk\u00e9", "foo*", "a" * 65, "good,bad|x"):
            self.assertEqual(codes(extra_packages=bad), [("extra_packages", "invalid_extra_packages")], bad)
        many = ["pkg%d" % n for n in range(51)]
        self.assertEqual(codes(extra_packages=",".join(many)), [("extra_packages", "invalid_extra_packages")])
        self.assertEqual(codes(extra_packages=" ".join(many[:50] + many[:1])), [])

    def test_build_volume_candidates_and_kind(self):
        self.assertEqual(conf.build_volume_candidates(1),
                         ["runner-buildcache", "runner-buildcache-recovery"])
        self.assertEqual(conf.build_volume_candidates(2),
                         ["runner-buildcache-2", "runner-buildcache-recovery-2"])
        self.assertEqual(conf.cache_kind("runner-buildcache"), "build")
        self.assertEqual(conf.cache_kind("runner-buildcache-recovery"), "build")
        self.assertEqual(conf.cache_kind("runner-buildcache-recovery-8"), "build")

    def test_files_of_all_slots_are_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for slot in conf.all_slots():
                for name in ("ephemeral.env", "last-error", "jit-status.json", "runner-status.json"):
                    conf.slot_file(base, name, slot).write_text("old")
            self.assertTrue((base / "ephemeral-8.env").exists())
            self.assertTrue((base / "last-error-2").exists())
            conf.prepare_state(base)
            left = sorted(p.name for p in base.iterdir())
            self.assertEqual(left, ["ephemeral.env", "passwords.env"]
                             + ["runner-status-%d.json" % n for n in range(2, 9)] + ["runner-status.json"])
            conf.prepare_state(base, new_identity=True)
            self.assertEqual(sorted(p.name for p in base.iterdir()), ["ephemeral.env", "passwords.env"])
            self.assertEqual((base / "ephemeral.env").read_text(), "")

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
        cache = "/var/lib/volumes/runner-depcache"
        bcache = "/var/lib/volumes/runner-buildcache"
        net = ["--network=pasta:--mtu,1500"]
        args, warnings = self.mod.build_podman_args(
            env, "/run/user/1005", self.state, {"cpu", "memory"}, depcache=cache,
            buildcache=bcache, network=net)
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
        # Nested podman and buildah storage is a persistent directory of the
        # build cache volume, not an unnamed volume that dies with the job
        self.assertIn("--volume=%s/containers:/home/runner/.local/share/containers:z" % bcache, args)
        self.assertIn("--network=pasta:--mtu,1500", args)
        self.assertIn("--sysctl=net.ipv4.tcp_mtu_probing=1", args)
        # Standard cache paths of the slot are real directories bind-mounted
        # from the dependency cache volume: no links for actions/cache to tar
        for source, target in conf.DEPCACHE_BINDS:
            self.assertIn("--volume=%s/slot-1/%s:/home/runner/%s:z" % (cache, source, target), args)
        self.assertIn("--volume=%s/slot-1/npm:/home/runner/.npm:z" % cache, args)
        self.assertIn("--volume=%s/slot-1/maven-repository:/home/runner/.m2/repository:z" % cache, args)
        self.assertFalse(any(a.startswith("--security-opt") for a in args))
        args, _warnings = self.mod.build_podman_args(
            env, "/run/user/1005", self.state, None, True, depcache=cache,
            buildcache=bcache, network=net)
        self.assertIn("--security-opt=label=type:container_engine_t", args)
        self.assertIn("--security-opt=label=level:s0", args)
        self.assertEqual(args[-1], "ghcr.io/geniusdynamics/github-runner-app:v1")

        env["EXPOSE_PODMAN_SOCKET"] = "true"
        env["JOB_MEMORY_LIMIT"] = ""
        env["JOB_CPU_LIMIT"] = ""
        args2, _warnings = self.mod.build_podman_args(
            env, "/run/user/1005", self.state, depcache=cache, buildcache=bcache, network=net)
        self.assertIn("--volume=/run/user/1005/podman/podman.sock:/var/run/docker.sock", args2)
        self.assertIn("--security-opt=label=disable", args2)
        # No dependency cache without its mount point
        with self.assertRaises(RuntimeError):
            self.mod.build_podman_args(env, "/run/user/1005", self.state, buildcache=bcache)
        # The build cache mount point is required too
        with self.assertRaises(RuntimeError):
            self.mod.build_podman_args(env, "/run/user/1005", self.state, depcache=cache)
        args2, _warnings = self.mod.build_podman_args(
            env, "/run/user/1005", self.state, None, True, depcache=cache,
            buildcache=bcache, network=net)
        self.assertEqual([a for a in args2 if a.startswith("--security-opt")], ["--security-opt=label=disable"])
        self.assertIn("--env=DOCKER_HOST=unix:///var/run/docker.sock", args2)
        self.assertFalse(any(a.startswith("--memory=") for a in args2))
        self.assertFalse(any(a.startswith("--cpus=") for a in args2))

    def test_args_per_slot(self):
        cache = "/var/lib/volumes/runner-depcache"
        bcache = "/var/lib/volumes/runner-buildcache-3"
        net = ["--network=slirp4netns:mtu=1500"]
        env = {"GITHUB_RUNNER_APP_IMAGE": "x"}
        args, _warnings = self.mod.build_podman_args(
            env, "/run/user/1", self.state, depcache=cache, buildcache=bcache, network=net)
        for arg in ("--name=github-runner", "--env=RUNNER_SLOT=1", "--env=RUNNER_SLOTS=1",
                    "--env=DEPENDENCY_CACHE=true", "--env=DEP_CACHE_MAX_GB=30", "--env=EXTRA_PACKAGES=",
                    "--volume=runner-depcache:/home/runner/.depcache:z",
                    "--volume=%s/slot-1/npm:/home/runner/.npm:z" % cache,
                    "--volume=%s/slot-1/gradle-caches:/home/runner/.gradle/caches:z" % cache,
                    "--volume=%s/containers:/home/runner/.local/share/containers:z" % bcache,
                    "--network=slirp4netns:mtu=1500",
                    "--sysctl=net.ipv4.tcp_mtu_probing=1"):
            self.assertIn(arg, args)
        env.update(RUNNER_SLOTS="3", DEPENDENCY_CACHE="false", DEP_CACHE_MAX_GB="0", EXTRA_PACKAGES="ffmpeg,g++")
        with self.assertRaises(RuntimeError):
            # The registration of slot 1 is not for slot 3
            self.mod.build_podman_args(env, "/run/user/1", self.state, slot=3,
                                       buildcache=bcache, network=net)
        (self.state / "ephemeral-3.env").write_text("ENCODED_JIT_CONFIG=def\n")
        # Without the dependency cache nothing of it is bind-mounted
        args, _warnings = self.mod.build_podman_args(
            env, "/run/user/1", self.state, slot=3, buildcache=bcache, network=net)
        for arg in ("--name=github-runner-3", "--env=RUNNER_SLOT=3", "--env=RUNNER_SLOTS=3",
                    "--env=DEPENDENCY_CACHE=false", "--env=DEP_CACHE_MAX_GB=0",
                    "--env=EXTRA_PACKAGES=ffmpeg g++", "--env-file=%s" % (self.state / "ephemeral-3.env"),
                    "--volume=runner-cache-3:/home/runner/_work/_tool:z",
                    "--volume=runner-buildcache-3:/home/runner/.buildx-cache:z",
                    "--volume=%s/containers:/home/runner/.local/share/containers:z" % bcache,
                    # Always there: it holds the lock file
                    "--volume=runner-depcache:/home/runner/.depcache:z"):
            self.assertIn(arg, args)
        self.assertFalse(any(a.startswith("--volume=%s" % cache) for a in args))
        env["DEPENDENCY_CACHE"] = "true"
        args, _warnings = self.mod.build_podman_args(
            env, "/run/user/1", self.state, slot=3, depcache=cache, buildcache=bcache, network=net)
        self.assertIn("--volume=%s/slot-3/npm:/home/runner/.npm:z" % cache, args)
        self.assertIn("--volume=%s/slot-3/gradle-wrapper:/home/runner/.gradle/wrapper:z" % cache, args)
        self.assertNotIn("--volume=%s/slot-1/npm:/home/runner/.npm:z" % cache, args)

    def test_network_args_pick_the_available_rootless_helper(self):
        none = lambda _name: None  # noqa: E731
        false = lambda _path: False  # noqa: E731
        find = lambda wanted: ((lambda name: "/usr/bin/" + name if name == wanted else None))  # noqa: E731
        self.assertEqual(self.mod.network_args(find=none, exists=false), [])
        self.assertEqual(self.mod.network_args(find=find("pasta"), exists=false),
                         ["--network=pasta:--mtu,1500"])
        self.assertEqual(self.mod.network_args(find=find("slirp4netns"), exists=false),
                         ["--network=slirp4netns:mtu=1500"])
        # Pasta wins when both exist; a helper in Podman's directories counts
        self.assertEqual(self.mod.network_args(find=lambda n: "/x/" + n, exists=false),
                         ["--network=pasta:--mtu,1500"])
        self.assertEqual(
            self.mod.network_args(find=none, exists=lambda p: p == "/usr/libexec/podman/slirp4netns"),
            ["--network=slirp4netns:mtu=1500"])

    def test_build_args_use_the_selected_build_volume_for_both_mounts(self):
        env = {"GITHUB_RUNNER_APP_IMAGE": "x"}
        net = ["--network=pasta:--mtu,1500"]
        (self.state / "ephemeral-2.env").write_text("ENCODED_JIT_CONFIG=abc\n")
        args, _warnings = self.mod.build_podman_args(
            env, "/run/user/1", self.state, slot=2, depcache="/dep",
            buildcache="/volumes/runner-buildcache-recovery-2",
            build_volume="runner-buildcache-recovery-2", network=net)
        self.assertIn("--volume=runner-buildcache-recovery-2:/home/runner/.buildx-cache:z", args)
        self.assertIn(
            "--volume=/volumes/runner-buildcache-recovery-2/containers:"
            "/home/runner/.local/share/containers:z", args)
        self.assertNotIn("--volume=runner-buildcache-2:/home/runner/.buildx-cache:z", args)

    def test_invalid_slot_is_refused(self):
        self.assertEqual(self.mod.main(["run-runner.py", "/run/user/1", str(self.state), "9"]), 2)

    def test_limits_need_delegated_controllers(self):
        env = {"GITHUB_RUNNER_APP_IMAGE": "x", "JOB_MEMORY_LIMIT": "4g", "JOB_CPU_LIMIT": "2"}
        args, warnings = self.mod.build_podman_args(
            env, "/run/user/1", self.state, {"memory", "pids"}, depcache="/dep",
            buildcache="/bc", network=[])
        self.assertIn("--memory=4g", args)
        self.assertFalse(any(a.startswith("--cpus") for a in args))
        self.assertEqual(warnings, ["cpu_limit_unavailable"])

    def test_missing_ephemeral_or_image_fails(self):
        os.unlink(self.state / "ephemeral.env")
        with self.assertRaises(RuntimeError):
            self.mod.build_podman_args({"GITHUB_RUNNER_APP_IMAGE": "x"}, "/run/user/1", self.state)
        (self.state / "ephemeral.env").write_text("ENCODED_JIT_CONFIG=abc\n")
        with self.assertRaises(RuntimeError) as ctx:
            self.mod.build_podman_args({}, "/run/user/1", self.state, depcache="/dep",
                                       buildcache="/bc", network=[])
        self.assertIn("GITHUB_RUNNER_APP_IMAGE", str(ctx.exception))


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
        self.podman.write_text(
            "#!/bin/bash\n"
            # The cache volumes live in the temp dir of the test
            'if [ "$1" = volume ] && [ "$2" = inspect ]; then\n'
            '  case "${!#}" in\n'
            '    runner-depcache) echo "%s/depcache-mp" ;;\n'
            '    runner-buildcache) echo "%s/buildcache-mp" ;;\n'
            '    runner-buildcache-*) echo "%s/buildcache-mp-${!###*-}" ;;\n'
            '    *) echo "%s/mp-${!#}" ;;\n'
            '  esac\n'
            '  exit 0\n'
            'fi\n'
            '[ "$1" = volume ] && [ "$2" = create ] && exit 0\n'
            '[ "$1" = stop ] && { touch %s/stop; exit 0; }\n%s'
            % (self.base, self.base, self.base, self.base, self.base, textwrap.dedent(body)))
        self.podman.chmod(0o755)

    def cycle(self, body, slot=1):
        """Run one cycle; a pause ends it."""
        self.script(body)
        sup = self.mod.Supervisor("/run/user/1", self.base, slot)
        self.delays = []
        sup.pause = self.delays.append
        sup.run_cycle()
        return sup, json.loads(conf.slot_file(self.base, "runner-status.json", slot).read_text())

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

    def test_slot_uses_its_own_files_and_container(self):
        sup, status = self.cycle("""
            printf '%%s\\n' "$@" > %s/args
            exit 1
        """ % self.base, slot=2)
        self.assertRegex(status["runner_name"], r"-s2-[0-9a-f]{8}$")
        self.assertLessEqual(len(status["runner_name"]), 64)
        self.assertIn("--name=github-runner-2", (self.base / "args").read_text().splitlines())
        for name in ("ephemeral-2.env", "last-error-2", "jit-status-2.json", "runner-status-2.json"):
            self.assertEqual((self.base / name).stat().st_mode & 0o777, 0o600, name)
        for name in ("ephemeral.env", "last-error", "jit-status.json", "runner-status.json"):
            self.assertFalse((self.base / name).exists(), name)
        self.podman.write_text('#!/bin/bash\necho "$@" > %s/stopped\n' % self.base)
        sup.stop_container()
        sup.stopper.wait()
        self.assertTrue((self.base / "stopped").read_text().endswith(" github-runner-2\n"))

    def test_extra_packages_get_more_time(self):
        seen = []
        self.script("exit 1\n")
        for packages in ("", "ffmpeg"):
            write_env(self.base / "environment", dict(
                conf.load_environment(self.base), EXTRA_PACKAGES=packages))
            sup = self.mod.Supervisor("/run/user/1", self.base)
            sup.pause = lambda _seconds: None
            sup.run_container = lambda *args: (seen.append(args[-1]), (self.mod.Cycle(), 1))[1]
            sup.run_cycle()
        self.assertEqual(seen, [300, 1200])

    def test_slot_cache_directories_are_bound_from_its_volume_directory(self):
        self.cycle("""
            printf '%%s\\n' "$@" > %s/args
            exit 1
        """ % self.base, slot=2)
        args = (self.base / "args").read_text().splitlines()
        cache = self.base / "depcache-mp"
        bvol = self.base / "buildcache-mp-2"
        for source, target in conf.DEPCACHE_BINDS:
            self.assertIn("--volume=%s/slot-2/%s:/home/runner/%s:z" % (cache, source, target), args)
            self.assertTrue((cache / "slot-2" / source).is_dir(), source)
        self.assertIn("--volume=runner-depcache:/home/runner/.depcache:z", args)
        # The nested Podman/Buildah store of slot 2 is on its build cache volume
        self.assertIn("--volume=%s/containers:/home/runner/.local/share/containers:z" % bvol, args)
        self.assertTrue((bvol / "containers").is_dir())
        self.assertIn("--sysctl=net.ipv4.tcp_mtu_probing=1", args)
        # Slot 1 has its own directories too
        self.cycle("""
            printf '%%s\\n' "$@" > %s/args
            exit 1
        """ % self.base, slot=1)
        args = (self.base / "args").read_text().splitlines()
        self.assertIn("--volume=%s/slot-1/npm:/home/runner/.npm:z" % cache, args)
        self.assertIn("--volume=%s/containers:/home/runner/.local/share/containers:z"
                      % (self.base / "buildcache-mp"), args)
        self.assertTrue((self.base / "buildcache-mp" / "containers").is_dir())

    def test_cycle_uses_recovery_build_volume_for_both_mounts(self):
        actual = conf.prepare_buildcache_volume
        called = []
        conf.prepare_buildcache_volume = lambda slot=1, podman_cmd="podman", app_image="": (
            called.append(slot) or ("runner-buildcache-recovery", str(self.base / "recovery-bc"))
        )
        try:
            self.cycle("""
                printf '%%s\\n' "$@" > %s/args
                exit 1
            """ % self.base)
        finally:
            conf.prepare_buildcache_volume = actual
        self.assertEqual(called, [1])
        args = (self.base / "args").read_text().splitlines()
        self.assertIn("--volume=runner-buildcache-recovery:/home/runner/.buildx-cache:z", args)
        self.assertIn("--volume=%s/containers:/home/runner/.local/share/containers:z"
                      % (self.base / "recovery-bc"), args)
        self.assertNotIn("--volume=runner-buildcache:/home/runner/.buildx-cache:z", args)

    def test_no_bind_mounts_without_dependency_cache(self):
        write_env(self.base / "environment", dict(
            conf.load_environment(self.base), DEPENDENCY_CACHE="false"))
        self.cycle("""
            printf '%%s\\n' "$@" > %s/args
            exit 1
        """ % self.base)
        args = (self.base / "args").read_text().splitlines()
        self.assertFalse(any("/depcache-mp/" in a for a in args))
        self.assertFalse((self.base / "depcache-mp").exists())
        # The build cache does not depend on the dependency cache setting
        self.assertIn("--volume=%s/containers:/home/runner/.local/share/containers:z"
                      % (self.base / "buildcache-mp"), args)

    def test_missing_dependency_cache_volume_does_not_start_a_container(self):
        self.podman.write_text("#!/bin/bash\nexit 1\n")
        self.podman.chmod(0o755)
        sup = self.mod.Supervisor("/run/user/1", self.base)
        delays = []
        sup.pause = delays.append
        sup.run_cycle()
        self.assertEqual(delays, [10])
        self.assertIn("runner-depcache", (self.base / "last-error").read_text())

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


FAKE_RECOVERY_PODMAN = r"""#!__PY__
import os, shutil, sys
from pathlib import Path

root = Path(__ROOT__)
vols = root / "volumes"
log = root / "podman.log"
args = sys.argv[1:]
with log.open("a") as fp:
    fp.write(" ".join(args) + "\n")
fail = set((root / "fail").read_text().split()) if (root / "fail").exists() else set()


def chmod_tree(path, mode=0o755):
    path = Path(path)
    if not path.exists() or path.is_symlink():
        return
    try:
        os.chmod(str(path), mode)
    except OSError:
        return
    if path.is_dir():
        try:
            entries = list(path.iterdir())
        except OSError:
            return
        for entry in entries:
            chmod_tree(entry, mode)


def prepare_store(vol):
    vdir = vols / vol
    if not vdir.exists():
        return False
    chmod_tree(vdir)
    mount = vdir / "_data"
    mount.mkdir(exist_ok=True)
    os.chmod(str(mount), 0o755)
    (mount / "containers").mkdir(exist_ok=True)
    os.chmod(str(mount / "containers"), 0o755)
    return True


if args[:2] == ["volume", "inspect"]:
    vol = args[-1]
    path = vols / vol
    if ("inspect:" + vol) in fail or not path.exists():
        sys.exit(1)
    print(path / "_data")
    sys.exit(0)
if args[:2] == ["volume", "create"]:
    vol = args[-1]
    if "create" in fail or ("create:" + vol) in fail:
        print("cannot create volume", file=sys.stderr)
        sys.exit(1)
    path = vols / vol
    if path.exists():
        print("volume exists", file=sys.stderr)
        sys.exit(1)
    (path / "_data").mkdir(parents=True)
    sys.exit(0)
if args[:2] == ["volume", "rm"]:
    vol = args[-1]
    if "rm" in fail or ("rm:" + vol) in fail:
        print("volume in use or permission denied", file=sys.stderr)
        sys.exit(1)
    path = vols / vol
    if path.exists():
        chmod_tree(path)
        shutil.rmtree(str(path))
    sys.exit(0)
if args[0] == "unshare":
    if "unshare" in fail:
        print("unshare repair denied", file=sys.stderr)
        sys.exit(1)
    vol_dir, mount = Path(args[-2]), Path(args[-1])
    if not vol_dir.exists():
        print("no volume directory", file=sys.stderr)
        sys.exit(1)
    chmod_tree(vol_dir)
    mount.mkdir(parents=True, exist_ok=True)
    os.chmod(str(mount), 0o755)
    (mount / "containers").mkdir(exist_ok=True)
    os.chmod(str(mount / "containers"), 0o755)
    sys.exit(0)
if args[0] == "run":
    if "run" in fail:
        print("helper container denied", file=sys.stderr)
        sys.exit(1)
    vol = None
    for arg in args:
        if arg.startswith("--volume="):
            vol = arg[len("--volume="):].split(":", 1)[0]
            break
    if vol is None or not prepare_store(vol):
        print("helper cannot mount volume", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
print("unexpected podman call: " + " ".join(args), file=sys.stderr)
sys.exit(2)
"""


@unittest.skipIf(os.geteuid() == 0, "permission checks need an unprivileged test user")
class BuildCacheRecoveryTests(unittest.TestCase):
    """Recovery of a broken build cache volume without host commands."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vols = self.root / "volumes"
        self.vols.mkdir()
        self.podman = self.root / "podman"
        script = FAKE_RECOVERY_PODMAN.replace("__PY__", sys.executable).replace(
            "__ROOT__", repr(str(self.root)))
        self.podman.write_text(script)
        self.podman.chmod(0o755)
        self.calls = ""

    def tearDown(self):
        self.tmp.cleanup()

    def fake(self, fails=()):
        (self.root / "fail").write_text("\n".join(fails) + ("\n" if fails else ""))

    @property
    def log(self):
        path = self.root / "podman.log"
        return path.read_text().splitlines() if path.exists() else []

    def volume(self, name, data=True, mode=0o755, marker=None):
        vdir = self.vols / name
        (vdir / "_data").mkdir(parents=True)
        if marker is not None:
            (vdir / "_data" / marker).write_text(marker)
        os.chmod(str(vdir), 0o755)
        if data:
            os.chmod(str(vdir / "_data"), mode)
        return vdir

    def prepare(self, slot=1, image="app:1"):
        return conf.prepare_buildcache_volume(slot, str(self.podman), image)

    def test_healthy_volume_is_used_unchanged(self):
        vdir = self.volume("runner-buildcache", marker="existing")
        (vdir / "_data" / "containers").mkdir()
        (vdir / "_data" / "containers" / "layer").write_text("keep")
        volume, mountpoint = self.prepare()
        self.assertEqual(volume, "runner-buildcache")
        self.assertEqual(mountpoint, str(vdir / "_data"))
        self.assertEqual((vdir / "_data" / "containers" / "layer").read_text(), "keep")
        self.assertEqual(self.log, ["volume inspect --format {{.Mountpoint}} runner-buildcache"])

    def test_missing_volume_is_created(self):
        self.fake()
        volume, mountpoint = self.prepare()
        self.assertEqual(volume, "runner-buildcache")
        self.assertEqual(mountpoint, str(self.vols / "runner-buildcache" / "_data"))
        self.assertTrue((Path(mountpoint) / "containers").is_dir())
        self.assertEqual(self.log, [
            "volume inspect --format {{.Mountpoint}} runner-buildcache",
            "volume create runner-buildcache",
            "volume inspect --format {{.Mountpoint}} runner-buildcache",
        ])

    def test_bad_mode_is_repaired_in_the_user_namespace(self):
        self.fake()
        vdir = self.volume("runner-buildcache", mode=0o000, marker="keep")
        volume, mountpoint = self.prepare()
        self.assertEqual(volume, "runner-buildcache")
        self.assertEqual(mountpoint, str(vdir / "_data"))
        self.assertEqual(oct((vdir / "_data").stat().st_mode & 0o777), "0o755")
        self.assertTrue((vdir / "_data" / "containers").is_dir())
        self.assertEqual((vdir / "_data" / "keep").read_text(), "keep")
        self.assertTrue(any(line.startswith("unshare sh -c") for line in self.log), self.log)
        self.assertFalse(any(line.startswith(("volume rm", "volume create")) for line in self.log))

    def test_missing_data_under_unwritable_parent_is_repaired(self):
        self.fake()
        vdir = self.vols / "runner-buildcache"
        vdir.mkdir()
        os.chmod(str(vdir), 0o555)
        volume, mountpoint = self.prepare()
        self.assertEqual(volume, "runner-buildcache")
        self.assertEqual(mountpoint, str(vdir / "_data"))
        self.assertTrue((vdir / "_data" / "containers").is_dir())
        self.assertEqual(oct(vdir.stat().st_mode & 0o777), "0o755")
        self.assertTrue(any(line.startswith("unshare sh -c") for line in self.log))

    def test_bad_owner_is_repaired_by_the_app_image_helper(self):
        self.fake(["unshare"])
        vdir = self.volume("runner-buildcache", mode=0o000, marker="keep")
        volume, mountpoint = self.prepare(image="app:1")
        self.assertEqual(volume, "runner-buildcache")
        self.assertEqual(mountpoint, str(vdir / "_data"))
        self.assertTrue((vdir / "_data" / "containers").is_dir())
        self.assertEqual((vdir / "_data" / "keep").read_text(), "keep")
        runs = [line for line in self.log if line.startswith("run ")]
        self.assertEqual(len(runs), 1)
        self.assertIn("--userns=keep-id:uid=1000,gid=1000", runs[0])
        self.assertIn("--user=0", runs[0])
        self.assertIn("--volume=runner-buildcache:/data/runner-buildcache:z", runs[0])
        self.assertIn("chown -R 1000:1000", runs[0])

    def test_unusable_volume_is_recreated_when_removable(self):
        self.fake(["unshare", "run"])
        vdir = self.volume("runner-buildcache", mode=0o000, marker="old")
        volume, mountpoint = self.prepare()
        self.assertEqual(volume, "runner-buildcache")
        self.assertEqual(mountpoint, str(vdir / "_data"))
        self.assertTrue((vdir / "_data" / "containers").is_dir())
        self.assertFalse((vdir / "_data" / "old").exists())
        self.assertIn("volume rm -f runner-buildcache", self.log)
        self.assertEqual(self.log.count("volume create runner-buildcache"), 1)

    def test_unremovable_volume_uses_the_recovery_volume_for_the_slot(self):
        # The tool and dependency caches must not be touched at all
        tool = self.volume("runner-cache", marker="tool")
        dep = self.volume("runner-depcache", marker="dep")
        bad = self.volume("runner-buildcache", mode=0o000, marker="bad")
        self.fake(["unshare", "run", "rm"])
        volume, mountpoint = self.prepare(slot=1)
        self.assertEqual(volume, "runner-buildcache-recovery")
        self.assertEqual(mountpoint, str(self.vols / "runner-buildcache-recovery" / "_data"))
        self.assertTrue((Path(mountpoint) / "containers").is_dir())
        # The broken canonical volume is left as it was; no host repair needed
        self.assertEqual(oct((bad / "_data").stat().st_mode & 0o777), "0o0")
        os.chmod(str(bad / "_data"), 0o755)
        self.assertEqual((bad / "_data" / "bad").read_text(), "bad")
        self.assertEqual((tool / "_data" / "tool").read_text(), "tool")
        self.assertEqual((dep / "_data" / "dep").read_text(), "dep")
        self.assertFalse(any("runner-cache" in line or "runner-depcache" in line for line in self.log))
        self.assertIn("volume create runner-buildcache-recovery", self.log)

    def test_recovery_volume_is_named_per_slot(self):
        self.volume("runner-buildcache-recovery", marker="slot1 recovery")
        self.volume("runner-buildcache-2", mode=0o000)
        self.fake(["unshare", "run", "rm"])
        volume, mountpoint = self.prepare(slot=2)
        self.assertEqual(volume, "runner-buildcache-recovery-2")
        self.assertTrue(mountpoint.endswith("runner-buildcache-recovery-2/_data"))
        self.assertTrue((Path(mountpoint) / "containers").is_dir())
        self.assertEqual(conf.build_volume_candidates(2),
                         ["runner-buildcache-2", "runner-buildcache-recovery-2"])

    def test_unrecoverable_error_reports_owner_and_mode(self):
        bad = self.volume("runner-buildcache", mode=0o000)
        self.fake(["unshare", "run", "rm", "create:runner-buildcache-recovery"])
        with self.assertRaises(RuntimeError) as ctx:
            self.prepare(slot=1)
        message = str(ctx.exception)
        self.assertIn("runner-buildcache", message)
        self.assertIn("runner-buildcache-recovery", message)
        self.assertIn(str(bad / "_data"), message)
        self.assertIn("owner=", message)
        self.assertIn("mode=0000", message)


FAKE_SYSTEMCTL = """#!/bin/bash
echo "$*" >> "$FAKE_DIR/systemctl.log"
if [ "$2" = is-active ]; then
    cat "$FAKE_DIR/state-$3" 2>/dev/null || echo inactive
fi
"""

# Volumes are directories; a container is a shell on this host that sees them
# under its own paths. Everything else is recorded only.
FAKE_PODMAN = """#!%s
import os, subprocess, sys
from pathlib import Path
root = Path(os.environ["FAKE_DIR"])
volumes = root / "volumes"
args = sys.argv[1:]
with open(root / "podman.log", "a") as fp:
    fp.write(" ".join(args).replace("\\n", " ") + "\\n")
if args[:2] == ["volume", "ls"]:
    for vol in sorted(volumes.iterdir()):
        print(vol.name, vol)
    print("unrelated /nowhere")
elif args[:2] == ["volume", "rm"]:
    if (root / "volume-in-use").exists():
        sys.exit("volume is being used")
    subprocess.run(["rm", "-rf", str(volumes / args[2])], check=True)
elif args[0] == "unshare":
    sys.exit(subprocess.run(args[1:]).returncode)
elif args[0] == "run":
    if (root / "no-image").exists():
        sys.exit(125)
    for arg in args:
        if arg.startswith("--volume="):
            name, path, _label = arg[9:].split(":")
            assert path == "/data/" + name
            (volumes / name).mkdir(exist_ok=True)
    command = [a.replace("/data/", str(volumes) + "/") for a in args[args.index("-c"):]]
    # Changing the owner needs root
    command = [a.replace("chown ", ": ") for a in command]
    proc = subprocess.run(["sh"] + command, stdout=subprocess.PIPE, text=True)
    print(proc.stdout.replace(str(volumes) + "/", "/data/"), end="")
    sys.exit(proc.returncode)
""" % sys.executable


class HostTests(unittest.TestCase):
    """Run the actions and scripts with fake systemctl and podman commands."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base = self.root / "state"
        self.volumes = self.root / "volumes"
        for path in (self.base, self.volumes, self.root / "bin"):
            path.mkdir()
        for name, text in (("systemctl", FAKE_SYSTEMCTL), ("podman", FAKE_PODMAN)):
            (self.root / "bin" / name).write_text(text)
            (self.root / "bin" / name).chmod(0o755)
        self.configure()
        write_env(self.base / "passwords.env", {"GITHUB_PAT": "good-pat"})

    def tearDown(self):
        self.tmp.cleanup()

    def configure(self, **env):
        write_env(self.base / "environment", dict({
            "GITHUB_URL": "https://github.com/o/r", "AUTH_MODE": "pat", "GITHUB_RUNNER_APP_IMAGE": "app:1",
        }, **env))

    def run_script(self, path, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("RUNNER_", "GITHUB_"))}
        env.update(
            conf.load_environment(self.base),
            PATH="%s:%s" % (self.root / "bin", os.environ["PATH"]),
            PYTHONPATH=str(ROOT / "imageroot" / "pypkg"),
            PYTHONDONTWRITEBYTECODE="1",
            AGENT_STATE_DIR=str(self.base),
            FAKE_DIR=str(self.root),
        )
        env.update(extra)
        interpreter = [sys.executable] if "python" in path.read_text().split("\n", 1)[0] else ["bash"]
        proc = subprocess.run(interpreter + [str(path)], input="{}", stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, env=env, cwd=str(self.base), timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def action(self, name):
        output = json.loads(self.run_script(next((ACTIONS / name).glob("[0-9]*"))))
        schema = json.loads((ACTIONS / name / "validate-output.json").read_text())
        self.assertLessEqual(set(schema["required"]), set(output))
        self.assertLessEqual(set(output), set(schema["properties"]))
        return output

    def log(self, name):
        path = self.root / (name + ".log")
        lines = path.read_text().splitlines() if path.exists() else []
        path.unlink(missing_ok=True)
        return lines

    def volume(self, name, size=0):
        path = self.volumes / name
        (path / "sub").mkdir(parents=True)
        (path / "sub" / "file").write_bytes(b"x" * size)
        return path

    def slot(self, slot, phase, state="active", error="", **fields):
        (self.root / ("state-" + conf.unit_name(slot))).write_text(state)
        conf.write_private_json(conf.slot_file(self.base, "runner-status.json", slot), dict(fields, phase=phase))
        if error:
            conf.slot_file(self.base, "last-error", slot).write_text(error)

    # -- units

    def test_units_are_consistent(self):
        def directives(name):
            lines = (UNITS / name).read_text().splitlines()
            return [line for line in lines if line and not line.startswith("#")]
        expected = []
        for line in directives("github-runner.service"):
            if line.startswith("Description="):
                line += ", slot %i"
            elif line.startswith("ExecStart="):
                line += " %i"
            elif line.startswith("ExecStopPost="):
                line += "-%i"
            expected.append(line)
        self.assertEqual(directives("github-runner@.service"), expected)
        self.assertNotRegex("\n".join(expected), r"(?m)^(PartOf|BindsTo|Requires)=")

    def test_volumes_are_declared_but_not_backed_up(self):
        self.assertIn('org.nethserver.volumes=runner-cache runner-buildcache runner-depcache"',
                      (ROOT / "build-images.sh").read_text())
        include = (ROOT / "imageroot" / "etc" / "state-include.conf").read_text().splitlines()
        self.assertEqual([l for l in include if l and not l.startswith("#")], ["state/passwords.env"])

    # -- start-runner and destroy-module

    START = ROOT / "imageroot" / "bin" / "start-runner"
    OTHERS = ["github-runner@%d.service" % n for n in range(2, 9)]

    def test_start_runner_reconciles_the_slots(self):
        def started():
            calls = self.log("systemctl")
            enabled = [c.split()[2:] for c in calls if c.startswith("--user enable github")]
            restarted = [c.split()[3:] for c in calls if c.startswith("--user --no-block restart ")]
            disabled = [c.split()[2:] for c in calls if c.startswith("--user disable ")]
            stopped = [c.split()[3:] for c in calls if c.startswith("--user --no-block stop ")]
            self.assertEqual(enabled, restarted)
            self.assertEqual(disabled, stopped)
            self.assertEqual(len(enabled), 1)
            self.assertEqual(sorted(enabled[0] + sum(disabled, [])), sorted(["github-runner.service"] + self.OTHERS))
            return len(enabled[0])

        self.run_script(self.START)
        self.assertEqual(started(), 1)
        self.assertEqual((self.base / "ephemeral.env").stat().st_mode & 0o777, 0o600)
        # From the file when the variable is not in the environment
        self.configure(RUNNER_SLOTS="3")
        self.run_script(self.START, RUNNER_SLOTS="")
        self.assertEqual(started(), 3)
        for value, expected in (("2", 2), ("8", 8), ("99", 8), ("0", 1), ("x", 1), ("2;id", 1)):
            self.run_script(self.START, RUNNER_SLOTS=value)
            self.assertEqual(started(), expected, value)

    def test_start_runner_needs_credentials(self):
        write_env(self.base / "passwords.env", {})
        self.run_script(self.START)
        self.assertEqual(self.log("systemctl"), ["--user daemon-reload"])

    def test_destroy_covers_all_slots(self):
        for slot in conf.all_slots():
            for name in ("ephemeral.env", "last-error", "jit-status.json", "runner-status.json"):
                conf.slot_file(self.base, name, slot).write_text("old")
        self.run_script(ACTIONS / "destroy-module" / "20destroy")
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), ["environment", "passwords.env"])
        units = " ".join(["github-runner.service"] + self.OTHERS)
        self.assertEqual(self.log("systemctl"), ["--user disable " + units, "--user stop " + units])

    # -- get-runner-status

    def test_status_of_one_slot(self):
        job = {"name": "build", "started_at": "2026-01-01T00:00:00Z"}
        done = {"name": "test", "finished_at": "2026-01-01T00:00:00Z", "result": "Succeeded"}
        self.slot(1, "busy", job=job, recent_jobs=[done], jobs_total=4, jobs_failed=1, runner_name="r",
                  github_status="online", warnings=["memory_limit_unavailable", "cpu_limit_unavailable"])
        # A slot that is no longer configured does not count
        self.slot(2, "error", error="old", jobs_total=9)
        status = self.action("get-runner-status")
        self.assertEqual(status["runner_slots"], 1)
        self.assertEqual([s["slot"] for s in status["slots"]], [1])
        self.assertEqual(status["recent_jobs"], [dict(done, slot=1)])
        self.assertEqual((status["phase"], status["job"], status["jobs_total"], status["last_error"]),
                         ("busy", job, 4, ""))
        self.assertEqual(status["warnings"], ["memory_limit_unavailable", "cpu_limit_unavailable"])

    def test_status_of_several_slots(self):
        self.configure(RUNNER_SLOTS="4")

        def done(hour):
            return {"name": "j%d" % hour, "finished_at": "2026-01-01T%02d:00:00Z" % hour}

        self.slot(1, "idle", recent_jobs=[done(h) for h in (20, 10, 8, 6, 4, 2)], jobs_total=6, runner_name="r1",
                  warnings=["cpu_limit_unavailable"])
        self.slot(2, "error", error="boom", message="boom", next_retry_at="later", jobs_total=1, jobs_failed=1,
                  recent_jobs=[done(15)], warnings=["cpu_limit_unavailable", "memory_limit_unavailable"])
        self.slot(3, "busy", job={"name": "now"}, runner_name="r3", recent_jobs=[done(h) for h in (21, 9, 7, 5)])
        self.slot(4, "idle", state="inactive")
        status = self.action("get-runner-status")
        self.assertEqual([s["phase"] for s in status["slots"]], ["idle", "error", "busy", "stopped"])
        self.assertEqual((status["phase"], status["job"], status["runner_name"]), ("busy", {"name": "now"}, "r3"))
        self.assertEqual((status["message"], status["last_error"], status["next_retry_at"]),
                         ("boom", "boom", "later"))
        self.assertEqual((status["jobs_total"], status["jobs_failed"]), (7, 1))
        self.assertEqual([(j["name"], j["slot"]) for j in status["recent_jobs"]][:4],
                         [("j21", 3), ("j20", 1), ("j15", 2), ("j10", 1)])
        self.assertEqual(len(status["recent_jobs"]), 10)
        self.assertEqual(status["warnings"], ["cpu_limit_unavailable", "memory_limit_unavailable"])
        self.assertTrue(status["service_active"])
        # A slot that is still starting does not hide that another one is active
        self.slot(1, "", state="activating")
        self.slot(3, "idle", state="failed")
        status = self.action("get-runner-status")
        self.assertEqual((status["phase"], status["service_active"], status["service_state"]),
                         ("starting", True, "active"))

    # -- get-configuration

    def test_configuration_reports_all_caches(self):
        self.configure(RUNNER_SLOTS="2", EXTRA_PACKAGES="ffmpeg")
        megabyte = 1024 * 1024
        for name, size in (("runner-cache", 3), ("runner-cache-2", 4), ("runner-cache-5", 5),
                           ("runner-buildcache", 6), ("runner-buildcache-2", 7),
                           ("runner-buildcache-recovery", 20), ("runner-depcache", 8)):
            self.volume(name, size * megabyte)
        for slot, when in ((1, "2026-01-01"), (2, "2026-01-02"), (3, "2026-01-03")):
            conf.write_private_json(conf.slot_file(self.base, "jit-status.json", slot),
                                    {"last_token_at": when, "last_runner_name": "r%d" % slot})
        for image in (True, False):
            if not image:
                (self.root / "no-image").touch()
            config = self.action("get-configuration")
            self.assertAlmostEqual(config["tool_cache_mb"], 12, delta=3)
            # du -sm rounds each volume up by up to 1 MiB; the build cache has
            # three volumes: 6 + 7 MiB and the 20 MiB recovery volume. Without
            # the recovery volume the sum would be about 13-16 MB.
            self.assertAlmostEqual(config["build_cache_mb"], 33, delta=6)
            self.assertGreaterEqual(config["build_cache_mb"], 28)
            self.assertAlmostEqual(config["dep_cache_mb"], 8, delta=1)
            self.assertEqual(config["cache_size_mb"],
                             config["tool_cache_mb"] + config["build_cache_mb"] + config["dep_cache_mb"])
            runs = [c for c in self.log("podman") if c.startswith("run ")]
            self.assertEqual(len(runs), 1)
            self.assertIn(" --user=0 ", runs[0])
            # Named so that a timeout can remove it instead of leaving it running
            self.assertIn(" --name=github-runner-measure-", runs[0])
        self.assertEqual((config["runner_slots"], config["dependency_cache"], config["dep_cache_max_gb"],
                          config["extra_packages"]), (2, True, 30, "ffmpeg"))
        self.assertEqual((config["last_token_at"], config["last_runner_name"]), ("2026-01-02", "r2"))
        self.assertNotIn("good-pat", json.dumps(config))

    # -- clear-cache

    def assert_nothing_cleared(self, result):
        self.assertTrue(result["job_running"])
        self.assertEqual(result["cleared_volumes"], [])
        self.assertFalse(result["pruned_images"])
        self.assertEqual(set(result["caches"].values()), {"skipped"})
        self.assertEqual(result["errors"], ["A job is running: no cache was cleared. Run clear-cache again "
                                            "when the runner is idle."])
        self.assertTrue(all((v / "sub" / "file").exists() for v in self.volumes.iterdir()))
        self.assertFalse(any(c.startswith(("image prune", "volume rm")) for c in self.log("podman")))

    def test_clear_cache_keeps_bind_mount_directories(self):
        self.slot(1, "idle")
        dep = self.volumes / "runner-depcache"
        for name in ("slot-1/npm", "slot-1/maven-repository", "slot-2/gradle-caches"):
            (dep / name / "old").mkdir(parents=True)
            (dep / name / "old" / "file").write_text("x")
            (dep / name / ".dot").write_text("x")
        (dep / "slot-1/other").mkdir(parents=True)
        (dep / "slot-1/other/file").write_text("x")
        # Hidden entries and dangling symlinks must go too
        (dep / "slot-1/.hidden-dir").mkdir(parents=True)
        (dep / "slot-1/.hidden-dir/file").write_text("x")
        (dep / ".hidden").write_text("x")
        (dep / "dangling").symlink_to("/nonexistent-root")
        (dep / "slot-1/dangling").symlink_to("/nonexistent-slot")
        (dep / "slot-1/.hidden-link").symlink_to("/nonexistent-hidden")
        # A link where a bind directory belongs is not kept
        (dep / "slot-1/yarn").symlink_to("/nonexistent-yarn")
        (dep / "pip").mkdir(parents=True)
        (dep / "pip/file").write_text("x")
        (dep / ".lock").touch()
        self.volume("runner-cache")
        result = self.action("clear-cache")
        self.assertIn("runner-depcache", result["cleared_volumes"])
        self.assertEqual(result["errors"], [])
        for name in ("slot-1/npm", "slot-1/maven-repository", "slot-2/gradle-caches"):
            self.assertTrue((dep / name).is_dir(), name)
            self.assertEqual(list((dep / name).iterdir()), [], name)
        for gone in ("slot-1/other", "slot-1/.hidden-dir", ".hidden", "dangling", "pip",
                     "slot-1/dangling", "slot-1/.hidden-link", "slot-1/yarn"):
            self.assertFalse((dep / gone).exists() or (dep / gone).is_symlink(), gone)
        self.assertTrue((dep / ".lock").exists())

    def test_clear_cache_keeps_build_cache_directories(self):
        self.slot(1, "idle")
        build = self.volumes / "runner-buildcache"
        (build / "containers" / "storage" / "overlay" / "abc" / "layer").mkdir(parents=True)
        (build / "containers" / "storage" / "overlay" / "abc" / "layer" / "deep").write_text("x")
        (build / "containers" / "storage" / "image").write_text("x")
        (build / "tmp" / "buildah-cache-1000").mkdir(parents=True)
        (build / "tmp" / "buildah-cache-1000" / "seed").write_text("x")
        (build / "tmp" / "leftover").write_text("x")
        (build / "blob").write_text("x")
        (build / ".hidden").write_text("x")
        result = self.action("clear-cache")
        self.assertIn("runner-buildcache", result["cleared_volumes"])
        self.assertEqual(result["errors"], [])
        self.assertTrue((build / "containers").is_dir())
        self.assertEqual(list((build / "containers").iterdir()), [])
        self.assertTrue((build / "tmp").is_dir())
        self.assertEqual(list((build / "tmp").iterdir()), [])
        for gone in ("blob", ".hidden"):
            self.assertFalse((build / gone).exists(), gone)

    def test_clear_cache_handles_recovery_build_volume(self):
        self.configure(RUNNER_SLOTS="1")
        self.slot(1, "idle")
        recovery = self.volumes / "runner-buildcache-recovery"
        (recovery / "containers" / "storage").mkdir(parents=True)
        (recovery / "containers" / "storage" / "deep").write_text("x")
        (recovery / "tmp").mkdir()
        (recovery / "blob").write_text("x")
        unused = self.volume("runner-buildcache-recovery-3")
        result = self.action("clear-cache")
        self.assertEqual(result["errors"], [])
        self.assertIn("runner-buildcache-recovery", result["cleared_volumes"])
        self.assertIn("runner-buildcache-recovery-3", result["cleared_volumes"])
        self.assertEqual(result["caches"]["build"], "cleared")
        self.assertTrue((recovery / "containers").is_dir())
        self.assertEqual(list((recovery / "containers").iterdir()), [])
        self.assertTrue((recovery / "tmp").is_dir())
        self.assertFalse((recovery / "blob").exists())
        self.assertFalse(unused.exists())

    def test_clear_cache_uses_a_named_container(self):
        self.volume("runner-cache")
        self.slot(1, "idle")
        self.action("clear-cache")
        runs = [c for c in self.log("podman") if c.startswith("run ")]
        self.assertEqual(len(runs), 1)
        self.assertIn(" --name=github-runner-clear-", runs[0])

    def test_state_filter_rules_skip_the_cache_volumes_on_clone_and_move(self):
        rules = (ROOT / "imageroot" / "etc" / "state-filter-rules.rsync").read_text().splitlines()
        patterns = [line.split(None, 1)[1] for line in rules if line.startswith("- ")]
        self.assertEqual(patterns, [
            "/volumes/runner-cache", "/volumes/runner-buildcache", "/volumes/runner-depcache",
            "/volumes/runner-cache-[2-8]", "/volumes/runner-buildcache-*",
            "/volumes/runner-buildcache-recovery", "/volumes/runner-buildcache-recovery-[2-8]",
        ])
        if not shutil.which("rsync"):
            self.skipTest("rsync is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            files = ["state/environment", "state/passwords.env", "state/ephemeral.env",
                     "volumes/runner-cache/f", "volumes/runner-cache-2/f", "volumes/runner-depcache/f",
                     "volumes/runner-buildcache/f", "volumes/runner-buildcache-8/f",
                     "volumes/runner-buildcache-recovery/f",
                     "volumes/runner-buildcache-recovery-2/f",
                     "volumes/other-volume/f"]
            for name in files:
                (src / name).parent.mkdir(parents=True, exist_ok=True)
                (src / name).write_text(name)
            (src / "state-filter-rules.rsync").write_text("\n".join(rules) + "\n")
            # As transfer-state runs it: from the work directory holding the
            # transfer root and the mounted filter rules file
            subprocess.run(["rsync", "-a", "--filter=. state-filter-rules.rsync",
                            "./", str(dst) + "/"], check=True, cwd=str(src))
            copied = sorted(str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file())
            self.assertEqual(copied, ["state-filter-rules.rsync", "state/environment",
                                      "state/ephemeral.env", "state/passwords.env",
                                      "volumes/other-volume/f"])

    def test_clear_cache_refuses_while_a_job_runs(self):
        for name in ("runner-cache", "runner-cache-3", "runner-depcache"):
            self.volume(name)
        # Also in a slot that is no longer configured
        self.slot(3, "busy", job={"name": "x"})
        self.assert_nothing_cleared(self.action("clear-cache"))

    def test_clear_cache_refuses_when_the_lock_is_held(self):
        for name in ("runner-cache", "runner-cache-3", "runner-depcache"):
            self.volume(name)
        self.slot(1, "idle")
        lock = self.volumes / "runner-depcache" / ".lock"
        lock.touch()
        with lock.open() as fp:
            fcntl.flock(fp, fcntl.LOCK_SH)
            self.assert_nothing_cleared(self.action("clear-cache"))
            (self.root / "no-image").touch()
            self.assert_nothing_cleared(self.action("clear-cache"))
        self.assertFalse(self.action("clear-cache")["job_running"])

    def test_clear_cache_of_all_slots(self):
        self.configure(RUNNER_SLOTS="2")
        self.slot(1, "idle")
        for fallback in (False, True):
            names = ["runner-cache", "runner-cache-2", "runner-cache-3", "runner-buildcache-3", "runner-depcache"]
            for name in names:
                self.volume(name)
            lock = self.volumes / "runner-depcache" / ".lock"
            lock.touch()
            inode = lock.stat().st_ino
            if fallback:
                (self.root / "no-image").touch()
            result = self.action("clear-cache")
            self.assertEqual(result, {
                "cleared_volumes": names, "pruned_images": True, "errors": [], "job_running": False,
                "caches": {"tool": "cleared", "dependency": "cleared", "build": "cleared"},
            })
            # Running containers have the lock file open: it must stay the same
            self.assertEqual(lock.stat().st_ino, inode)
            self.assertEqual(sorted(p.name for p in self.volumes.iterdir()),
                             ["runner-cache", "runner-cache-2", "runner-depcache"])
            self.assertEqual([p for v in self.volumes.iterdir() for p in v.iterdir()], [lock])
            for path in self.volumes.iterdir():
                subprocess.run(["rm", "-rf", str(path)], check=True)

    def test_unshare_fallback_keeps_bind_mount_directories(self):
        self.slot(1, "idle")
        (self.root / "no-image").touch()
        dep = self.volumes / "runner-depcache"
        for name in ("slot-1/npm", "slot-1/maven-repository"):
            (dep / name / "old").mkdir(parents=True)
            (dep / name / "old/file").write_text("x")
        (dep / "slot-1/other").mkdir(parents=True)
        (dep / "slot-1/other/file").write_text("x")
        (dep / "slot-1/.hidden-dir").mkdir(parents=True)
        (dep / "slot-1/.hidden-dir/file").write_text("x")
        (dep / ".hidden").write_text("x")
        (dep / "pip").mkdir(parents=True)
        (dep / "pip/file").write_text("x")
        (dep / ".lock").touch()
        result = self.action("clear-cache")
        self.assertIn("runner-depcache", result["cleared_volumes"])
        self.assertEqual(result["errors"], [])
        for name in ("slot-1/npm", "slot-1/maven-repository"):
            self.assertTrue((dep / name).is_dir(), name)
            self.assertEqual(list((dep / name).iterdir()), [], name)
        for gone in ("slot-1/other", "slot-1/.hidden-dir", ".hidden", "pip"):
            self.assertFalse((dep / gone).exists(), gone)
        self.assertTrue((dep / ".lock").exists())

    def test_clear_cache_before_the_first_job(self):
        result = self.action("clear-cache")
        self.assertEqual(result["caches"], {"tool": "empty", "dependency": "empty", "build": "empty"})
        self.assertEqual(result["errors"], [])
        # An instance from before the dependency cache still takes the lock
        self.volume("runner-cache")
        result = self.action("clear-cache")
        self.assertEqual(result["caches"], {"tool": "cleared", "dependency": "empty", "build": "empty"})
        self.assertTrue((self.volumes / "runner-depcache" / ".lock").exists())

    def test_timed_out_cache_container_is_removed(self):
        fake = self.bin if hasattr(self, "bin") else self.root / "bin"
        log = self.root / "hang.log"
        hang = fake / "podman-hang"
        hang.write_text('#!/bin/bash\nif [ "$1" = run ]; then echo "$*" >> %s; sleep 5; fi\n'
                        'if [ "$1" = rm ]; then echo "$*" >> %s; exit 0; fi\n' % (log, log))
        hang.chmod(0o755)
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = "%s:%s" % (fake, old_path)
        try:
            started = time.monotonic()
            code, output, detail = conf.run_cache_container(
                [str(hang), "run", "--name=github-runner-clear-test", "image", "-c", "true"],
                "github-runner-clear-test", timeout=0.5)
        finally:
            os.environ["PATH"] = old_path
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual((code, output), (None, ""))
        self.assertIn("no answer", detail)
        logged = log.read_text()
        self.assertIn("--name=github-runner-clear-test", logged)
        self.assertIn("rm -f github-runner-clear-test", logged)

    def test_depcache_mountpoint_is_created_and_inspected(self):
        fake = self.root / "bin" / "podman-dc"
        log = self.root / "dc.log"
        fake.write_text('#!/bin/bash\necho "$*" >> %s\n'
                        'if [ "$1 $2" = "volume create" ]; then touch %s/created; exit 0; fi\n'
                        'if [ "$1 $2" = "volume inspect" ]; then\n'
                        '  [ -e %s/created ] && { echo /srv/vol; exit 0; }\n'
                        '  echo "no such volume" >&2; exit 125\n'
                        'fi\n' % (log, self.root, self.root))
        fake.chmod(0o755)
        # A runner started before the volume existed creates it
        self.assertEqual(conf.depcache_mountpoint(str(fake)), "/srv/vol")
        self.assertEqual(log.read_text().splitlines(), [
            "volume inspect --format {{.Mountpoint}} runner-depcache",
            "volume create runner-depcache",
            "volume inspect --format {{.Mountpoint}} runner-depcache",
        ])

    def test_clear_cache_reports_failures(self):
        self.volume("runner-buildcache")
        self.volume("runner-cache-2")
        (self.root / "volume-in-use").touch()
        locked = self.volume("runner-cache")
        if os.geteuid() != 0:
            (locked / "sub").chmod(0o500)
        result = self.action("clear-cache")
        if os.geteuid() != 0:
            (locked / "sub").chmod(0o700)
            self.assertEqual(result["caches"]["tool"], "failed")
            self.assertTrue(result["errors"][0].startswith("clear runner-cache: "), result["errors"])
        self.assertEqual(result["caches"]["build"], "cleared")
        self.assertIn("remove runner-cache-2: volume is being used", result["errors"])


if __name__ == "__main__":
    unittest.main()
