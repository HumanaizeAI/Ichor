#!/usr/bin/env python3
"""Build Ichor's live engine behind the process isolation in this folder and attack it with local pages.

Everything is built in a temporary folder. No page here comes from a network."""

import ctypes
import importlib.machinery
import importlib.util
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
FLAGS = ["-std=c++20", "-Wall", "-Wextra", "-Werror"]
sys.dont_write_bytecode = True


def build(folder):
    loader = importlib.machinery.SourceFileLoader("build_live", str(ROOT / "scripts/build-live"))
    sys.path.insert(0, str(ROOT / "scripts"))
    live = importlib.util.module_from_spec(importlib.util.spec_from_loader("build_live", loader))
    loader.exec_module(live)
    package = folder / "package"
    package.mkdir()
    live.assemble(package, None)
    # A page process needs the engine, not the commands, servers, sessions and network code around it.
    for front in ("batch", "cdp*", "cli", "driver", "identity", "main", "mcp*", "net_*", "transport", "worker", "live/resource", "live/session"):
        for file in package.glob(f"{front}.blood"):
            file.unlink()
    glue = package / "live/v8.cc"
    glue.write_text(live.replace_once(glue.read_text(encoding="utf-8"), '#include "session.inc"\n', "", "live/v8.cc"), encoding="utf-8")
    for name, target in (("confine.cc", "live/confine.cc"), ("isolated.blood", "isolated.blood"), ("main.blood", "isolated_main.blood")):
        (package / target).write_text((HERE / name).read_text(encoding="utf-8"), encoding="utf-8")
    manifest = package / "package.blood"
    text = manifest.read_text(encoding="utf-8")
    for old, new in (('entry: "ichor.main"', 'entry: "ichor.isolated.main"'),
                     ('"live/v8.cc"', '"live/v8.cc", "live/confine.cc"'),
                     ('"ichor_live_*"', '"ichor_live_*", "isolation_confine"')):
        text = live.replace_once(text, old, new, "package.blood")
    manifest.write_text(text, encoding="utf-8")
    subprocess.run([live.BLOOD, "--frozen", "test", "--offline", "isolated.blood"], cwd=package, check=True)
    subprocess.run([live.BLOOD, "--frozen", "build", "--offline", "-o", "isolated"], cwd=package, check=True)
    subprocess.run(["c++", *FLAGS, HERE / "confine.cc", HERE / "probe.cc", "-o", folder / "probe"], check=True)
    return package / "isolated", folder / "probe"


class Isolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="ichor-isolation-")
        cls.addClassCleanup(folder.cleanup)
        cls.folder = pathlib.Path(folder.name).resolve()
        cls.program, cls.probe = build(cls.folder)

    def tearDown(self):
        left = subprocess.run(["pgrep", "-f", str(self.program)], capture_output=True, text=True).stdout.split()
        self.assertEqual(left, [], "a page process outlived its parent")

    def page(self, html, expression=None, ms=3000, prefix=()):
        command = [*prefix, self.program, str(ms), *([expression] if expression is not None else [])]
        return subprocess.run(command, input=html.encode(), capture_output=True, timeout=30)

    def value(self, html, expression, **options):
        run = self.page(html, expression, **options)
        self.assertEqual((run.returncode, run.stderr), (0, b""))
        return run.stdout.decode()

    def refused(self, reason, html, expression=None, **options):
        run = self.page(html, expression, **options)
        self.assertEqual((run.returncode, run.stdout, run.stderr.decode()), (1, b"", f"isolated: {reason}\n"))

    def attempts(self, mode):
        """What native code managed to do, with a real listener, file and open descriptor to aim at."""
        secret, fresh = self.folder / "secret", self.folder / "fresh"
        secret.write_text("secret")
        with socket.create_server(("127.0.0.1", 0)) as server, open(secret, "rb") as inherited:
            run = subprocess.run([self.probe, mode, secret, fresh, str(server.getsockname()[1]), str(inherited.fileno())],
                                 capture_output=True, text=True, timeout=30, pass_fds=[inherited.fileno()])
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertFalse(fresh.exists())
        return dict(line.split() for line in run.stdout.splitlines())

    def test_native_code_cannot_leave(self):
        free, confined = self.attempts("open"), self.attempts("confine")
        self.assertEqual({name for name, result in free.items() if result != "worked"}, set())
        self.assertEqual({name for name, result in confined.items() if result != "failed"}, set())
        self.assertEqual(set(confined), {*free, "exec"})
        self.assertGreater(len(free), 10)

    def test_kernel_caps_memory_and_processor_time(self):
        run = subprocess.run([self.probe, "memory"], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0)
        self.assertTrue(128 <= int(run.stdout) <= 256, run.stdout)
        self.assertEqual(subprocess.run([self.probe, "cpu"], timeout=30).returncode, -signal.SIGXCPU)

    def test_page_runs_the_real_engine(self):
        html = "<title>a</title><p id=p>caf\u00e9</p><script>document.querySelector('p').append(' \u2615'); setTimeout(() => document.title = 'later', 5)</script>"
        self.assertIn("<p id=\"p\">caf\u00e9 \u2615</p>", self.page(html).stdout.decode())
        self.assertEqual(self.value(html, "document.querySelector('#p').textContent + document.title"), "caf\u00e9 \u2615later")
        self.assertEqual(self.value("", "let s = 0; for (let i = 0; i < 3e6; i++) s = (s + i) % 1000003; s"), str(sum(range(3_000_000)) % 1000003))
        self.assertEqual(self.value("", "typeof process + typeof require"), "undefinedundefined")

    def test_page_errors_are_reported(self):
        self.refused("page script failed: Error: boom", "", "throw new Error('boom')")

    def test_endless_pages_end(self):
        for script in ("for (;;) {}", "const f = () => Promise.resolve().then(f); f()", "for (;;) try { for (;;) {} } catch {}"):
            start = time.monotonic()
            self.refused("page scripts exceeded the 300 ms limit", f"<script>{script}</script>", ms=300)
            self.assertLess(time.monotonic() - start, 5)

    def test_memory_exhaustion_ends_only_the_page(self):
        for script in ("const a = []; for (;;) a.push(new Array(1e5).fill({}))",
                       "const a = []; for (;;) a.push(new Uint8Array(1 << 26).fill(1))"):
            self.refused("page scripts ran out of memory", f"<script>{script}</script>", ms=10000)
        self.assertEqual(self.value("", "1 + 1"), "2")

    def test_result_size_is_capped(self):
        self.refused("the page's result is too large", "", "'x'.repeat(40 * 1024 * 1024)", ms=10000)

    def signalled(self, number):
        """What the parent says when its page process gets a signal, after a look at that process from outside."""
        with subprocess.Popen([self.program, "2000", "for (;;) {}"], env={"SECRET": "leaked"}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as parent:
            sandboxed = ctypes.CDLL(None).sandbox_check
            child, until = 0, time.monotonic() + 1.5
            while not (child and sandboxed(child, None, 0) == 1) and time.monotonic() < until:
                child = int(subprocess.run(["pgrep", "-P", str(parent.pid)], capture_output=True, text=True).stdout or 0)
            self.assertEqual(sandboxed(child, None, 0), 1)
            files = subprocess.run(["lsof", "-a", "-p", str(child), "-d", "0-9999", "-F", "f"], capture_output=True, text=True).stdout
            self.assertEqual([line for line in files.split() if line[0] == "f"], ["f0", "f1", "f2"])
            shown = subprocess.run(["ps", "-Eww", "-o", "command=", "-p", str(child)], capture_output=True, text=True).stdout
            self.assertIn("isolated-page", shown)
            self.assertNotIn("leaked", shown)
            os.kill(child, number)
            _, error = parent.communicate(timeout=10)
            self.assertEqual(parent.returncode, 1)
            return error

    def test_parent_survives_a_page_process_that_stops_or_dies(self):
        self.assertEqual(self.signalled(signal.SIGSTOP), "isolated: page scripts exceeded the 2000 ms limit\n")
        self.assertEqual(self.signalled(signal.SIGKILL), "isolated: the page process crashed or ran out of memory\n")

    def test_no_page_runs_where_isolation_fails(self):
        # A process already in a sandbox cannot enter another, which stands in for any host that refuses.
        self.refused("this system cannot isolate pages", "", "1 + 1", prefix=("/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)"))
        # What other systems build.
        other = self.folder / "other"
        subprocess.run(["c++", *FLAGS, "-DISOLATION_OTHER_SYSTEM", "-c", HERE / "confine.cc", "-o", f"{other}.o"], check=True)
        (self.folder / "other.cc").write_text('#include <cstdint>\nextern "C" int32_t isolation_confine(uint64_t, uint64_t);\nint main() { return isolation_confine(1, 1); }\n')
        subprocess.run(["c++", *FLAGS, f"{other}.cc", f"{other}.o", "-o", other], check=True)
        self.assertEqual(subprocess.run([other]).returncode, 100)


if __name__ == "__main__":
    unittest.main()
