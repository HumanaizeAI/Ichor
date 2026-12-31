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
        elif path == "/dom-table":
            body = b"""<table></table><script>
                const row = document.createElement('tr');
                const cell = document.createElement('td');
                cell.setAttribute('title', 'a"&b');
                cell.textContent = 'x<y';
                row.appendChild(cell);
                document.querySelector('table').appendChild(row);
            </script>"""
        elif path == "/calls":
            body = b"<script>fetch('/called')</script>"
        elif path == "/broken":
            body = b"<p>x</p><script>throw new Error('boom')</script><script>document.body.append(Object.assign(document.createElement('p'), {textContent: 'still here'}))</script>"
        elif path == "/late":
            delay = self.path.partition("?")[2].encode()
            body = b"<p>early</p><script>setTimeout(() => { document.body.insertAdjacentHTML('beforeend', '<p id=late>late</p>') }, " + delay + b")</script>"
        elif path == "/to":
            status = 302
            headers.append(("Location", self.path.partition("?")[2]))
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
        self.fails(execute(BINARY, "fetch", "--wait", "30", self.base + "/open"), 1, "private network blocked")
        self.fails(self.fetch("/open", "--wait", "30", "--selector", "table"), 1, "no element matches --selector")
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
        self.fails(self.stdin("--eval", "1"), 2, "--eval requires --trusted-scripts or --trusted-origin")
        for command in ("fetch", "scrape"):
            self.fails(execute(BINARY, command, "--allow-private-network", "--eval", "1", url), 2, "--eval requires")
        self.assertEqual(self.server.paths, [])
        self.assertEqual(self.ok(self.fetch("/script", "--dump", "text")), "before\n")

    def live(self, command, *args, origin=None):
        return execute(BINARY, command, "--allow-private-network", "-q", "--trusted-origin", origin or self.base, *args)

    def has_sessions(self):
        """The default build must refuse a trusted origin before it requests anything."""
        probe = self.live("fetch", self.base + "/open")
        if NO_ENGINE not in probe.stderr.decode():
            return True
        for args in (["fetch", self.base], ["scrape", self.base], ["mcp"], ["webdriver"], ["worker"], ["serve"]):
            with self.subTest(args=args):
                got = execute(BINARY, args[0], "--allow-private-network", "--trusted-origin", self.base, *args[1:])
                self.fails(got, 2, NO_ENGINE)
        self.assertEqual(self.server.paths, [])
        return False

    def test_trusted_origin_runs_scripts(self):
        if not self.has_sessions():
            return
        text = lambda path, *args: self.ok(self.live("fetch", "--dump", "text", *args, self.base + path))
        self.assertEqual(text("/script"), "after\n")
        self.assertEqual(text("/broken"), "x\n\nstill here\n", "a script that throws must not stop the next one")
        self.assertEqual(self.ok(self.live("fetch", "--dump", "original", self.base + "/script")), PAGE.decode())
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "page.png")
            self.assertEqual(self.ok(self.live("fetch", "-s", str(path), self.base + "/script")), "")
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        got = self.live("scrape", "--dump", "text", self.base + "/script")
        self.assertEqual(json.loads(self.ok(got)), {"index": 0, "output": "after"})

    def test_dump_preserves_script_created_table(self):
        if not self.has_sessions():
            return
        # Re-parsing serialized markup inserts a tbody that never existed in this DOM.
        result = self.ok(self.live("fetch", "--dump", "html", self.base + "/dom-table"))
        self.assertIn('<table><tr><td title="a&quot;&amp;b">x&lt;y</td></tr></table>', result)
        self.assertEqual(result.count("<!DOCTYPE html>"), 1)

    def test_only_the_final_origin_is_trusted(self):
        if not self.has_sessions():
            return
        other = cli.Server(("127.0.0.1", 0), Handler)
        other.paths, other.agents = [], []
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        elsewhere = f"http://127.0.0.1:{other.server_port}"
        away = f"{self.base}/to?{elsewhere}/script"
        for url, origin in ((elsewhere + "/script", self.base), (away, self.base),
                            (f"http://localhost:{self.server.server_port}/script", self.base)):
            with self.subTest(url=url):
                got = self.live("fetch", "--dump", "text", url, origin=origin)
                self.assertEqual(self.ok(got), "before\n", "a page elsewhere stays static")
                self.fails(self.live("fetch", "--eval", "1", url, origin=origin), 1, "--eval runs only in HTML pages from")
                report = json.loads(self.ok(self.live("scrape", "--eval", "1", url, origin=origin)))
                self.assertIn("--eval runs only in HTML pages from", report["results"][0]["error"])
        # A redirect onto the trusted origin ends there, so its scripts run.
        back = f"{elsewhere}/to?{self.base}/script"
        self.assertEqual(self.ok(self.live("fetch", "--dump", "text", back)), "after\n")
        # A click may not carry the page to another origin.
        before = len(other.paths)
        leave = f"var a = document.createElement('a'); a.href = '{elsewhere}/open'; document.body.append(a); a.click()"
        self.fails(self.live("fetch", "--eval", leave, self.base + "/open"), 1, "another origin")
        self.assertEqual(len(other.paths), before)

    def test_trusted_waits(self):
        if not self.has_sessions():
            return
        def run(path, *args):
            start = time.monotonic()
            got = self.live("fetch", "--dump", "text", *args, self.base + path)
            self.assertEqual(got.returncode, 0, got.stderr)
            return got.stdout.decode(), got.stderr.decode(), time.monotonic() - start

        early, late = "early\n", "early\n\nlate\n"
        self.assertEqual(run("/late?300", "--wait", "0")[:2], (early, ""))
        text, warned, took = run("/late?300", "--wait", "1")
        self.assertEqual((text, warned), (late, ""))
        self.assertGreaterEqual(took, 1)
        self.assertEqual(run("/late?300")[:2], (late, ""), "timers that are due soon run without --wait")
        self.assertEqual(run("/late?3000")[:2], (early, ""))
        text, warned, took = run("/late?1500", "--selector", "#late")
        self.assertEqual((text, warned), (late, ""))
        self.assertLess(took, 4, "a selector must end the wait when it matches")
        text, warned, _ = run("/late?300", "--wait", "0", "--selector", "#late")
        self.assertEqual(text, early)
        self.assertIn("no element matched --selector within 0 seconds", warned)
        self.assertEqual(run("/late?300", "--wait-until", "domcontentloaded")[:2], (late, ""))
        self.fails(self.live("fetch", "--selector", "p[", self.base + "/open"), 1, "ichor: ")

    def test_trusted_eval(self):
        if not self.has_sessions():
            return
        run = lambda source, *args: self.live("fetch", *args, "--eval", source, self.base + "/script")
        for source, want in (("document.title", "t"), ("1+1", "2.0"), ("1.5", "1.5"), ("({a:1,b:[1,2.5]})", '{"a":1,"b":[1,2.5]}'),
                             ("undefined", "null"), ("null", "null"), ("'a\"b'", 'a"b'), ("1e21", "1e+21"),
                             ("document.getElementById('a').textContent", "after"),
                             ("new Promise(done => setTimeout(() => done(5), 50))", "5.0")):
            with self.subTest(source=source):
                self.assertEqual(self.ok(run(source)), want + "\n")
        self.fails(run("throw new Error('boom')"), 1, "boom")
        self.fails(run("new Promise(() => {})"), 1, "cannot settle")
        start = time.monotonic()
        self.fails(self.live("fetch", "--timeout", "1", "--wait", "0", "--eval", "for (;;);", self.base + "/script"), 1, "ichor: page scripts")
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(self.ok(self.live("fetch", "--selector", "#late", "--eval", "document.querySelectorAll('p').length", self.base + "/late?300")), "2.0\n")

    def test_trusted_scrape(self):
        if not self.has_sessions():
            return
        self.assertGreaterEqual(self.server.request_queue_size, 8)
        urls = [f"{self.base}/{path}" for path in ("script", "missing", "late?300")] * 25
        report = json.loads(self.ok(self.live("scrape", "--eval", "({n: document.querySelectorAll('p').length})", "--concurrency", "8", *urls)))
        self.assertEqual([page["error"] for page in report["results"] if "error" in page], [])
        self.assertEqual([(page["url"], page["eval"], page["title"]) for page in report["results"]],
                         [(url, {"n": 1 if "missing" not in url else 0}, "t" if "script" in url else "") for url in urls])
        got = self.live("scrape", "--format", "text", "--eval", "document.title", self.base + "/script")
        self.assertRegex(self.ok(got), rf'^\d+ms\t{self.base}/script\t"t"\n$')
        got = self.live("scrape", "--timeout", "1", "--eval", "for (;;);", self.base + "/script", self.base + "/open")
        self.assertEqual([page["error"] for page in json.loads(self.ok(got))["results"]], ["timeout"] * 2)

    def test_file_batch(self):
        listed = f"# pages\n\n{self.base}/open\n  {self.base}/missing?token={SECRET}\r\n{self.base}/script\n"
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "urls")
            path.write_text(listed)
            args = ["fetch", "--allow-private-network", "-q", "--concurrency", "2", "--file"]
            from_file = execute(BINARY, *args, str(path))
            from_stdin = execute(BINARY, *args, "-", stdin=listed.encode())
            self.fails(execute(BINARY, *args, str(path) + ".none"), 1, "could not read --file")
            saved = pathlib.Path(folder, "lines")
            self.assertEqual(self.ok(execute(BINARY, *args, "-", "-o", str(saved), stdin=listed.encode())), "")
            saved = saved.read_text()
        self.fails(execute(BINARY, *args, "-", stdin=b"# none\n"), 1, "--file lists no URLs")
        kind = "text/html; charset=utf-8"
        for got in (self.ok(from_file), self.ok(from_stdin), saved):
            lines = [json.loads(line) for line in got.splitlines()]
            for line in lines:
                self.assertIsInstance(line.pop("elapsed_ms"), int)
            self.assertEqual(lines, [
                {"url": self.base + "/open", "ok": True, "status": 200, "content_type": kind, "bytes": 11},
                {"url": f"{self.base}/missing?token={SECRET}", "ok": False, "status": 404, "content_type": kind, "bytes": len(SECRET)},
                {"url": self.base + "/script", "ok": True, "status": 200, "content_type": kind, "bytes": len(PAGE)},
            ])

    def test_trusted_file_batch_runs_no_scripts(self):
        if not self.has_sessions():
            return
        self.ok(self.live("fetch", self.base + "/calls"))
        self.assertEqual(self.server.paths[-2:], ["/calls", "/called"], "the page must call when its scripts run")
        self.server.paths.clear()
        listed = f"# note\n{self.base}/calls\n\n{self.base}/missing\n".encode()
        got = execute(BINARY, "fetch", "--allow-private-network", "-q", "--trusted-origin", self.base,
                      "--concurrency", "2", "--file", "-", stdin=listed)
        lines = [json.loads(line) for line in self.ok(got).splitlines()]
        self.assertEqual([(line["url"], line["status"]) for line in lines], [(self.base + "/calls", 200), (self.base + "/missing", 404)])
        self.assertEqual(sorted(self.server.paths), ["/calls", "/missing"])

    def test_file_batch_keeps_the_private_network_block(self):
        got = execute(BINARY, "fetch", "-q", "--file", "-", stdin=f"{self.base}/open\n".encode())
        line = json.loads(self.ok(got))
        self.assertFalse(line["ok"])
        self.assertIn("private network blocked", line["error"])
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
            ["fetch", "--trusted-origin", self.base, self.base],
            ["mcp", "--trusted-origin", self.base],
            ["worker", "--trusted-origin", self.base],
            ["worker", "--allow-private-network", "--trusted-origin", self.base + "/"],
            ["worker", "--allow-private-network", "--trusted-origin", "http://localhost:80"],
            ["identity", "--allow-private-network", "--trusted-origin", self.base, "list"],
            ["fetch", "--allow-private-network", "--trusted-origin", self.base, "-"],
            ["fetch", "--allow-private-network", "--trusted-origin", self.base, "--file", "-", "--eval", "1"],
            ["fetch", "--allow-private-network", "--trusted-origin", self.base + "/", self.base],
            ["scrape", "--allow-private-network", "--trusted-origin", "http://localhost:80", self.base],
            ["scrape", "--allow-private-network", "--trusted-origin", self.base, "--wait", "1", self.base],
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
