#!/usr/bin/env python3
"""NDJSON worker integration tests against loopback fixtures. Set CLI_BIN to test another build.

A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

import cli

SCRIPT = "document.title='New';document.querySelector('p').textContent='changed';console.log('hello');"


def inventory(count):
    rows = "".join(f'<tr data-id="{i}"><td>Item {i}</td><td><a href="/item/{i}">Details</a></td>'
                   f'<td>{i % 79}.99</td></tr>' for i in range(count))
    return (f'<!doctype html><title>Products</title><h1>Inventory</h1><table><tbody>{rows}</tbody></table>'
            '<script>const items=document.querySelectorAll("tr"); '
            'document.title=items.length+":"+items[items.length-1].getAttribute("data-id");</script>')


PAGES = {
    **{f"/items/{n}": inventory(n) for n in (1, 128, 5000)},
    "/mixed": "<body> A &amp; B<!--keep--><template>inert</template><p>end</p>\n</body>",
    "/script": f"<title>Old</title><p>static</p><script>{SCRIPT}</script>",
    "/query": '<title>Query</title><ul id="list"><li class="item one" data-n="1">A\n <b>b</b></li>'
              '<li class="item">C &amp; "d"</li></ul><p class="item">é</p>',
    "/long-title": "<title>" + "t" * 300 + "</title>",
    "/deep": "<div>" * 200,
    # The implicit html and body would put a static serialization over the nesting limit.
    "/replace-deep": ("<div>" * 127 + "</div>" * 127
                      + "<script>document.body.innerHTML='<p>ready</p>';document.title='Ready'</script>"),
    "/deep-after-script": "<body><script>let node = document.body;"
                          "for (let i = 0; i < 200; i++) node = node.appendChild(document.createElement('div'));"
                          "</script>",
}
STATUSES = {
    "/created": (201, {}),
    "/accepted": (202, {}),
    "/to-accepted": (302, {"Location": "/hop"}),
    "/hop": (307, {"Location": "/accepted"}),
}
NAVIGATIONAL = ("title", "dump_html", "dump_text", "dump_markdown", "dump_links")


class Handler(cli.Handler):
    def do_GET(self):
        kind, body = "text/html; charset=utf-8", PAGES.get(self.path)
        if self.path == "/plain":
            kind, body = "text/plain", "1 <b> 2"
        elif self.path == "/image":
            kind, body = "image/png", "png"
        status, headers = STATUSES.get(self.path, (200, {}))
        if self.path in STATUSES:
            body = "<title>Status</title>"
        if self.path == "/away":
            status, headers, body = 302, {"Location": self.server.away + "/script"}, ""
        if body is None:
            return super().do_GET()
        data = body.encode()
        self.send_response(status)
        for item in headers.items():
            self.send_header(*item)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Client:
    """One `ichor worker` process, driven a line at a time."""

    def __init__(self, *args):
        self.home = tempfile.TemporaryDirectory()
        env = {"HOME": self.home.name, "PATH": "/usr/bin:/bin", "TMPDIR": self.home.name}
        self.process = subprocess.Popen([str(cli.BINARY), "worker", *args], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        cwd=self.home.name, env=env, bufsize=0)
        self.pending = b""

    def receive(self, timeout=20):
        while b"\n" not in self.pending:
            if not select.select([self.process.stdout], [], [], timeout)[0]:
                raise AssertionError("no reply")
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise AssertionError("worker closed stdout")
            self.pending += chunk
        line, self.pending = self.pending.split(b"\n", 1)
        return json.loads(line)

    def raw(self, line):
        self.process.stdin.write(line + b"\n")
        return self.receive()

    def finish(self):
        """Close stdin and return (exit code, unread stdout, stderr)."""
        self.process.stdin.close()
        out, err = self.process.stdout.read(), self.process.stderr.read()
        return self.process.wait(20), self.pending + out, err

    def stop(self):
        self.process.kill()
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
            pipe.close()
        self.home.cleanup()


class WorkerCase(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.server = cli.Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def start(self, *args):
        client = Client(*args)
        self.addCleanup(client.stop)
        return client

    def ok(self, cmd, **fields):
        reply = self.client.raw(json.dumps({"cmd": cmd, **fields}).encode())
        self.assertEqual((set(reply), reply["ok"]), ({"ok", "result"}, True), reply)
        return reply["result"]

    def rejects(self, reason, line, client=None):
        reply = (client or self.client).raw(line)
        self.assertEqual((set(reply), reply["ok"]), ({"ok", "error"}, False), reply)
        self.assertIn(reason, reply["error"])
        self.assertNotIn(cli.SECRET, reply["error"])

    def fails(self, reason, cmd, client=None, **fields):
        self.rejects(reason, json.dumps({"cmd": cmd, **fields}).encode(), client)


class WorkerTests(WorkerCase):
    def setUp(self):
        self.client = self.start("--allow-private-network")

    def test_navigate_and_dump(self):
        got = self.ok("navigate", url=self.base + "/redirect")
        self.assertEqual(got, {"title": "Café & tea", "url": self.base + "/docs/article", "status": 200})
        self.assertEqual(self.ok("title"), "Café & tea")
        self.assertEqual(self.ok("dump_html"), cli.ARTICLE.removeprefix("<!DOCTYPE html>\n"))
        self.assertEqual(self.ok("dump_text"), "Site headerHome\nCafé & tea\nA bold and soft link.\n"
                                               "OneTwoFirstQuoted\nKeyValue\nExample")
        for mode in ("markdown", "links"):
            with self.subTest(mode=mode):
                want = cli.EXPECTED[mode].replace("{base}", self.base)
                self.assertEqual(self.ok("dump_" + mode) + "\n", want)

        self.ok("navigate", url=self.base + "/mixed")
        self.assertEqual(self.ok("dump_html"), "<html><head></head>" + PAGES["/mixed"] + "</html>")
        self.assertEqual(self.ok("dump_text"), " A & Bend\n")

    def test_blank_page_before_navigation_and_after_close(self):
        def blank():
            for cmd in NAVIGATIONAL:
                self.assertEqual(self.ok(cmd), "", cmd)
            self.assertEqual(self.ok("query", selector="*"), [])
            self.fails("invalid selector", "query", selector="p >")
        blank()
        self.ok("navigate", url=self.base + "/query")
        self.assertEqual(self.ok("close"), "closed")
        blank()
        self.ok("navigate", url=self.base + "/query")
        self.assertEqual(self.ok("navigate", url="about:blank"), {"title": "", "url": "about:blank", "status": None})
        blank()

    def test_wait_until(self):
        for level in ("load", "domcontentloaded", "networkidle0", "networkidle2"):
            self.assertEqual(self.ok("navigate", url=self.base + "/query", waitUntil=level)["title"], "Query")
        before = self.server.connections
        for level in ("idle", "", 1, None):
            self.fails("waitUntil must be", "navigate", url=self.base + "/docs/article", waitUntil=level)
        self.assertEqual(self.server.connections, before)
        self.assertEqual(self.ok("title"), "Query")

    def test_navigate_reports_the_final_status(self):
        for path, final, status in (("/created", "/created", 201), ("/accepted", "/accepted", 202),
                                    ("/to-accepted", "/accepted", 202)):
            with self.subTest(path=path):
                self.assertEqual(self.ok("navigate", url=self.base + path),
                                 {"title": "Status", "url": self.base + final, "status": status})
        self.assertEqual(self.ok("navigate", url=self.base + "/missing"),
                         {"title": "", "url": self.base + "/missing", "status": 404})
        self.assertEqual(self.ok("title"), "")
        self.assertEqual(self.ok("dump_text"), "missing " + cli.SECRET)

    def test_private_access_does_not_enable_scripts(self):
        self.assertEqual(self.ok("navigate", url=self.base + "/script")["title"], "Old")
        self.assertEqual(self.ok("dump_text"), "static" + SCRIPT)
        self.fails("does not run JavaScript", "evaluate", expression="1+1")

    def test_query(self):
        self.ok("navigate", url=self.base + "/query")
        one = {"tag": "li", "text": "A b", "attributes": {"class": "item one", "data-n": "1"}}
        two = {"tag": "li", "text": 'C & "d"', "attributes": {"class": "item"}}
        para = {"tag": "p", "text": "é", "attributes": {"class": "item"}}
        for selector, want in ((".item", [one, two, para]), ("ul#list > li", [one, two]), ('[data-n="1"]', [one]),
                               ("p, li.one", [one, para]), ("html > body > p", [para]), ("li + li", [two]), ("table", [])):
            with self.subTest(selector=selector):
                self.assertEqual(self.ok("query", selector=selector), want)
        self.assertEqual(self.ok("query", selector="li", limit=1), [one])
        self.assertEqual(self.ok("query", selector="li", limit=0), [])
        self.fails("selector must be", "query")
        self.fails("limit must be", "query", selector="li", limit=-1)
        self.fails("invalid selector", "query", selector="li::before")

    def test_plain_text_and_long_title(self):
        self.ok("navigate", url=self.base + "/plain")
        self.assertEqual(self.ok("dump_text"), "1 <b> 2")
        self.assertEqual(self.ok("navigate", url=self.base + "/long-title")["title"], "t" * 300)

    def test_failed_navigation_keeps_the_page(self):
        with socket.create_server(("127.0.0.1", 0)) as closed:
            port = closed.getsockname()[1]
        self.ok("navigate", url=self.base + "/query")
        for url, reason in ((f"http://127.0.0.1:{port}/?token={cli.SECRET}", "connection failed"),
                            (f"http://user:{cli.SECRET}@127.0.0.1:{port}/", "invalid HTTP or HTTPS URL"),
                            (f"file:///{cli.SECRET}", "invalid HTTP or HTTPS URL"),
                            (self.base + "/image", "page is not text"),
                            (self.base + "/deep", "HTML parse failed")):
            with self.subTest(url=url):
                self.fails(reason, "navigate", url=url)
        self.fails("url must be", "navigate")
        self.assertEqual(self.ok("title"), "Query")

    def test_private_network_denied_before_connecting(self):
        client = self.start()
        before = self.server.connections
        for host in ("127.0.0.1", "localhost", "[::ffff:127.0.0.1]"):
            with self.subTest(host=host):
                self.fails("private network blocked", "navigate", client=client,
                           url=f"http://{host}:{self.server.server_port}/query")
        self.assertEqual(self.server.connections, before)

    def test_bad_commands_do_not_stop_the_worker(self):
        self.fails("does not run JavaScript", "evaluate", expression="document.title")
        self.fails("unsupported command", cli.SECRET)
        for line, reason in ((b"garbage", "not valid JSON"), (b"[" * 100_000, "not valid JSON"),
                             (b'{"cmd":"\xff"}', "not valid UTF-8"), (b"[]", "must be a JSON object"),
                             (b"{}", "cmd must be"), (b'{"cmd":5}', "cmd must be")):
            with self.subTest(line=line[:20]):
                self.rejects(reason, line)
        self.assertEqual(self.client.raw(b'\n \r\n{"cmd":"title"}\r'), {"ok": True, "result": ""})
        self.assertEqual(self.client.finish(), (0, b"", b""))

    def test_shutdown_ignores_later_commands(self):
        self.client.process.stdin.write(b'{"cmd":"shutdown"}\n{"cmd":"title"}\n')
        self.assertEqual(self.client.receive(), {"ok": True, "result": "bye"})
        self.assertEqual(self.client.process.wait(20), 0)
        self.assertEqual(self.client.process.stdout.read(), b"")

    def test_oversized_command_ends_the_session(self):
        def feed():
            try:
                self.client.process.stdin.write(b" " * (1024 * 1024 + 1) + b"\n")
            except BrokenPipeError:
                pass
        writer = threading.Thread(target=feed)
        writer.start()
        self.assertIn("exceeds 1 MiB", self.client.receive()["error"])
        self.assertEqual(self.client.process.wait(20), 1)
        writer.join()

    def test_client_closing_stdout_is_a_clean_exit(self):
        self.client.process.stdout.close()
        self.client.process.stdin.write(b'{"cmd":"title"}\n')
        self.assertEqual(self.client.process.wait(20), 0)


class WorkerLiveTests(WorkerCase):
    live = True

    def setUp(self):
        self.client = self.start("--allow-private-network", "--trusted-origin", self.base)

    def test_navigation_uses_the_scripted_document(self):
        self.assertEqual(self.ok("navigate", url=self.base + "/replace-deep")["title"], "Ready")
        self.assertEqual(self.ok("dump_text"), "ready")

    def test_repeated_navigation_replaces_the_scripted_table(self):
        for count in (1, 128, 5000, 1):
            url = self.base + f"/items/{count}"
            last = count - 1
            self.assertEqual(self.ok("navigate", url=url, waitUntil="load")["title"], f"{count}:{last}")
            self.assertEqual(self.ok("query", selector=f'tr[data-id="{last}"]'),
                             [{"tag": "tr", "text": f"Item {last}Details{last % 79}.99",
                               "attributes": {"data-id": str(last)}}])

    def test_failed_navigation_keeps_the_live_session(self):
        self.ok("navigate", url=self.base + "/script")
        self.ok("evaluate", expression="var count = 0")
        for i, path in enumerate(("/deep", "/deep-after-script"), 1):
            with self.subTest(path=path):
                self.fails("HTML parse failed", "navigate", url=self.base + path)
                self.assertEqual(self.ok("query", selector="p")[0]["text"], "changed")
                self.assertEqual(self.ok("evaluate", expression="++count"), i)

    def test_evaluate_and_dump_share_the_page(self):
        self.assertEqual(self.ok("navigate", url=self.base + "/script")["title"], "New")
        self.assertEqual(self.ok("evaluate", expression="document.title"), "New")
        self.assertEqual(self.ok("evaluate", expression="1+1"), 2)
        self.assertEqual(self.ok("dump_text"), "changed" + SCRIPT)
        self.fails("expression must be", "evaluate", expression=1)
        self.fails("failed", "evaluate", expression=f"throw new Error('{cli.SECRET}')")
        self.assertIsNone(self.ok("evaluate", expression="var n = 3"))
        self.assertEqual(self.ok("evaluate", expression="document.title = 'Edited'; ++n"), 4)
        self.assertEqual(self.ok("title"), "Edited")
        self.assertIn("<title>Edited</title>", self.ok("dump_html"))
        self.assertEqual(self.ok("query", selector="p")[0]["text"], "changed")
        self.assertEqual(self.client.finish(), (0, b"", b""))

    def test_only_final_origin_can_run_scripts(self):
        other = cli.Server(("127.0.0.1", 0), Handler)
        self.addCleanup(other.server_close)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.shutdown)
        self.server.away = f"http://127.0.0.1:{other.server_port}"
        other.away = self.base
        self.assertEqual(self.ok("navigate", url=self.base + "/script")["title"], "New")
        for url in (self.base + "/away", self.server.away + "/script"):
            self.assertEqual(self.ok("navigate", url=url),
                             {"title": "Old", "url": self.server.away + "/script", "status": 200})
            self.assertEqual(self.ok("dump_text"), "static" + SCRIPT)
            self.fails("does not run JavaScript", "evaluate", expression="1+1")
        self.assertEqual(self.ok("navigate", url=self.server.away + "/away")["title"], "New")
        self.fails("waitUntil", "navigate", url=self.base + "/away", waitUntil="bad")
        self.assertEqual(self.ok("evaluate", expression="document.title"), "New")
        self.ok("close")
        self.fails("does not run JavaScript", "evaluate", expression="1+1")
        for path, text in (("about:blank", ""), (self.base + "/plain", "1 <b> 2")):
            self.ok("navigate", url=self.base + "/script")
            self.ok("navigate", url=path)
            self.assertEqual(self.ok("dump_text"), text)
            self.fails("does not run JavaScript", "evaluate", expression="1+1")


def main():
    if not os.access(cli.BINARY, os.X_OK):
        sys.exit(f"not an executable: {cli.BINARY}")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(WorkerTests)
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
