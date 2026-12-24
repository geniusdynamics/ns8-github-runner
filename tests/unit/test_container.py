#!/usr/bin/env python3

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Tests of the shell code of the runner container (container/).

The functions run on the host with a temporary HOME and cache directory. sudo,
apt-get and apt-cache are replaced by small scripts on PATH.
"""

import fcntl
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHES = ROOT / "container" / "caches.sh"
HOOK = ROOT / "container" / "job-started.sh"


def exclusive_lock(path):
    """Take the exclusive lock without waiting; return the descriptor or None."""
    fd = os.open(str(path), os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


@unittest.skipUnless(shutil.which("flock"), "flock is not installed")
class ContainerScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home = base / "home"
        self.cache = base / "cache"
        self.bin = base / "bin"
        for path in (self.home, self.cache, self.bin):
            path.mkdir()
        self.calls = base / "calls"
        self.fake("sudo", '[ "$1" = -n ] && shift\nexec "$@"\n')
        self.fake("apt-get", 'echo "apt-get $*" >> "%s"\n' % self.calls)
        self.fake("apt-cache", 'case "$2" in cowsay|libfoo2) echo "$2" ;; lib.foo) echo libxfoo ;; esac\n')
        # The hook and its library lie side by side, as in the image
        (base / "lib").mkdir()
        for script in (CACHES, HOOK):
            shutil.copy(script, base / "lib" / script.name)

    def tearDown(self):
        self.tmp.cleanup()

    def fake(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\n" + body)
        path.chmod(0o755)

    def run_bash(self, script, **env):
        environment = {
            "PATH": "%s:%s" % (self.bin, os.environ["PATH"]),
            "HOME": str(self.home),
            "DEPCACHE_DIR": str(self.cache),
        }
        environment.update(env)
        return subprocess.run(
            ["bash", "-c", "set -euo pipefail\nsource %s\n%s" % (CACHES, script)],
            env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60,
        )

    def fill(self, name, megabytes):
        path = self.cache / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "blob").write_bytes(os.urandom(1024) * 1024 * megabytes)
        return path

    def environment_of(self, **env):
        proc = self.run_bash("setup_dependency_caches\nenv -0", **env)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        return dict(item.split("=", 1) for item in proc.stdout.split("\0") if "=" in item)

    def fake_du(self):
        # du output as GNU du prints it, with the sizes scaled by a thousand
        # against the GB limit of the test; a small Python helper keeps NUL
        # records and names with newlines intact
        self.fake("du", """
exec %s - "$@" <<'PYDU'
import subprocess, sys
args = sys.argv[1:]
zero = "-0" in args
out = subprocess.check_output(["/usr/bin/du"] + args)
for record in out.split(b"\\0" if zero else b"\\n"):
    if not record:
        continue
    kb, _, name = record.partition(b"\\t")
    sys.stdout.buffer.write(b"%%d\\t%%s" %% (int(kb) * 1000, name) + (b"\\0" if zero else b"\\n"))
PYDU
""" % sys.executable)

    def test_tools_use_the_cache_without_links(self):
        env = self.environment_of(RUNNER_SLOT="2")
        shared, slot = str(self.cache), str(self.cache / "slot-2")
        for name in ("PIP_CACHE_DIR", "UV_CACHE_DIR", "GOMODCACHE", "GOCACHE",
                     "COREPACK_HOME", "PLAYWRIGHT_BROWSERS_PATH"):
            self.assertTrue(env[name].startswith(shared + "/"), name)
            self.assertNotIn("/slot-", env[name], name)
        for name in ("PUPPETEER_CACHE_DIR", "CYPRESS_CACHE_FOLDER", "COMPOSER_CACHE_DIR",
                     "NUGET_PACKAGES", "BUN_INSTALL_CACHE_DIR", "DENO_DIR"):
            self.assertTrue(env[name].startswith(slot + "/"), name)
        self.assertEqual(env["PLAYWRIGHT_SKIP_BROWSER_GC"], "1")
        self.assertEqual(env["UV_LINK_MODE"], "copy")
        self.assertIn("%s/pnpm-store" % shared, (self.home / ".config/pnpm/rc").read_text())
        self.assertIn("%s/pnpm-store" % shared, (self.home / ".config/pnpm/config.yaml").read_text())
        # npm, Maven, Gradle, Cargo, Yarn and the others are bind-mounted at
        # their standard paths from the slot directory: no links in $HOME,
        # so actions/cache archives real directories
        self.assertNotIn("npm_config_cache", env)
        for path in self.home.rglob("*"):
            if ".config/pnpm" in path.parts:
                continue
            self.assertFalse(path.is_symlink(), path)
        for parent in (".gradle", ".m2", ".cargo", ".npm"):
            self.assertFalse((self.home / parent).exists(), parent)

    def test_slots_do_not_share_the_directories_of_unsafe_tools(self):
        first = self.environment_of(RUNNER_SLOT="1")
        other = self.environment_of(RUNNER_SLOT="2")
        # Concurrency-safe downloads are shared; the others are per slot
        self.assertEqual(first["PIP_CACHE_DIR"], other["PIP_CACHE_DIR"])
        self.assertEqual(first["GOMODCACHE"], other["GOMODCACHE"])
        self.assertNotEqual(first["PUPPETEER_CACHE_DIR"], other["PUPPETEER_CACHE_DIR"])

    def test_disabled(self):
        env = self.environment_of(DEPENDENCY_CACHE="false")
        self.assertNotIn("PIP_CACHE_DIR", env)
        self.assertNotIn("PLAYWRIGHT_BROWSERS_PATH", env)
        self.assertNotIn("PUPPETEER_CACHE_DIR", env)
        self.assertFalse((self.home / ".config/pnpm").exists())

    def test_prune_removes_the_largest_tools_first(self):
        small = self.fill("pip", 1)
        big = self.fill("slot-2/maven", 3)
        self.fake_du()
        proc = self.run_bash("prune_dependency_cache", DEP_CACHE_MAX_GB="2")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertFalse(big.exists(), proc.stdout)
        self.assertTrue(small.exists(), proc.stdout)
        self.assertTrue((self.cache / ".lock").exists())

    def test_prune_disabled_and_below_limit(self):
        kept = self.fill("pip", 2)
        for limit in ("0", "30", "nonsense"):
            proc = self.run_bash("prune_dependency_cache", DEP_CACHE_MAX_GB=limit)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertTrue(kept.exists(), limit)

    def test_prune_keeps_bind_mount_directories_and_empties_them(self):
        # A waiting container has these directories bind-mounted
        size = 2 * 1024 * 1024 + 1
        for name in ("slot-1/npm", "slot-1/maven-repository", "slot-1/gradle-caches"):
            (self.cache / name / "deep").mkdir(parents=True)
            (self.cache / name / "deep" / "blob").write_bytes(b"x" * size)
        (self.cache / "slot-1/other").mkdir()
        (self.cache / "slot-1/other/blob").write_bytes(b"x" * size)
        (self.cache / "pip").mkdir()
        (self.cache / "pip/blob").write_bytes(b"x" * size)
        self.fake_du()
        proc = self.run_bash("prune_dependency_cache", DEP_CACHE_MAX_GB="1")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("Clearing %s/slot-1/npm" % self.cache, proc.stdout)
        for name in ("slot-1/npm", "slot-1/maven-repository", "slot-1/gradle-caches"):
            self.assertTrue((self.cache / name).is_dir(), name)
            self.assertEqual(list((self.cache / name).iterdir()), [], name)
        self.assertFalse((self.cache / "slot-1/other").exists())
        self.assertFalse((self.cache / "pip").exists())

    def test_bind_dir_list_matches_the_module(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "conf", ROOT / "imageroot" / "pypkg" / "github_runner_conf.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        listed = re.search(r"SLOT_BIND_DIRS=\((.*?)\n\)", CACHES.read_text(), re.S).group(1).split()
        self.assertEqual(listed, [source for source, _target in module.DEPCACHE_BINDS])

    def test_slot_ownership_is_repaired_while_another_job_holds_the_lock(self):
        self.cache.mkdir(exist_ok=True)
        lock = self.cache / ".lock"
        lock.touch()
        slot2 = self.cache / "slot-2"
        (slot2 / "npm").mkdir(parents=True)
        self.fake("sudo", """
[ "$1" = -n ] && shift
printf '%%s\\n' "$*" >> "%s"
if [ "$1" = find ]; then exit 0; fi
exec "$@"
""" % self.calls)
        holder = os.open(str(lock), os.O_RDONLY)
        fcntl.flock(holder, fcntl.LOCK_SH)
        try:
            proc = self.run_bash("prune_dependency_cache", RUNNER_SLOT="2", DEP_CACHE_MAX_GB="1")
        finally:
            os.close(holder)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        logged = self.calls.read_text()
        self.assertIn("find %s -xdev" % slot2, logged)
        self.assertNotIn("find %s -xdev" % self.cache + " !", logged)
        self.assertNotIn("du ", logged)

    def test_root_owned_cache_files_are_given_back_under_the_lock(self):
        self.fake("sudo", """
[ "$1" = -n ] && shift
printf '%%s\\\\n' "$*" >> "%s"
if [ "$1" = find ]; then exit 0; fi
exec "$@"
""" % self.calls)
        proc = self.run_bash("prune_dependency_cache", DEP_CACHE_MAX_GB="0")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        logged = self.calls.read_text()
        self.assertIn("find %s -xdev" % self.cache, logged)
        self.assertIn("! -uid %d -o ! -gid %d" % (os.getuid(), os.getgid()), logged)
        self.assertIn("chown -h %d:%d --" % (os.getuid(), os.getgid()), logged)
        # With dependency_cache off there is nothing to repair
        self.calls.unlink()
        proc = self.run_bash("prune_dependency_cache", DEPENDENCY_CACHE="false")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertNotIn("find ", self.calls.read_text())

    def test_a_directory_name_cannot_inject_commands_into_pruning(self):
        marker = Path(self.tmp.name) / "pwned"
        name = "slot-1/bad\n$(touch %s)" % marker
        victim = self.cache / name
        victim.mkdir(parents=True)
        (victim / "blob").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
        self.fake_du()
        proc = self.run_bash("prune_dependency_cache", DEP_CACHE_MAX_GB="1")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertFalse(marker.exists())
        self.assertFalse(victim.exists(), proc.stdout)

    def test_job_lock_stops_maintenance(self):
        kept = self.fill("pip", 3)
        self.cache.mkdir(exist_ok=True)
        lock = self.cache / ".lock"
        lock.touch()
        self.fake_du()
        # A sleeper of its own session, to stop it by name afterwards
        self.fake("setsid", 'echo $$ > "%s/holder"\nexec "$@"\n' % self.tmp.name)
        start = time.monotonic()
        hook = subprocess.run(
            ["bash", str(HOOK)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
            env={"PATH": "%s:%s" % (self.bin, os.environ["PATH"]), "DEPCACHE_DIR": str(self.cache),
                 "HOME": str(self.home), "RUNNER_TOOL_CACHE": str(Path(self.tmp.name) / "tool")},
        )
        # The hook returns at once and leaves the lock held
        self.assertEqual(hook.returncode, 0, hook.stdout)
        self.assertLess(time.monotonic() - start, 10)
        holder_file = Path(self.tmp.name) / "holder"
        for _ in range(100):
            if holder_file.exists() and holder_file.read_text().strip():
                break
            time.sleep(0.05)
        holder = int(holder_file.read_text())
        try:
            self.assertIsNone(exclusive_lock(lock))
            proc = self.run_bash("prune_dependency_cache", DEP_CACHE_MAX_GB="1")
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertTrue(kept.exists(), proc.stdout)
        finally:
            os.kill(holder, signal.SIGTERM)
        for _ in range(100):
            fd = exclusive_lock(lock)
            if fd is not None:
                os.close(fd)
                break
            time.sleep(0.05)
        self.run_bash("prune_dependency_cache", DEP_CACHE_MAX_GB="1")
        self.assertFalse(kept.exists())

    def test_hook_never_fails_without_a_lock_file(self):
        proc = subprocess.run(
            ["bash", str(HOOK)], timeout=30,
            env={"PATH": os.environ["PATH"], "DEPCACHE_DIR": str(self.cache)},
        )
        self.assertEqual(proc.returncode, 0)

    def test_hook_repairs_only_the_android_sdk_link(self):
        # The caches are real directories (bind mounts), nothing to relink;
        # the tool cache can have been cleared while the runner waited
        tools = Path(self.tmp.name) / "tool"
        (self.cache / ".lock").touch()
        self.fake("setsid", "exit 0\n")
        hook = subprocess.run(
            ["bash", str(Path(self.tmp.name) / "lib" / "job-started.sh")],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
            env={"PATH": "%s:%s" % (self.bin, os.environ["PATH"]), "HOME": str(self.home),
                 "DEPCACHE_DIR": str(self.cache), "RUNNER_TOOL_CACHE": str(tools)},
        )
        self.assertEqual(hook.returncode, 0, hook.stdout)
        self.assertTrue((tools / "android-sdk/cmdline-tools/latest/bin/sdkmanager").is_symlink())
        self.assertEqual(list(self.home.iterdir()), [], "the hook must not create links in HOME")

    def test_extra_packages(self):
        proc = self.run_bash("install_extra_packages", EXTRA_PACKAGES="cowsay libfoo2")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        calls = self.calls.read_text().splitlines()
        self.assertEqual(calls[0], "apt-get -q update")
        self.assertTrue(calls[1].endswith("-- cowsay libfoo2"), calls[1])
        self.assertIn("--no-install-recommends", calls[1])

    def test_extra_package_with_many_longer_names(self):
        # apt-cache lists every name with the prefix, the wanted one first:
        # grep -q used to stop early and fail the pipeline under pipefail
        self.fake("apt-cache", 'echo "$2"\nfor i in $(seq 1 20000); do echo "$2-$i"; done\n')
        proc = self.run_bash("install_extra_packages", EXTRA_PACKAGES="cowsay")
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_no_extra_packages(self):
        proc = self.run_bash("install_extra_packages", EXTRA_PACKAGES="")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertFalse(self.calls.exists())

    def test_bad_extra_packages(self):
        for bad in ("-o", "sudo-", "a/b", "pkg=1.0", "x:arm64", "foo;id", "$(id)", "UPPER", "a"):
            proc = self.run_bash("install_extra_packages", EXTRA_PACKAGES="cowsay " + bad)
            self.assertNotEqual(proc.returncode, 0, bad)
            self.assertFalse(self.calls.exists(), bad)
        # A name that apt would read as a pattern is not a package
        for unknown in ("lib.foo", "nothere"):
            proc = self.run_bash("install_extra_packages", EXTRA_PACKAGES=unknown)
            self.assertNotEqual(proc.returncode, 0, unknown)
            self.assertIn("unknown extra package", proc.stdout)
            self.assertNotIn("install", self.calls.read_text())

    def test_names_are_validated_like_in_the_module(self):
        """The container and the module must accept the same package names."""
        expression = r"^[a-z0-9][a-z0-9+.-]{0,62}[a-z0-9+]$"
        self.assertIn(expression, CACHES.read_text())
        module = (ROOT / "imageroot" / "pypkg" / "github_runner_conf.py").read_text()
        self.assertIn(expression.strip("^$"), module)


    def test_buildah_npm_cache_is_seeded_only_when_empty(self):
        tools = Path(self.tmp.name) / "tools"
        tmp = Path(self.tmp.name) / "buildtmp"
        tools.mkdir()
        tmp.mkdir()
        home = self.home
        (home / ".npm" / "_cacache").mkdir(parents=True)
        (home / ".npm" / "_cacache" / "seed").write_text("one")
        script = ROOT / "container" / "ns8-runner-prepare-build"
        env = {"PATH": os.environ["PATH"], "HOME": str(home), "TMPDIR": str(tmp)}
        cache = tmp / ("buildah-cache-%d" % os.getuid()) / "root" / ".npm"
        run = lambda: subprocess.run(["bash", str(script)], env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, timeout=30)
        proc = run()
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("Seeded", proc.stdout)
        self.assertEqual((cache / "_cacache" / "seed").read_text(), "one")
        # A populated Buildah cache is never overwritten or merged
        (cache / "_cacache" / "built").write_text("keep")
        (home / ".npm" / "_cacache" / "new").write_text("two")
        proc = run()
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("already seeded", proc.stdout)
        self.assertEqual((cache / "_cacache" / "built").read_text(), "keep")
        self.assertFalse((cache / "_cacache" / "new").exists())
        # An absent or empty cache directory is seeded again
        shutil.rmtree(cache)
        proc = run()
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertTrue((cache / "_cacache" / "seed").is_file())
        self.assertTrue((cache / "_cacache" / "new").is_file())
        self.assertFalse(list(cache.parent.glob(".npm-seed.*")))

    def test_buildah_cache_helper_without_npm_cache(self):
        tmp = Path(self.tmp.name) / "empty-tmp"
        tmp.mkdir()
        script = ROOT / "container" / "ns8-runner-prepare-build"
        proc = subprocess.run(
            ["bash", str(script)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            timeout=30, env={"PATH": os.environ["PATH"], "HOME": str(self.home), "TMPDIR": str(tmp)})
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("No npm cache", proc.stdout)
        self.assertFalse((tmp / ("buildah-cache-%d" % os.getuid())).exists())


class ImageTests(unittest.TestCase):
    def test_scripts_are_part_of_the_image(self):
        containerfile = (ROOT / "container" / "Containerfile").read_text()
        for name in ("entrypoint.sh", "caches.sh", "job-started.sh"):
            self.assertRegex(containerfile, r"COPY [^\n]*%s /usr/local/" % re.escape(name))
        self.assertIn("COPY --chmod=0755 ns8-runner-prepare-build /usr/local/bin/ns8-runner-prepare-build",
                      containerfile)

    def test_cache_mount_points_exist_owned_by_runner(self):
        # Podman would create a missing parent of a bind mount as root, and
        # the workflow could not write settings next to the cache
        containerfile = (ROOT / "container" / "Containerfile").read_text()
        module = (ROOT / "imageroot" / "pypkg" / "github_runner_conf.py").read_text()
        targets = re.findall(r'^    \("([^"]+)", "\.([^"]+)"\),$', module, re.M)
        self.assertEqual(len(targets), 12)
        for _source, target in targets:
            parent = target.rsplit("/", 1)[0] if "/" in target else target
            self.assertIn("." + target, containerfile, target)
            self.assertIn("." + parent, containerfile, parent)
        self.assertIn("chown -R runner:runner /home/runner", containerfile)


if __name__ == "__main__":
    unittest.main()
