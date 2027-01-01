#!/usr/bin/env python3
"""CLI integration tests against loopback fixtures. Set CLI_BIN to test another build.

--compare PATH also requires byte-identical fetch output from Obscura at PATH.
A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import argparse
import gzip
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import gate
NAME = re.search(r'^\s*name:\s*"([^"]+)"', (ROOT / "package.blood").read_text(), re.M).group(1)
BINARY = pathlib.Path(os.environ.get("CLI_BIN") or ROOT / NAME).resolve()
OBSCURA = None
SECRET = "hunter2-secret"
MODES = ("html", "original", "text", "markdown", "links", "assets")

# Already in the parser's canonical form, so --dump html must reproduce it exactly.
ARTICLE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Café &amp; tea</title>
<link rel="stylesheet" href="/site.css"><link rel="shortcut icon" href="icon.png"></head>\
<body><header>Site header</header><nav><a href="/">Home</a></nav>
<main><h1>Café &amp; tea</h1>
<p>A <strong>bold</strong> and <em>soft</em> <a href="../next?a=1&amp;b=2">link</a>.</p>
<ul><li>One</li><li>Two</li></ul><ol><li>First</li></ol><blockquote><p>Quoted</p></blockquote>
<table><tbody><tr><th>Key</th><th>Value</th></tr></tbody></table>
<img src="photo.png" alt="A photo"><a href="https://example.org/">Example</a></main></body></html>"""
FRAGMENT = "<title>Loose</title><p>One &lt; two<p>Three<br>four <code>x &amp; y</code><hr><h2>Next</h2><input disabled>"
PAGES = {
    "/docs/article": ARTICLE,
    "/docs/fragment": FRAGMENT,
    "/docs/empty": "<p></p>",
    "/docs/table": "<table><tr><td>a</td></tr></table>",
    "/docs/whitespace": "<html><head></head>\n<body><p>a</p></body>\n</html>\n",
}

# Written by hand, so the offline run does not depend on the oracle.
EXPECTED = {
    "html": ARTICLE + "\n",
    "original": ARTICLE,
    "text": "Café & tea\n\nA bold and soft link.\n\n\nOne\n\nTwo\n\n\n\nFirst\n\n\n\nQuoted\n\n\n\n\nKeyValue\n\n\nExample\n",
    "markdown": """Site header
[Home](/)

# Café & tea

A **bold** and *soft* [link](../next?a=1&b=2).

- One
- Two

1. First

> Quoted

| Key | Value |

![A photo](photo.png)[Example](https://example.org/)
""",
    "links": "{base}/\tHome\n{base}/next?a=1&b=2\tlink\nhttps://example.org/\tExample\n",
    "assets": '{"url":"{base}/site.css","type":"stylesheet"}\n'
              '{"url":"{base}/docs/icon.png","type":"icon"}\n'
              '{"url":"{base}/docs/photo.png","type":"image"}\n',
}


class Server(ThreadingHTTPServer):
    # Older Python versions queue only five sockets, fewer than a single scrape burst.
    request_queue_size = 128
    daemon_threads = True
    connections = 0

    def get_request(self):
        self.connections += 1
        return super().get_request()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.partition("?")[0]
        status, headers = 200, {"Content-Type": "text/html; charset=utf-8"}
        body = PAGES.get(path, "<p>missing " + SECRET + "</p>").encode()
        if path == "/gzip":
            body = gzip.compress(ARTICLE.encode())
            headers["Content-Encoding"] = "gzip"
        elif path == "/bad-gzip":
            body = b"not gzip " + SECRET.encode()
            headers["Content-Encoding"] = "gzip"
        elif path == "/gzip-bomb":
            body = gzip.compress(bytes(8 * 1024 * 1024 + 1))
            headers["Content-Encoding"] = "gzip"
        elif path == "/bad-utf8":
            body = b"\xff" + SECRET.encode()
        elif path == "/shift-jis":
            headers["Content-Type"] = "text/html"
            body = SHIFT_JIS_PAGE
        elif path == "/redirect":
            status, headers["Location"] = 302, "/docs/article"
        elif path not in PAGES:
            status = 404
        self.send_response(status)
        for item in headers.items():
            self.send_header(*item)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def execute(binary, *args, stdin=b""):
    # An empty home and environment keep profiles, cookies, proxies and credentials out.
    with tempfile.TemporaryDirectory() as home:
        env = {"HOME": home, "PATH": "/usr/bin:/bin", "TMPDIR": home}
        return subprocess.run([str(binary), *args], input=stdin, capture_output=True,
                              cwd=home, env=env, timeout=60)


class Case(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def fetch(self, path, *args):
        return execute(BINARY, "fetch", "--allow-private-network", "-q", *args, self.base + path)

    def ok(self, result):
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        return result.stdout.decode()

    def fails(self, result, code, reason):
        self.assertEqual((result.returncode, result.stdout), (code, b""))
        self.assertIn(reason, result.stderr.decode())
        self.assertNotIn(SECRET, result.stderr.decode())


SHIFT_JIS_TEXT = "東京・大阪 ｶﾀｶﾅ ①髙" * 2048
SHIFT_JIS_PAGE = ('<meta name="description" content="test"><META charset="Shift_JIS"><p>'
                  + SHIFT_JIS_TEXT + '</p>').encode("cp932")


class Cli(Case):
    def test_shift_jis_meta(self):
        original = self.fetch("/shift-jis", "--dump", "original")
        self.assertEqual((original.returncode, original.stderr), (0, b""))
        self.assertTrue(original.stdout == SHIFT_JIS_PAGE)
        self.assertTrue(self.ok(self.fetch("/shift-jis", "--dump", "text")) == SHIFT_JIS_TEXT + "\n")

    def test_dump_modes(self):
        for mode, want in EXPECTED.items():
            with self.subTest(mode=mode):
                got = self.ok(self.fetch("/docs/article", "--dump", mode))
                self.assertEqual(got, want.replace("{base}", self.base))

    def test_default_dump_is_html(self):
        self.assertEqual(self.ok(self.fetch("/docs/article")), EXPECTED["html"])

    def test_implied_structure(self):
        for path, body in (("table", "<table><tbody><tr><td>a</td></tr></tbody></table>"), ("whitespace", "<p>a</p>\n\n")):
            with self.subTest(path=path):
                self.assertIn(f"<body>{body}</body></html>\n", self.ok(self.fetch("/docs/" + path)))

    def test_redirect_resolves_links_against_the_final_url(self):
        got = self.ok(self.fetch("/redirect", "--dump", "assets"))
        self.assertEqual(got, EXPECTED["assets"].replace("{base}", self.base))

    def test_invalid_utf8_original_is_byte_exact(self):
        result = self.fetch("/bad-utf8", "--dump", "original")
        self.assertEqual((result.returncode, result.stdout), (0, b"\xff" + SECRET.encode()))

    def test_gzip(self):
        self.assertEqual(self.ok(self.fetch("/gzip", "--dump", "original")), ARTICLE)
        self.fails(self.fetch("/bad-gzip"), 1, "invalid response encoding")
        self.fails(self.fetch("/gzip-bomb"), 1, "response exceeds 8 MiB")

    def test_private_network_denied_before_connecting(self):
        before = self.server.connections
        for host in ("127.0.0.1", "localhost", "[::ffff:127.0.0.1]"):
            with self.subTest(host=host):
                url = f"http://{host}:{self.server.server_port}/docs/article?token={SECRET}"
                self.fails(execute(BINARY, "fetch", url), 1, "private network blocked")
        self.assertEqual(self.server.connections, before)
        self.ok(self.fetch("/docs/empty"))
        self.assertGreater(self.server.connections, before, "connection counter is broken")

    def test_invalid_options_exit_2_without_requests(self):
        before = self.server.connections
        url = self.base + "/docs/article"
        for args in (
            [],
            ["serve", url],
            ["fetch"],
            ["fetch", url, url],
            ["fetch", "--dump", "pdf", url],
            ["fetch", "--timeout", "0", url],
            ["fetch", "--timeout", "soon", url],
            ["fetch", "--no-such-option", url],
            ["fetch", "--base-url", "https://example.org/", url],
            ["fetch", "--base-url", f"https://user:{SECRET}@example.org/", "-"],
            ["scrape", "-"],
            ["scrape", "--concurrency", "0", url],
            ["scrape", "-o", "out", url],
            ["scrape", "--format", "xml", url],
            ["scrape", "--format", "json", "--dump", "text", url],
            ["fetch", "--format", "json", url],
        ):
            with self.subTest(args=args):
                result = execute(BINARY, "--allow-private-network", *args)
                self.fails(result, 2, "")
                self.assertTrue(result.stderr)
        self.assertEqual(self.server.connections, before)

    def test_stdin(self):
        got = execute(BINARY, "fetch", "--dump", "links", "--base-url", "https://example.org/a/b", "-",
                      stdin="<a href='../c'>Café</a>".encode())
        self.assertEqual(self.ok(got), "https://example.org/c\tCafé\n")
        self.fails(execute(BINARY, "fetch", "-", stdin=b"\xff" + SECRET.encode()), 1, "not valid UTF-8")

    def test_output_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "page")
            self.assertEqual(self.ok(self.fetch("/docs/article", "--dump", "original", "-o", str(path))), "")
            self.assertEqual(path.read_text("utf-8"), ARTICLE)
            self.fails(self.fetch("/bad-gzip", "-o", str(path)), 1, "invalid response encoding")
            self.assertEqual(path.read_text("utf-8"), ARTICLE, "a failed fetch must keep the old file")
            self.fails(self.fetch("/docs/article", "-o", str(path / "child")), 1, "output failed")

    def test_error_status_pages_are_printed(self):
        for mode, want in (("text", f"missing {SECRET}\n"), ("original", f"<p>missing {SECRET}</p>"), ("links", "\n")):
            with self.subTest(mode=mode):
                self.assertEqual(self.ok(self.fetch("/missing", "--dump", mode)), want)

    def report(self, *args):
        result = execute(BINARY, "scrape", "--allow-private-network", "-q", *args)
        return json.loads(self.ok(result)), result.stdout.decode()

    def test_scrape_report(self):
        urls = [self.base + path for path in ("/docs/article", "/missing", "/bad-gzip", "/redirect", "/docs/empty")]
        report, text = self.report("--concurrency", "2", *urls)
        self.assertEqual(text, json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        self.assertEqual(list(report), ["total_urls", "concurrency", "total_time_ms", "avg_time_ms", "results"])
        self.assertEqual((report["total_urls"], report["concurrency"]), (5, 2))
        self.assertIsInstance(report["avg_time_ms"], float)
        for page in report["results"]:
            self.assertIsInstance(page.pop("time_ms"), int)
        page = lambda at, title: {"url": urls[at], "title": title, "eval": None, "worker": at}
        self.assertEqual(report["results"], [
            page(0, "Café & tea"), page(1, ""), {"url": urls[2], "error": "invalid response encoding"},
            page(3, "Café & tea"), page(4, "")])

    def test_scrape_text(self):
        urls = [self.base + "/docs/article", "bad"]
        got = execute(BINARY, "scrape", "--allow-private-network", "-q", "--format", "text", *urls)
        self.assertEqual(got.returncode, 0)
        self.assertEqual(re.sub(r"(?m)^\d+ms", "0ms", got.stdout.decode()), f"0ms\t{urls[0]}\tCafé & tea\n0ms\tbad\t\n")
        self.assertEqual(got.stderr, b"ichor: URL 2 failed: invalid HTTP or HTTPS URL\n")

    def test_scrape_timeout(self):
        with socket.create_server(("127.0.0.1", 0)) as silent:
            report, _ = self.report("--timeout", "1", f"http://127.0.0.1:{silent.getsockname()[1]}/", self.base + "/docs/empty")
        self.assertEqual([page.get("error") for page in report["results"]], ["timeout", None])

    def test_scrape_mixed_status(self):
        result = execute(BINARY, "scrape", "--allow-private-network", "-q", "--dump", "links",
                         self.base + "/docs/article", f"{self.base}/missing?token={SECRET}", self.base + "/docs/empty")
        self.assertEqual((result.returncode, result.stderr), (1, b""))
        self.assertEqual([json.loads(line) for line in result.stdout.splitlines()], [
            {"index": 0, "output": EXPECTED["links"].replace("{base}", self.base).rstrip("\n")},
            {"index": 1, "error": "HTTP status 404"},
            {"index": 2, "output": ""},
        ])

    def test_errors_and_progress_never_echo_secrets(self):
        with socket.create_server(("127.0.0.1", 0)) as closed:
            closed_port = closed.getsockname()[1]
        with socket.create_server(("127.0.0.1", 0)) as silent:
            for url, reason in (
                (f"{self.base}/bad-gzip?token={SECRET}", "invalid response encoding"),
                (f"http://user:{SECRET}@127.0.0.1:{closed_port}/", "invalid HTTP or HTTPS URL"),
                (f"http://127.0.0.1:{closed_port}/?token={SECRET}", "connection failed"),
                (f"http://127.0.0.1:{silent.getsockname()[1]}/?token={SECRET}", "request timed out"),
                (f"file:///{SECRET}", "invalid HTTP or HTTPS URL"),
            ):
                with self.subTest(url=url):
                    self.fails(execute(BINARY, "fetch", "--allow-private-network", "--timeout", "2", url), 1, reason)
                    # The report repeats the URL it was given on stdout only.
                    got = execute(BINARY, "scrape", "--allow-private-network", "--timeout", "2", "--format", "text", url)
                    self.assertEqual(got.returncode, 0)
                    self.assertNotIn(SECRET, got.stderr.decode())
        got = execute(BINARY, "fetch", "--allow-private-network", f"{self.base}/missing?token={SECRET}")
        self.assertIn(b"HTTP status 404", got.stderr)
        self.assertNotIn(SECRET, got.stderr.decode())


class Parity(Case):
    """Pages without scripts only. tests/coverage.py compares scrape reports."""

    def same(self, path, mode):
        args = ("fetch", "--allow-private-network", "--quiet", "--dump", mode, self.base + path)
        ours, theirs = execute(BINARY, *args), execute(OBSCURA, *args)
        self.assertEqual(theirs.returncode, 0, theirs.stderr)
        self.assertEqual((ours.returncode, ours.stdout), (0, theirs.stdout))

    def test_dump_modes(self):
        for path in (*PAGES, "/gzip", "/redirect", "/bad-utf8"):
            for mode in MODES:
                with self.subTest(path=path, mode=mode):
                    self.same(path, mode)


def main():
    global OBSCURA
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", metavar="PATH", type=pathlib.Path)
    options = parser.parse_args()
    OBSCURA = options.compare and options.compare.resolve()
    for binary in filter(None, (BINARY, OBSCURA)):
        if not os.access(binary, os.X_OK):
            parser.error(f"not an executable: {binary}")
    suite = unittest.TestSuite()
    for case in (Cli, Parity) if OBSCURA else (Cli,):
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(case))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    failed = set()
    for test, _ in result.failures + result.errors:
        test = getattr(test, "test_case", test)  # A subTest failure belongs to its method.
        if isinstance(test, unittest.TestCase):
            failed.add(f"{type(test).__name__}.{test._testMethodName}")
    if message := gate.remember(gate.REGRESSIONS, failed):
        print(message, file=sys.stderr)
    return not result.wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
