#!/usr/bin/env python3

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Minimal GitHub REST API mock for the QEMU integration test:
#   mock_github.py serve PORT STATE_FILE PAT INSTALL_TOKEN ENCODED_JIT
#
# Implements the GitHub App endpoints (installation lookup, token exchange,
# manifest conversion) and the runner endpoints of repositories and
# organizations. Requests and payloads are stored in STATE_FILE so the Robot
# test can assert what the module sent. The private key returned for a new App
# is read from the file APP_KEY, next to STATE_FILE.

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

LOCK = threading.Lock()


def load_state(path):
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return {"requests": [], "next_id": 1}


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(state, fp, indent=2, sort_keys=True)
    os.replace(tmp, path)


def serve(port, state_path, pat, install_token, encoded_jit):
    state = load_state(state_path)
    lock = LOCK
    runners = {}
    app = {
        "id": 654321,
        "slug": "ns8-runner-ci",
        "owner": {"login": "my-org", "type": "Organization"},
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/health":
                self._send(200, {"ok": True, "requests": len(state["requests"])})
                return
            path = path.replace("/api/v3", "", 1)
            if path.startswith("/users/"):
                kind = "User" if path == "/users/a-person" else "Organization"
                self._send(200, {"login": path[7:], "type": kind})
            elif path == "/app":
                self._send(200, app)
            elif path in ("/orgs/my-org/installation", "/repos/owner/repo/installation"):
                self._send(200, {"id": 555})
            elif path.endswith("/actions/runners"):
                if self.headers.get("Authorization") not in ("Bearer " + pat, "Bearer " + install_token):
                    self._send(401, {"message": "Bad credentials"})
                    return
                self._send(200, {"total_count": len(runners), "runners": list(runners.values())})
            elif path.rsplit("/", 1)[1] in runners:
                self._send(200, runners[path.rsplit("/", 1)[1]])
            else:
                self._send(404, {"message": "Not Found"})

        def do_DELETE(self):
            known = runners.pop(urlsplit(self.path).path.rsplit("/", 1)[1], None)
            self.send_response(204 if known else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            path = urlsplit(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                payload = json.loads(raw or b"{}")
            except ValueError:
                payload = None
            headers = {k.lower(): v for k, v in self.headers.items()}
            with lock:
                state["requests"].append({
                    "method": "POST",
                    "path": path,
                    "authorization": headers.get("authorization", ""),
                    "api_version": headers.get("x-github-api-version", ""),
                    "payload": payload,
                })
                save_state(state_path, state)

            auth = headers.get("authorization", "")
            if path.endswith("/app-manifests/ci-code/conversions"):
                with open(os.path.join(os.path.dirname(state_path), "APP_KEY"), encoding="utf-8") as fp:
                    self._send(201, dict(app, pem=fp.read()))
                return
            if path.endswith("/access_tokens") and "/app/installations/" in path:
                if not auth.startswith("Bearer "):
                    self._send(401, {"message": "Bad credentials"})
                    return
                jwt = auth[len("Bearer "):]
                if len(jwt.split(".")) != 3:
                    self._send(401, {"message": "Invalid App JWT"})
                    return
                self._send(201, {"token": install_token, "expires_at": "2099-01-01T00:00:00Z"})
                return

            if path.endswith("/actions/runners/generate-jitconfig"):
                if auth not in ("Bearer " + pat, "Bearer " + install_token):
                    self._send(401, {"message": "Bad credentials"})
                    return
                if not headers.get("x-github-api-version"):
                    self._send(400, {"message": "Missing X-GitHub-Api-Version"})
                    return
                with lock:
                    runner_id = str(state["next_id"])
                    state["next_id"] += 1
                    runners[runner_id] = {
                        "id": int(runner_id),
                        "name": (payload or {}).get("name", ""),
                        "status": "online",
                    }
                self._send(201, {
                    "runner": runners[runner_id],
                    "encoded_jit_config": encoded_jit,
                })
                return

            self._send(404, {"message": "Not Found"})

    ThreadingHTTPServer(("127.0.0.1", int(port)), Handler).serve_forever()


if __name__ == "__main__":
    if len(sys.argv) < 7 or sys.argv[1] != "serve":
        print(
            "usage: mock_github.py serve PORT STATE_FILE PAT INSTALL_TOKEN ENCODED_JIT",
            file=sys.stderr,
        )
        sys.exit(2)
    serve(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6])
