#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Shared configuration model of the NS8 GitHub Actions runner module.

Non-secret settings live in the NS8 module environment (state/environment,
mirrored into Redis by the agent).  Secrets (GitHub PAT and the Base64
encoded GitHub App private key) live only in state/passwords.env with mode
0600.  The single-use JIT configuration lives in state/ephemeral.env (mode
0600), which is never included in backups.

Only the Python standard library is used and the code stays compatible with
Python 3.9 (Rocky Linux 9 host Python).
"""

import base64
import json
import os
import platform
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

# The architecture label GitHub gives to its own runners
_ARCH_LABEL = "arm64" if platform.machine() in ("aarch64", "arm64") else "x64"
DEFAULT_LABELS = "self-hosted,linux,%s,ns8" % _ARCH_LABEL
DEFAULT_RUNNER_GROUP_ID = 1
DEFAULT_JOB_MEMORY_LIMIT = "4g"
DEFAULT_JOB_CPU_LIMIT = "2"
DEFAULT_SHM_SIZE_MB = 512
DEFAULT_CACHE_MAX_GB = 15
DEFAULT_DEP_CACHE_MAX_GB = 30

# One slot runs one job at a time. Slot 1 keeps the names that the unit, the
# container, the volumes and the state files had before there were slots.
MAX_SLOTS = 8
MAX_EXTRA_PACKAGES = 50
# Per slot; the dependency cache is shared by all slots
TOOL_VOLUME = "runner-cache"
BUILD_VOLUME = "runner-buildcache"
DEP_VOLUME = "runner-depcache"
# A build cache volume that cannot be repaired or recreated is replaced by
# this second volume for the same slot. It holds the same data and is only
# created when the canonical volume is unusable.
BUILD_RECOVERY_VOLUME = BUILD_VOLUME + "-recovery"

# Directories under $HOME that package managers use by default and that are
# bind-mounted from the directory of one slot in the dependency cache volume:
# (name in the slot directory, path in $HOME). They stay real directories, so
# tar-based actions such as actions/cache save and restore their contents, and
# a restore cannot replace them with a link to another slot or runner.
# Tools with a concurrency-safe shared directory use environment variables
# instead (container/caches.sh).
DEPCACHE_BINDS = [
    ("npm", ".npm"),
    ("maven-repository", ".m2/repository"),
    ("maven-wrapper", ".m2/wrapper"),
    ("gradle-caches", ".gradle/caches"),
    ("gradle-wrapper", ".gradle/wrapper"),
    ("cargo-registry", ".cargo/registry"),
    ("cargo-git", ".cargo/git"),
    ("yarn", ".cache/yarn"),
    ("yarn-berry", ".yarn/berry"),
    ("node-gyp", ".cache/node-gyp"),
    ("electron", ".cache/electron"),
    ("electron-builder", ".cache/electron-builder"),
]

ENV_KEYS = [
    "GITHUB_URL",
    "AUTH_MODE",
    "RUNNER_NAME",
    "RUNNER_LABELS",
    "RUNNER_GROUP_ID",
    "EXPOSE_PODMAN_SOCKET",
    "JOB_MEMORY_LIMIT",
    "JOB_CPU_LIMIT",
    "SHM_SIZE_MB",
    "CACHE_MAX_GB",
    "RUNNER_SLOTS",
    "DEPENDENCY_CACHE",
    "DEP_CACHE_MAX_GB",
    "EXTRA_PACKAGES",
    "GITHUB_APP_ID",
    "GITHUB_APP_INSTALLATION_ID",
    "GITHUB_APP_SLUG",
    "GITHUB_APP_INSTALL_URL",
    "GITHUB_APP_SETTINGS_URL",
]

# Links of the App created from the UI. They describe one App ID only.
APP_LINK_KEYS = ("GITHUB_APP_SLUG", "GITHUB_APP_INSTALL_URL", "GITHUB_APP_SETTINGS_URL")

EPHEMERAL_FILE = "ephemeral.env"
LAST_ERROR_FILE = "last-error"
JIT_STATUS_FILE = "jit-status.json"
RUNNER_STATUS_FILE = "runner-status.json"
APP_SETUP_FILE = "github-app-setup.json"

# Cleared at every settings save, for all slots
TRANSIENT_STATE_FILES = [
    LAST_ERROR_FILE,
    JIT_STATUS_FILE,
]
# Also cleared in a new copy of the instance: the copy must neither show the
# jobs of its source nor remove the runner its source has registered.
IDENTITY_STATE_FILES = [
    RUNNER_STATUS_FILE,
    APP_SETUP_FILE,
]

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MEMORY_RE = re.compile(r"^[1-9][0-9]*[bkmgtBKMGT]?$")
_CPU_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
# Exact Debian names: apt reads a trailing "-" as "remove this package"
_PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9+.-]{0,62}[a-z0-9+]")
_PEM_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----\r?\n"
    r".+"
    r"-----END (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----",
    re.DOTALL,
)


def state_dir(base=None):
    if base is not None:
        return Path(base)
    return Path(os.environ.get("AGENT_STATE_DIR") or os.getcwd())


def _slot_name(name, slot):
    """Insert the slot number before the extension; slot 1 has none."""
    if slot == 1:
        return name
    stem, ext = os.path.splitext(name)
    return "%s-%d%s" % (stem, slot, ext)


def slot_file(base, name, slot=1):
    """Path of a state file of one slot."""
    return state_dir(base) / _slot_name(name, slot)


def slot_volume(name, slot=1):
    return _slot_name(name, slot)


def container_name(slot=1):
    return _slot_name("github-runner", slot)


def unit_name(slot=1):
    return "github-runner.service" if slot == 1 else "github-runner@%d.service" % slot


def all_slots():
    return range(1, MAX_SLOTS + 1)


def read_envfile(path):
    """Parse a KEY=VALUE env file (same semantics as agent.read_envfile)."""
    env = {}
    path = Path(path)
    if not path.exists():
        return env
    with path.open("r", encoding="utf-8", errors="replace") as fp:
        for line in fp:
            record = line.rstrip("\r\n")
            if not record or record.lstrip().startswith("#"):
                continue
            if "=" not in record:
                continue
            key, value = record.split("=", 1)
            env[key.strip()] = value
    return env


def write_private_text(path, payload):
    """Atomically write text to a file with mode 0600."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
            fp.write(payload)
            fp.flush()
            os.fsync(fp.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_private_json(path, data):
    """Atomically write a JSON file with mode 0600."""
    write_private_text(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def read_json(path):
    """Read a JSON object; a missing or damaged file is an empty object."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_private_envfile(path, envmap):
    """Atomically write an env file with mode 0600."""
    entries = [str(k) + "=" + str(v) for k, v in sorted(envmap.items())]
    payload = "\n".join(entries) + ("\n" if entries else "")
    write_private_text(path, payload)


def ensure_private_file(path, truncate=False):
    """Ensure a mode-0600 file exists, creating parent directories if needed."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT
    if truncate:
        flags |= os.O_TRUNC
    fd = os.open(str(path), flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def load_environment(base=None):
    return read_envfile(state_dir(base) / "environment")


def load_secrets(base=None):
    return read_envfile(state_dir(base) / "passwords.env")


def ensure_ephemeral(base=None, truncate=True, slot=1):
    """Ensure state/ephemeral.env exists with mode 0600 before Podman runs."""
    ensure_private_file(slot_file(base, EPHEMERAL_FILE, slot), truncate=truncate)


def clear_transient(base=None, new_identity=False):
    base = state_dir(base)
    names = list(TRANSIENT_STATE_FILES)
    if new_identity:
        names += IDENTITY_STATE_FILES
    paths = [slot_file(base, name, slot) for name in names for slot in all_slots()]
    # Slot 1 keeps an empty file instead, see prepare_state()
    paths += [slot_file(base, EPHEMERAL_FILE, slot) for slot in all_slots() if slot > 1]
    for p in paths:
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass


def prepare_state(base=None, truncate_ephemeral=True, new_identity=False):
    """Prepare state files after create, configure, clone or restore.

    ephemeral.env is written by the supervisor before each container start.
    Creating it empty with mode 0600 here discards the previous single-use JIT
    configuration, if any. The files of the other slots are removed.
    """
    base = state_dir(base)
    base.mkdir(parents=True, exist_ok=True)
    ensure_private_file(base / "passwords.env", truncate=False)
    ensure_ephemeral(base, truncate=truncate_ephemeral)
    clear_transient(base, new_identity=new_identity)


def parse_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    raw = str(value).strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def normalize_github_url(raw):
    """Validate and normalize a repository or organization URL.

    Returns (info, error_code). info has url, scope, scheme, host, netloc and
    segments. Plain HTTP is accepted only for loopback hosts (local mock
    servers); everything else must use HTTPS.
    """
    if raw is None:
        return None, "github_url_required"
    text = str(raw).strip()
    if not text:
        return None, "github_url_required"
    if any(ch.isspace() for ch in text):
        return None, "invalid_github_url"
    if "://" not in text:
        text = "https://" + text
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None, "invalid_github_url"
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("https", "http"):
        return None, "invalid_github_url"
    if parsed.username or parsed.password:
        return None, "invalid_github_url"
    if parsed.query or parsed.fragment:
        return None, "invalid_github_url"
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return None, "invalid_github_url"
    try:
        port = parsed.port
    except ValueError:
        return None, "invalid_github_url"
    if scheme == "http" and hostname not in LOOPBACK_HOSTS:
        return None, "invalid_github_url"

    raw_parts = [p for p in parsed.path.split("/") if p]
    if not raw_parts or len(raw_parts) > 2:
        return None, "invalid_github_url"
    if any(p in (".", "..") for p in raw_parts):
        return None, "invalid_github_url"
    parts = list(raw_parts)
    if len(parts) == 2 and parts[1].lower().endswith(".git"):
        parts[1] = parts[1][:-4]
    if not parts or any(not _SEGMENT_RE.match(p) for p in parts):
        return None, "invalid_github_url"

    hostport = "[%s]" % hostname if ":" in hostname else hostname
    if port:
        hostport = "%s:%s" % (hostport, port)
    url = "%s://%s/%s" % (scheme, hostport, "/".join(parts))
    scope = "organization" if len(parts) == 1 else "repository"
    return {
        "url": url,
        "scope": scope,
        "scheme": scheme,
        "host": hostname,
        "netloc": hostport,
        "segments": parts,
    }, None


def url_scope(raw):
    info, _err = normalize_github_url(raw)
    return info["scope"] if info else ""


def is_github_com(info):
    return info["host"] in ("github.com", "www.github.com")


def web_base_for(info):
    if is_github_com(info):
        return "https://github.com"
    return "%s://%s" % (info["scheme"], info["netloc"])


def api_base_for(info):
    if is_github_com(info):
        return "https://api.github.com"
    return "%s://%s/api/v3" % (info["scheme"], info["netloc"])


def runners_path_for(info):
    if info["scope"] == "organization":
        return "/orgs/%s/actions/runners" % info["segments"][0]
    return "/repos/%s/%s/actions/runners" % (info["segments"][0], info["segments"][1])


def jit_endpoint_for(info):
    return runners_path_for(info) + "/generate-jitconfig"


def normalize_labels(raw):
    """Return a clean list of runner labels, adding self-hosted if missing."""
    if raw is None:
        raw = DEFAULT_LABELS
    if isinstance(raw, (list, tuple)):
        candidates = [str(x) for x in raw]
    else:
        candidates = str(raw).split(",")
    labels = []
    seen = set()
    for item in candidates:
        label = item.strip()
        if not label:
            continue
        if len(label) > 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in label):
            raise ValueError("invalid_runner_labels")
        key = label.lower()
        if key in seen:
            continue
        seen.add(key)
        labels.append(label)
    if not labels:
        labels = DEFAULT_LABELS.split(",")
        seen = {l.lower() for l in labels}
    if "self-hosted" not in seen:
        labels.insert(0, "self-hosted")
    if len(labels) > 100:
        raise ValueError("invalid_runner_labels")
    return labels


def labels_env(labels):
    return ",".join(labels)


def validate_runner_name(raw):
    text = str(raw or "").strip()
    if len(text) > 100:
        return None, "invalid_runner_name"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None, "invalid_runner_name"
    return text, None


def normalize_packages(raw):
    """Return a clean list of Debian package names."""
    packages = []
    for name in re.split(r"[,\s]+", str(raw or "")):
        if not name or name in packages:
            continue
        if not _PACKAGE_RE.fullmatch(name):
            raise ValueError("invalid_extra_packages")
        packages.append(name)
    if len(packages) > MAX_EXTRA_PACKAGES:
        raise ValueError("invalid_extra_packages")
    return packages


def runner_name_base(env, module_id, hostname):
    configured = str(env.get("RUNNER_NAME") or "").strip()
    if configured:
        base = configured
    else:
        base = "%s-%s" % (module_id or "github-runner", hostname or "node")
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base)
    base = base.strip("-._.")
    if not base:
        base = "github-runner"
    return base[:48]


def clean_token(value):
    if value is None:
        return ""
    return re.sub(r"\s+", "", str(value))


def normalize_pem(raw):
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    return text + "\n"


def pem_is_valid_syntax(pem):
    if not pem:
        return False
    return bool(_PEM_RE.search(pem))


def decode_private_key(secrets):
    raw_b64 = str(secrets.get("GITHUB_APP_PRIVATE_KEY_B64") or "").strip()
    if not raw_b64:
        return ""
    try:
        return base64.b64decode(raw_b64.encode("ascii"), validate=True).decode("utf-8")
    except Exception:
        return ""


def is_configured(env, secrets):
    info, err = normalize_github_url(env.get("GITHUB_URL", ""))
    if err or info is None:
        return False
    mode = str(env.get("AUTH_MODE") or "pat").strip().lower()
    if mode == "pat":
        return bool(clean_token(secrets.get("GITHUB_PAT", "")))
    if mode == "app":
        return bool(
            str(env.get("GITHUB_APP_ID") or "").strip()
            and decode_private_key(secrets)
        )
    return False


def build_config(request, current_env, current_secrets):
    """Merge request settings over the current state and validate them.

    Returns a dict with errors, env, secrets and info (normalized URL info).
    Absent request fields keep their saved value; empty secret fields keep
    the saved secret. Validation errors never contain secret values.
    """
    current_env = current_env or {}
    current_secrets = current_secrets or {}
    request = request if isinstance(request, dict) else {}
    errors = []
    seen_errors = set()

    def add_error(field, value, code):
        key = (field, code)
        if key in seen_errors:
            return
        seen_errors.add(key)
        errors.append({
            "field": field,
            "parameter": field,
            "value": value,
            "error": code,
        })

    raw_url = request.get("github_url") if "github_url" in request else current_env.get("GITHUB_URL", "")
    info, url_err = normalize_github_url(raw_url)
    if url_err:
        add_error("github_url", "" if url_err == "github_url_required" else str(raw_url)[:255], url_err)

    raw_mode = request.get("auth_mode") if "auth_mode" in request else current_env.get("AUTH_MODE", "pat")
    auth_mode = str(raw_mode or "").strip().lower()
    if auth_mode not in ("pat", "app"):
        add_error("auth_mode", auth_mode[:32], "invalid_auth_mode")

    existing_pat = clean_token(current_secrets.get("GITHUB_PAT", ""))
    existing_key_b64 = str(current_secrets.get("GITHUB_APP_PRIVATE_KEY_B64") or "").strip()
    secrets_out = {}

    if auth_mode == "pat":
        if "github_pat" in request and request.get("github_pat") is not None:
            pat = clean_token(request.get("github_pat"))
        else:
            pat = ""
        if not pat:
            pat = existing_pat
        if not pat:
            add_error("github_pat", "", "github_pat_required")
        else:
            secrets_out["GITHUB_PAT"] = pat
    elif auth_mode == "app":
        raw_app_id = request.get("github_app_id") if "github_app_id" in request else current_env.get("GITHUB_APP_ID", "")
        app_id = str(raw_app_id or "").strip()
        if not app_id:
            add_error("github_app_id", "", "github_app_id_required")
        elif not app_id.isdigit() or len(app_id) > 20:
            add_error("github_app_id", app_id[:32], "invalid_github_app_id")

        raw_inst = (
            request.get("github_app_installation_id")
            if "github_app_installation_id" in request
            else current_env.get("GITHUB_APP_INSTALLATION_ID", "")
        )
        inst_id = str(raw_inst or "").strip()
        # Optional: when empty, the installation is looked up on GitHub
        if inst_id and (not inst_id.isdigit() or len(inst_id) > 20):
            add_error("github_app_installation_id", inst_id[:32], "invalid_github_app_installation_id")

        raw_key = request.get("github_app_private_key", "")
        pem = normalize_pem(raw_key)
        if pem:
            if not pem_is_valid_syntax(pem):
                add_error("github_app_private_key", "", "invalid_private_key")
                key_b64 = ""
            else:
                key_b64 = base64.b64encode(pem.encode("utf-8")).decode("ascii")
        else:
            key_b64 = existing_key_b64
            if not key_b64:
                add_error("github_app_private_key", "", "github_app_private_key_required")
        if key_b64:
            secrets_out["GITHUB_APP_PRIVATE_KEY_B64"] = key_b64
    else:
        app_id = ""
        inst_id = ""

    raw_name = request.get("runner_name") if "runner_name" in request else current_env.get("RUNNER_NAME", "")
    runner_name, name_err = validate_runner_name(raw_name)
    if name_err:
        add_error("runner_name", str(raw_name or "")[:100], name_err)

    raw_labels = request.get("runner_labels") if "runner_labels" in request else current_env.get("RUNNER_LABELS", DEFAULT_LABELS)
    try:
        labels = normalize_labels(raw_labels)
        labels_text = labels_env(labels)
    except ValueError:
        labels = None
        labels_text = DEFAULT_LABELS
        add_error("runner_labels", str(raw_labels or "")[:100], "invalid_runner_labels")

    raw_group = (
        request.get("runner_group_id")
        if "runner_group_id" in request
        else current_env.get("RUNNER_GROUP_ID", str(DEFAULT_RUNNER_GROUP_ID))
    )
    try:
        group_id = int(raw_group)
    except (TypeError, ValueError):
        group_id = 0
    if group_id < 1 or group_id > 100000:
        add_error("runner_group_id", str(raw_group or "")[:32], "invalid_runner_group_id")
        group_id = DEFAULT_RUNNER_GROUP_ID

    if "expose_podman_socket" in request:
        expose_socket = parse_bool(request.get("expose_podman_socket"), False)
    else:
        expose_socket = parse_bool(current_env.get("EXPOSE_PODMAN_SOCKET"), False)

    raw_mem = (
        request.get("job_memory_limit")
        if "job_memory_limit" in request
        else current_env.get("JOB_MEMORY_LIMIT", DEFAULT_JOB_MEMORY_LIMIT)
    )
    mem_limit = str(raw_mem or "").strip()
    if mem_limit and not _MEMORY_RE.match(mem_limit):
        add_error("job_memory_limit", mem_limit[:32], "invalid_memory_limit")

    raw_cpu = (
        request.get("job_cpu_limit")
        if "job_cpu_limit" in request
        else current_env.get("JOB_CPU_LIMIT", DEFAULT_JOB_CPU_LIMIT)
    )
    cpu_limit = str(raw_cpu or "").strip()
    if cpu_limit:
        try:
            cpu_ok = bool(_CPU_RE.match(cpu_limit)) and float(cpu_limit) > 0
        except ValueError:
            cpu_ok = False
        if not cpu_ok:
            add_error("job_cpu_limit", cpu_limit[:32], "invalid_cpu_limit")

    raw_shm = (
        request.get("shm_size_mb")
        if "shm_size_mb" in request
        else current_env.get("SHM_SIZE_MB", str(DEFAULT_SHM_SIZE_MB))
    )
    try:
        shm_mb = int(raw_shm)
    except (TypeError, ValueError):
        shm_mb = 0
    if shm_mb < 64 or shm_mb > 16384:
        add_error("shm_size_mb", str(raw_shm or "")[:16], "invalid_shm_size")
        shm_mb = DEFAULT_SHM_SIZE_MB

    raw_cache = (
        request.get("cache_max_gb")
        if "cache_max_gb" in request
        else current_env.get("CACHE_MAX_GB", str(DEFAULT_CACHE_MAX_GB))
    )
    try:
        cache_max_gb = int(raw_cache)
    except (TypeError, ValueError):
        cache_max_gb = -1
    if cache_max_gb < 0 or cache_max_gb > 1000:
        add_error("cache_max_gb", str(raw_cache or "")[:16], "invalid_cache_max_gb")
        cache_max_gb = DEFAULT_CACHE_MAX_GB

    def pick_int(req_key, env_key, default, minimum, maximum):
        if req_key in request:
            raw = request.get(req_key)
        else:
            raw = current_env.get(env_key) or default
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = minimum - 1
        if value < minimum or value > maximum:
            add_error(req_key, str(raw or "")[:16], "invalid_" + req_key)
            value = default
        return value

    runner_slots = pick_int("runner_slots", "RUNNER_SLOTS", 1, 1, MAX_SLOTS)
    dep_cache_max_gb = pick_int(
        "dep_cache_max_gb", "DEP_CACHE_MAX_GB", DEFAULT_DEP_CACHE_MAX_GB, 0, 1000
    )
    if "dependency_cache" in request:
        dependency_cache = parse_bool(request.get("dependency_cache"), True)
    else:
        dependency_cache = parse_bool(current_env.get("DEPENDENCY_CACHE"), True)

    if "extra_packages" in request:
        raw_packages = request.get("extra_packages")
    else:
        raw_packages = current_env.get("EXTRA_PACKAGES", "")
    try:
        packages = normalize_packages(raw_packages)
    except ValueError:
        packages = []
        add_error("extra_packages", str(raw_packages or "")[:100], "invalid_extra_packages")

    def pick_text(req_key, env_key):
        value = request.get(req_key) if req_key in request else current_env.get(env_key, "")
        return str(value or "").strip()[:20]

    app_id_env = pick_text("github_app_id", "GITHUB_APP_ID")
    inst_env = pick_text("github_app_installation_id", "GITHUB_APP_INSTALLATION_ID")

    env_out = {
        "GITHUB_URL": info["url"] if info else "",
        "AUTH_MODE": auth_mode,
        "RUNNER_NAME": runner_name or "",
        "RUNNER_LABELS": labels_text,
        "RUNNER_GROUP_ID": str(group_id),
        "EXPOSE_PODMAN_SOCKET": "true" if expose_socket else "false",
        "JOB_MEMORY_LIMIT": mem_limit,
        "JOB_CPU_LIMIT": cpu_limit,
        "SHM_SIZE_MB": str(shm_mb),
        "CACHE_MAX_GB": str(cache_max_gb),
        "RUNNER_SLOTS": str(runner_slots),
        "DEPENDENCY_CACHE": "true" if dependency_cache else "false",
        "DEP_CACHE_MAX_GB": str(dep_cache_max_gb),
        "EXTRA_PACKAGES": ",".join(packages),
        "GITHUB_APP_ID": app_id_env,
        "GITHUB_APP_INSTALLATION_ID": inst_env,
    }
    # The saved links belong to the App ID they were saved with
    same_app = app_id_env and app_id_env == str(current_env.get("GITHUB_APP_ID") or "").strip()
    for key in APP_LINK_KEYS:
        env_out[key] = str(current_env.get(key) or "") if same_app else ""

    if errors:
        return {"errors": errors, "env": env_out, "secrets": secrets_out, "info": info}
    return {"errors": [], "env": env_out, "secrets": secrets_out, "info": info}


def display_settings(env):
    """Return the non-secret settings in the shape used by the UI."""
    env = env or {}
    raw_url = str(env.get("GITHUB_URL") or "").strip()
    info, _err = normalize_github_url(raw_url)
    labels = str(env.get("RUNNER_LABELS") or DEFAULT_LABELS).strip() or DEFAULT_LABELS

    def as_int(key, default, minimum=None, maximum=None):
        try:
            value = int(env.get(key, default))
        except (TypeError, ValueError):
            value = default
        if minimum is not None and value < minimum:
            return default
        if maximum is not None and value > maximum:
            return default
        return value

    auth_mode = str(env.get("AUTH_MODE") or "pat").strip().lower()
    if auth_mode not in ("pat", "app"):
        auth_mode = "pat"
    try:
        packages = normalize_packages(env.get("EXTRA_PACKAGES"))
    except ValueError:
        packages = []
    return {
        "github_url": info["url"] if info else raw_url,
        "scope": info["scope"] if info else "",
        "auth_mode": auth_mode,
        "github_app_id": str(env.get("GITHUB_APP_ID") or ""),
        "github_app_installation_id": str(env.get("GITHUB_APP_INSTALLATION_ID") or ""),
        "github_app_slug": str(env.get("GITHUB_APP_SLUG") or ""),
        "github_app_install_url": str(env.get("GITHUB_APP_INSTALL_URL") or ""),
        "github_app_settings_url": str(env.get("GITHUB_APP_SETTINGS_URL") or ""),
        "runner_name": str(env.get("RUNNER_NAME") or ""),
        "runner_labels": labels,
        "runner_group_id": as_int("RUNNER_GROUP_ID", DEFAULT_RUNNER_GROUP_ID, 1, 100000),
        "expose_podman_socket": parse_bool(env.get("EXPOSE_PODMAN_SOCKET"), False),
        "job_memory_limit": str(env.get("JOB_MEMORY_LIMIT") if env.get("JOB_MEMORY_LIMIT") is not None else DEFAULT_JOB_MEMORY_LIMIT),
        "job_cpu_limit": str(env.get("JOB_CPU_LIMIT") if env.get("JOB_CPU_LIMIT") is not None else DEFAULT_JOB_CPU_LIMIT),
        "shm_size_mb": as_int("SHM_SIZE_MB", DEFAULT_SHM_SIZE_MB, 64, 16384),
        "cache_max_gb": as_int("CACHE_MAX_GB", DEFAULT_CACHE_MAX_GB, 0, 1000),
        "runner_slots": as_int("RUNNER_SLOTS", 1, 1, MAX_SLOTS),
        "dependency_cache": parse_bool(env.get("DEPENDENCY_CACHE"), True),
        "dep_cache_max_gb": as_int("DEP_CACHE_MAX_GB", DEFAULT_DEP_CACHE_MAX_GB, 0, 1000),
        "extra_packages": ",".join(packages),
    }


def volume_mountpoint(volume, podman_cmd="podman"):
    """Return the host mount point of a named volume, creating the volume."""
    def podman(*args):
        return subprocess.run(
            [podman_cmd] + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30,
        )

    try:
        proc = podman("volume", "inspect", "--format", "{{.Mountpoint}}", volume)
        if proc.returncode != 0:
            podman("volume", "create", volume)
            proc = podman("volume", "inspect", "--format", "{{.Mountpoint}}", volume)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Cannot prepare the %s volume: %s" % (volume, exc))
    path = proc.stdout.strip()
    if proc.returncode != 0 or not path:
        raise RuntimeError(
            "Cannot inspect the %s volume: %s" % (volume, (proc.stderr or "").strip()[:200])
        )
    return path


def depcache_mountpoint(podman_cmd="podman"):
    """Return the host mount point of runner-depcache, creating the volume."""
    return volume_mountpoint(DEP_VOLUME, podman_cmd)


def prepare_buildcache(mountpoint):
    """Create the persistent Podman/Buildah storage directory in a build cache.

    It is bind-mounted at ~/.local/share/containers of the container, so
    images and layers built by a job stay in the slot's build cache. The
    directory itself is kept by pruning and clear-cache: a waiting container
    has it mounted.
    """
    path = os.path.join(mountpoint, "containers")
    os.makedirs(path, exist_ok=True)
    return path


def build_volume_candidates(slot=1):
    """Return the build cache volumes of a slot: canonical, then recovery."""
    return [
        slot_volume(BUILD_VOLUME, slot),
        slot_volume(BUILD_RECOVERY_VOLUME, slot),
    ]


def path_facts(path):
    """Describe the owner and mode of a path and its parent for errors."""
    parts = []
    path = str(path or "")
    for item in (path, os.path.dirname(path.rstrip("/"))):
        if not item or item in parts:
            continue
        try:
            st = os.stat(item)
            parts.append("%s owner=%d:%d mode=%04o" % (
                item, st.st_uid, st.st_gid, st.st_mode & 0o7777))
        except OSError as exc:
            parts.append("%s: %s" % (item, exc))
    return ", ".join(parts)


def _repair_buildcache_unshare(mountpoint, podman_cmd):
    """Fix the volume directory owner and mode as root of the user namespace."""
    volume_dir = os.path.dirname(mountpoint.rstrip("/"))
    script = (
        'set -e; chmod 0755 "$1" 2>/dev/null || true; '
        'if [ -d "$2" ]; then chmod 0755 "$2" 2>/dev/null || true; fi; '
        'mkdir -p "$2/containers"; chmod 0755 "$2" "$2/containers"; '
        'chown -R 0:0 "$1" "$2"'
    )
    proc = subprocess.run(
        [podman_cmd, "unshare", "sh", "-c", script, "sh", volume_dir, mountpoint],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "").strip()[-300:] or
                           "podman unshare exited %d" % proc.returncode)


def _repair_buildcache_container(volume, image, podman_cmd):
    """Create containers/ and set it to the runner UID from a root-in-userns helper."""
    name = "github-runner-buildcache-repair-%d-%s" % (os.getpid(), uuid.uuid4().hex[:8])
    script = (
        'set -e; mkdir -p "/data/%s/containers"; '
        'chmod 0755 "/data/%s" "/data/%s/containers"; '
        'chown -R 1000:1000 "/data/%s" "/data/%s/containers"'
    ) % ((volume,) * 5)
    command = [
        podman_cmd, "run", "--rm", "--network=none",
        "--userns=keep-id:uid=1000,gid=1000", "--user=0",
        "--security-opt=label=level:s0",
        "--name=%s" % name,
        "--volume=%s:/data/%s:z" % (volume, volume),
        "--entrypoint=/bin/sh", image, "-c", script,
    ]
    code, _output, detail = run_cache_container(command, name, 120)
    if code != 0:
        raise RuntimeError(detail or "helper container exited %s" % code)


def _recreate_buildcache_volume(volume, podman_cmd):
    """Discard a broken build cache volume and create an empty one."""
    rm = subprocess.run(
        [podman_cmd, "volume", "rm", "-f", volume],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60,
    )
    if rm.returncode != 0:
        raise RuntimeError("volume rm: %s" % ((rm.stderr or rm.stdout or "").strip()[-200:]))
    create = subprocess.run(
        [podman_cmd, "volume", "create", volume],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60,
    )
    if create.returncode != 0:
        raise RuntimeError("volume create: %s" % ((create.stderr or create.stdout or "").strip()[-200:]))
    mountpoint = volume_mountpoint(volume, podman_cmd)
    prepare_buildcache(mountpoint)
    return mountpoint


def prepare_buildcache_volume(slot=1, podman_cmd="podman", app_image=""):
    """Return (volume, mountpoint) of a usable build cache for one slot.

    A healthy volume is used unchanged. If the host cannot create or access
    containers/ inside it (bad owner or mode on _data or the volume
    directory, or a missing _data under an unwritable parent), repair the
    ownership and mode as root of the module user's namespace, optionally
    from a helper container of the app image, then recreate the volume. If
    the canonical volume is still unusable, use the recovery volume for the
    slot. Never touches the tool or dependency cache volumes.
    """
    errors = []
    for volume in build_volume_candidates(slot):
        mountpoint = None
        try:
            mountpoint = volume_mountpoint(volume, podman_cmd)
            try:
                prepare_buildcache(mountpoint)
                return volume, mountpoint
            except OSError as exc:
                errors.append("%s: %s (%s)" % (volume, exc, path_facts(mountpoint)))
            repairs = [("unshare", lambda: _repair_buildcache_unshare(mountpoint, podman_cmd))]
            if app_image:
                repairs.append(("container", lambda: _repair_buildcache_container(volume, app_image, podman_cmd)))
            for label, repair in repairs:
                try:
                    repair()
                    prepare_buildcache(mountpoint)
                    return volume, mountpoint
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    errors.append("%s repair %s: %s (%s)" % (
                        volume, label, exc, path_facts(mountpoint)))
            try:
                mountpoint = _recreate_buildcache_volume(volume, podman_cmd)
                return volume, mountpoint
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                errors.append("%s recreate: %s (%s)" % (volume, exc, path_facts(mountpoint)))
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            errors.append("%s: %s" % (volume, exc))
    raise RuntimeError(
        "Cannot prepare a usable build cache volume for slot %d: %s" % (slot, " | ".join(errors))
    )


def prepare_depcache_binds(mountpoint, slot=1):
    """Create the directories that are bind-mounted into the container of a slot."""
    slot_dir = os.path.join(mountpoint, "slot-%d" % slot)
    for source, _target in DEPCACHE_BINDS:
        os.makedirs(os.path.join(slot_dir, source), exist_ok=True)
    return slot_dir


def cache_volumes():
    """Return {name: mountpoint} of the existing cache volumes of all slots.

    Volumes of slots that have been removed are included.
    """
    proc = subprocess.run(
        ["podman", "volume", "ls", "--format", "{{.Name}} {{.Mountpoint}}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
        check=True,
    )
    found = dict(line.split(None, 1) for line in proc.stdout.splitlines() if " " in line)
    names = []
    for slot in all_slots():
        names.append(slot_volume(TOOL_VOLUME, slot))
        names.extend(build_volume_candidates(slot))
    return {name: found[name] for name in names + [DEP_VOLUME] if name in found}


def cache_container_args(image, volumes, name=None):
    """Return a podman command with the cache volumes in /data and a shell.

    Root in the user namespace can read and remove what jobs leave behind:
    files created with sudo and the read-only modules of Go. A named
    container can be removed when its client times out; it keeps running
    otherwise.
    """
    args = [
        "podman", "run", "--rm", "--network=none",
        "--userns=keep-id:uid=1000,gid=1000",
        "--user=0",
        # The runner must be able to read the lock file if it is created here
        "--security-opt=label=level:s0",
        "--entrypoint=/bin/sh",
    ]
    if name:
        args.insert(2, "--name=%s" % name)
    # Shared label: a private one (:Z) would lock a running job out
    args += ["--volume=%s:/data/%s:z" % (vol, vol) for vol in volumes]
    return args + [image, "-c"]


def run_cache_container(command, name, timeout):
    """Run a named cache container; kill it if the client times out.

    subprocess.run kills only the podman client on timeout, not the container.
    Returns (exit code, stdout, error text); the exit code is None on timeout.
    """
    try:
        proc = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(
                [command[0], "rm", "-f", name],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        return None, "", "no answer in %d seconds" % timeout
    except OSError as exc:
        return 127, "", str(exc)
    return proc.returncode, proc.stdout, (proc.stderr or "").strip()[-300:]


def cache_kind(volume):
    """Return tool, build or dependency for a name of cache_volumes()."""
    if volume == DEP_VOLUME:
        return "dependency"
    return "build" if volume.startswith(BUILD_VOLUME) else "tool"


def service_state(slot=1):
    """Return the systemd state of the unit of one slot."""
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "is-active", unit_name(slot)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return proc.stdout.decode("ascii", "replace").strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def runner_status(base, slot=1):
    """Combine the unit state of a slot with the last report of its supervisor."""
    base = state_dir(base)
    data = read_json(slot_file(base, RUNNER_STATUS_FILE, slot))
    state = service_state(slot)
    active = state in ("active", "reloading")
    configured = is_configured(load_environment(base), load_secrets(base))
    if not configured:
        phase = "not_configured"
    elif not active:
        # The report is stale when nothing is there to update it
        phase = "starting" if state == "activating" else "stopped"
    else:
        phase = str(data.get("phase") or "starting")
    live = active and configured
    try:
        last_error = slot_file(base, LAST_ERROR_FILE, slot).read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        last_error = ""
    return {
        "phase": phase,
        "configured": configured,
        "service_active": active,
        "service_state": state,
        "since": str(data.get("since") or "") if live else "",
        "message": str(data.get("message") or "") if live else "",
        "last_error": last_error.strip()[:2000],
        "next_retry_at": str(data.get("next_retry_at") or "") if live else "",
        "runner_name": str(data.get("runner_name") or "") if live else "",
        "runner_version": str(data.get("runner_version") or ""),
        "github_status": str(data.get("github_status") or "unknown") if live else "unknown",
        "github_checked_at": str(data.get("github_checked_at") or "") if live else "",
        "job": data.get("job") if live else None,
        "recent_jobs": data.get("recent_jobs") or [],
        "jobs_total": int(data.get("jobs_total") or 0),
        "jobs_failed": int(data.get("jobs_failed") or 0),
        "warnings": data.get("warnings") or [],
    }


# The phase of the instance is the first of these that a slot has
_PHASE_ORDER = (
    "busy", "idle", "reconnecting", "updating", "connecting", "starting",
    "waiting_app", "error", "stopped", "not_configured",
)
_SLOT_FIELDS = (
    "phase", "service_active", "service_state", "since", "message", "last_error",
    "next_retry_at", "runner_name", "github_status", "job", "warnings",
)


def instance_status(base):
    """Status of the whole instance, with one entry per slot in slots."""
    count = display_settings(load_environment(base))["runner_slots"]
    slots = [dict(runner_status(base, n), slot=n) for n in range(1, count + 1)]

    # The other fields come from the slot that gives the phase
    result = dict(min(slots, key=lambda s: _PHASE_ORDER.index(s["phase"])))
    del result["slot"]
    active = [s["service_state"] for s in slots if s["service_active"]]
    if active:
        result.update(service_active=True, service_state=active[0])
    # A problem must show up also when another slot works
    problems = sorted(slots, key=lambda s: s["phase"] != "error")
    for key in ("message", "last_error", "next_retry_at"):
        result[key] = next((s[key] for s in problems if s[key]), "")
    result["runner_version"] = result["runner_version"] or next(
        (s["runner_version"] for s in slots if s["runner_version"]), ""
    )
    jobs = [dict(job, slot=s["slot"]) for s in slots for job in s["recent_jobs"]]
    jobs.sort(key=lambda job: str(job.get("finished_at") or ""), reverse=True)
    result.update(
        recent_jobs=jobs[:10],
        jobs_total=sum(s["jobs_total"] for s in slots),
        jobs_failed=sum(s["jobs_failed"] for s in slots),
        warnings=list(dict.fromkeys(w for s in slots for w in s["warnings"])),
        runner_slots=count,
        slots=[{key: s[key] for key in ("slot",) + _SLOT_FIELDS} for s in slots],
    )
    return result
