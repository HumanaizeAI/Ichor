#!/usr/bin/env python3
"""End-to-end tests of the options beyond static fetch, on loopback only. Set CLI_BIN to test another build.

A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import json
import os
import pathlib
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import cli
from cli import BINARY, SECRET, execute

NO_ENGINE = "opt-in V8 build"
PAGE = b"<title>t</title><p id=a class=x>before</p><script>document.getElementById('a').textContent = 'after'</script>"


class Handler(cli.Handler):
    def do_GET(self):
        path = self.path.partition("?")[0]
        status, body = 200, b"<p>open</p>"
        headers = [("Content-Type", "text/html; charset=utf-8")]
        if path == "/robots.txt":
            body, headers = b"User-agent: *\nDisallow: /private\n", [("Content-Type", "text/plain")]
        elif path == "/cookies":
            headers += [("Set-Cookie", "theme=dark; Path=/"), ("Set-Cookie", "sid=abc; Path=/; HttpOnly")]
        elif path == "/script":
            body = PAGE
        elif path == "/missing":
            status, body = 404, SECRET.encode()
        self.server.paths.append(path)
        self.server.agents.append(self.headers["User-Agent"])
        self.send_response(status)
        for item in headers:
            self.send_header(*item)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FeatureTests(cli.Case):
    @classmethod
    def setUpClass(cls):
        cls.server = cli.Server(("127.0.0.1", 0), Handler)
        cls.server.paths, cls.server.agents = [], []
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    def setUp(self):
        self.server.paths.clear()
        self.server.agents.clear()

    def stdin(self, *args, page=PAGE):
        return execute(BINARY, "fetch", *args, "-", stdin=page)

    def test_cookies(self):
        jar = json.loads(self.ok(self.fetch("/cookies", "--dump", "cookies")))
        self.assertEqual({c["name"]: c["value"] for c in jar}, {"theme": "dark", "sid": "abc"})
        self.assertEqual(json.loads(self.ok(self.fetch("/open", "--dump", "cookies"))), [])

    def test_robots(self):
        self.fails(self.fetch(f"/private?token={SECRET}", "--obey-robots"), 1, "robots")
        self.assertEqual(self.server.paths, ["/robots.txt"], "a disallowed page must not be requested")
        self.assertEqual(self.ok(self.fetch("/open", "--obey-robots", "--dump", "text")), "open\n")
        self.server.paths.clear()
        self.ok(self.fetch("/private"))
        self.assertEqual(self.server.paths, ["/private"], "robots.txt is read only on request")

    def test_identity_sets_the_user_agent(self):
        with tempfile.TemporaryDirectory() as home:
            def run(*args):
                return subprocess.run([str(BINARY), *args], stdin=subprocess.DEVNULL, capture_output=True, cwd=home,
                                      env={"HOME": home, "PATH": "/usr/bin:/bin", "TMPDIR": home}, timeout=60)

            def fetch(*args):
                return run("fetch", "--allow-private-network", "-q", *args, self.base + "/open")

            self.ok(run("identity", "add", "work", "--user-agent", "Agent/1"))
            self.assertIn("work", self.ok(run("identity", "list")))
            self.assertIn("Agent/1", self.ok(run("identity", "show", "work")))
            self.ok(fetch("--identity", "work"))
            self.ok(run("scrape", "--allow-private-network", "-q", "--identity", "work", self.base + "/open"))
            self.ok(fetch("--identity", "work", "--user-agent", "Explicit/2"))
            self.ok(fetch())
            self.assertEqual(self.server.agents, ["Agent/1", "Agent/1", "Explicit/2", "ichor/0.1.0"])
            self.ok(run("identity", "remove", "work"))
            self.fails(fetch("--identity", "work"), 1, "ichor: ")
            self.assertEqual(len(self.server.agents), 4, "an unknown identity must stop the request")

    def test_selector(self):
        self.assertEqual(self.ok(self.stdin("--dump", "text", "--selector", "p#a.x")), "before\n")
        self.fails(self.stdin("--selector", "p.missing"), 1, "no element matches --selector")
        self.fails(self.stdin("--selector", "p["), 1, "ichor: ")
        self.ok(self.fetch("/open", "--selector", "p"))
        # The README example, then a page with a title and text but no heading, as example.com is now.
        heading = ("--selector", "h1", "--dump", "text")
        self.assertEqual(self.ok(self.stdin(*heading, page=b"<h1>Hello</h1>")), "Hello\n")
        plain = (b"<!doctype html><html><head><title>Example Domain</title></head>"
                 b"<body><div><p>This domain is for use in examples.</p></div></body></html>")
        self.fails(self.stdin(*heading, page=plain), 1, "no element matches --selector")
        self.assertEqual(self.ok(self.stdin("--dump", "text", page=plain)), "This domain is for use in examples.\n")

    def test_screenshot(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "page.png")
            got = self.stdin("--dump", "text", "--screenshot", str(path), "--width", "320", "--height", "200")
            self.assertEqual(self.ok(got), "before\n")
            png = path.read_bytes()
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", png[16:24]), (320, 200))
            self.fails(self.stdin("--screenshot", str(path / "child")), 1, "output failed")
            path.unlink()
            self.fails(self.stdin("--selector", "table", "--screenshot", str(path)), 1, "no element matches")
            self.assertFalse(path.exists())

    def test_screenshot_prints_the_page_only_when_asked(self):
        with tempfile.TemporaryDirectory() as folder:
            png, page = pathlib.Path(folder, "page.png"), pathlib.Path(folder, "page.html")
            for args, printed in (([], ""), (["--dump", "text"], "open\n"),
                                  (["--dump", "html"], self.ok(self.fetch("/open")))):
                with self.subTest(args=args):
                    self.assertEqual(self.ok(self.fetch("/open", "--screenshot", str(png), *args)), printed)
                    self.assertEqual(png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
                    png.unlink()
            self.assertEqual(self.ok(self.fetch("/open", "-s", str(png), "-o", str(page))), "")
            self.assertTrue(png.exists())
            self.assertIn("<p>open</p>", page.read_text(), "--output asks for the page")

    def test_wait_until_accepts_static_milestones(self):
        for milestone in ("load", "domcontentloaded", "networkidle"):
            with self.subTest(milestone=milestone):
                self.server.paths.clear()
                self.assertEqual(self.ok(self.fetch("/open", "--dump", "text", "--wait-until", milestone)), "open\n")
                self.assertEqual(self.server.paths, ["/open"])
        self.server.paths.clear()
        for milestone in ("", "LOAD", "commit", "bogus"):
            with self.subTest(milestone=milestone):
                self.fails(self.fetch("/open", "--wait-until", milestone), 2, "--wait-until must be")
        self.assertEqual(self.server.paths, [])

    def test_wait_is_a_fixed_delay(self):
        def timed(*args):
            start = time.monotonic()
            self.assertEqual(self.ok(self.fetch("/open", "--dump", "text", *args)), "open\n")
            return time.monotonic() - start

        self.assertGreaterEqual(timed("--wait", "1"), 1)
        self.assertLess(timed("--wait", "0"), 1)
        start = time.monotonic()
        self.fails(self.fetch("/missing", "--wait", "30"), 1, "HTTP status 404")
        self.assertLess(time.monotonic() - start, 10, "a failed fetch must not wait")

    def has_engine(self):
        """The default build must refuse scripts. The build from make live must run them."""
        probe = self.stdin("--trusted-scripts", "--eval", "1")
        if NO_ENGINE not in probe.stderr.decode():
            return True
        self.fails(probe, 1, NO_ENGINE)
        self.fails(self.stdin("--trusted-scripts"), 1, NO_ENGINE)
        return False

    def test_trusted_scripts_change_the_page(self):
        self.assertEqual(self.ok(self.stdin("--dump", "text")), "before\n")
        if not self.has_engine():
            return
        self.assertEqual(self.ok(self.stdin("--dump", "text", "--trusted-scripts")), "after\n")
        script = b"<div></div><script>document.querySelector('div').innerHTML = '<i>made</i>'</script>"
        self.ok(self.stdin("--trusted-scripts", "--selector", "div i", page=script))
        self.fails(self.stdin("--selector", "div i", page=script), 1, "no element matches")

    def test_eval(self):
        if not self.has_engine():
            return
        got = self.stdin("--trusted-scripts", "--eval", "document.getElementById('a').textContent + (6 * 7)")
        self.assertEqual(self.ok(got), "after42\n")
        self.fails(self.stdin("--trusted-scripts", "--eval", "throw new Error('boom')"), 1, "ichor: ")
        self.fails(self.stdin("--trusted-scripts", "--timeout", "1", "--eval", "while (true) {}"), 1, "ichor: ")

    def test_network_pages_never_run_scripts(self):
        url = self.base + "/script"
        for args in (["fetch", url], ["fetch", "--eval", "1", url], ["scrape", url]):
            with self.subTest(args=args):
                got = execute(BINARY, args[0], "--allow-private-network", "--trusted-scripts", *args[1:])
                self.fails(got, 2, "--trusted-scripts requires fetch from stdin")
        self.fails(self.stdin("--eval", "1"), 2, "--eval requires --trusted-scripts")
        self.assertEqual(self.server.paths, [])
        self.assertEqual(self.ok(self.fetch("/script", "--dump", "text")), "before\n")

    def test_file_batch(self):
        listed = f"# pages\n\n{self.base}/open\n  {self.base}/missing?token={SECRET}\r\n{self.base}/script\n"
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "urls")
            path.write_text(listed)
            args = ["fetch", "--allow-private-network", "-q", "--concurrency", "2", "--file"]
            from_file = execute(BINARY, *args, str(path))
            from_stdin = execute(BINARY, *args, "-", stdin=listed.encode())
            self.fails(execute(BINARY, *args, str(path) + ".none"), 1, "could not read --file")
        self.fails(execute(BINARY, *args, "-", stdin=b"# none\n"), 1, "--file lists no URLs")
        self.assertEqual((from_file.returncode, from_file.stderr), (1, b""))
        self.assertEqual(from_file.stdout, from_stdin.stdout)
        kind = "text/html; charset=utf-8"
        self.assertEqual([json.loads(line) for line in from_file.stdout.splitlines()], [
            {"index": 0, "ok": True, "content_type": kind, "bytes": 11},
            {"index": 1, "ok": False, "error": "HTTP status 404"},
            {"index": 2, "ok": True, "content_type": kind, "bytes": len(PAGE)},
        ])

    def test_file_batch_keeps_the_private_network_block(self):
        got = execute(BINARY, "fetch", "-q", "--file", "-", stdin=f"{self.base}/open\n".encode())
        self.assertEqual(got.returncode, 1)
        self.assertIn("private network blocked", json.loads(got.stdout)["error"])
        self.assertEqual(self.server.paths, [])

    def test_invalid_combinations_exit_2(self):
        for args in (
            ["mcp", "x"], ["mcp", "--port", "1"], ["serve", "--port", "65536"], ["serve", "--obey-robots"],
            ["webdriver", "x"], ["worker", "x"], ["identity"], ["mcp", "--identity", "x"],
            ["fetch", "--port", "1", "-"], ["scrape", "--file", "x"],
            ["fetch", "--file", "x", "-"], ["fetch", "--file", "x", "--dump", "text"],
            ["fetch", "--dump", "cookies", "-"], ["fetch", "--dump", "original", "--selector", "p", "-"],
            ["fetch", "--width", "0", "-"], ["fetch", "--height", "4097", "-"],
            ["scrape", "--screenshot", "x", self.base], ["fetch", "--trusted-scripts", "--eval", "", "-"],
            ["fetch", "--wait", "301", "-"], ["fetch", "--wait=-1", "-"], ["fetch", "--wait", "x", "-"],
            ["fetch", "--dump", "original", "--wait", "1", "-"], ["scrape", "--wait", "1", self.base],
            ["fetch", "--file", "x", "--wait-until", "load"], ["serve", "--wait", "1"],
            ["fetch", "--trusted-scripts", "--wait", "1", "-"],
            ["fetch", "--trusted-scripts", "--wait-until", "load", "-"],
        ):
            with self.subTest(args=args):
                result = execute(BINARY, *args)
                self.fails(result, 2, "")
                self.assertTrue(result.stderr)
        self.assertEqual(self.server.paths, [])


def main():
    if not os.access(BINARY, os.X_OK):
        sys.exit(f"not an executable: {BINARY}")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(FeatureTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    failed = set()
    for test, _ in result.failures + result.errors:
        test = getattr(test, "test_case", test)  # A subTest failure belongs to its method.
        if isinstance(test, unittest.TestCase):
            failed.add(f"{type(test).__name__}.{test._testMethodName}")
    if message := cli.gate.remember(cli.gate.REGRESSIONS, failed):
        print(message, file=sys.stderr)
    return not result.wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
