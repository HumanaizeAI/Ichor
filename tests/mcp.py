#!/usr/bin/env python3
"""MCP stdio integration tests against loopback fixtures. Set CLI_BIN to test another build,
and add --live for the V8 one.

A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import base64
import http.client
import json
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import cli

TOOLS = {"browser_" + name for name in
         ("navigate", "back", "forward", "reload", "close", "snapshot", "markdown", "links", "search",
          "interactive_elements", "detect_forms", "count", "get_attribute", "extract", "screenshot",
          "tab_list", "tab_new", "tab_switch", "tab_close", "pdf", "get_cookies", "set_cookie", "clear_cookies",
          "storage_state", "set_storage_state", "wait_for", "wait_for_text", "network_requests")}
DEEP = "<div>" * 200
BLANK = "URL: about:blank\nTitle: \n\n"
FORM = f"""<title>Form</title><base href="/app/"><a href="x">Go</a><a>no</a><div hidden><a href="h">hid</a></div>
<div aria-hidden="true"><button>gone</button></div><b id="who">Named</b><button aria-labelledby="who">x</button>
<form id="f" action="go" method="POST"><label for="q">Query <i>text</i></label><input id="q" name="q" value="v" required>
<label>Pass<input type="password" name="p" value="{cli.SECRET}"></label><input type="hidden" name="h" value="1">
<input type="checkbox" name="c" checked><select name="s"><option value="1">One<option value="2" selected>Two</select>
<textarea name="t">hello</textarea><button>Send</button></form><form></form><input form="f" name="late">
<ul><li class="r">1 </li><li class="r"> 2</li></ul>"""
# Unlike the pages in tests/coverage.py. BODY and ARTICLE are what Obscura 0.3.0 printed.
CONTROLS = """<html><head><title> Tea
 "house" </title></head><body><header>Top <a href="javascript:x()">js</a></header><h1>Menu</h1>
<div hidden>secret<button>gone</button></div><p style="DISPLAY : None">none</p>
<p style="visibility:hidden">dim<b style="visibility:visible">lit</b></p><dialog><a href="d">closed</a></dialog>
<label for="n">Your <i>name</i></label><input id="n" name="who" required disabled><input type="checkbox" name="">
<a href="/x"><img alt="Pic"></a><a>plain</a><span role="tab" aria-selected="true">Tab</span>
<select name="s" size="3"><option>One<option selected value="2">Two</select><textarea>a
 b</textarea><button aria-expanded="false" aria-pressed="mixed" type="submit">More</button><input type="reset">
<div tabindex="-1">no</div><div tabindex="0" title="tip"></div><div role="Button" onclick="go()">odd</div>
<p>\u1e9e tea, Tea \u00df</p><footer>End</footer></body></html>"""
BODY = ("Top js\n\nMenu\n\n\n\n\n\nlit\nYour name plainTab a\n bMore\nno\n\n\n\nodd\n\n"
        "\u1e9e tea, Tea \u00df\n\nEnd")
ARTICLE = """ref=e1-1 a "Home" role=link
ref=e1-2 a "link" role=link
ref=e1-3 a "Example" role=link
Site header\n\nHome\n\n\nCafé & tea\n\nA bold and soft link.\n\n\nOne\n\nTwo\n\n\n\nFirst\n\n\n\nQuoted\n\n\n
KeyValue\n\nExample"""
SCRIPT = ("<title>Old</title><p id=mark>static</p><script>document.title = 'Ran'; "
          "document.getElementById('mark').textContent = 'ran'</script>")
STORE = """<title>Store</title><input id=row><button id=save>Save</button><ul></ul><script>console.log('ready');
document.getElementById('save').addEventListener('click', () => {
  const row = document.createElement('li');
  row.textContent = document.getElementById('row').value;
  document.querySelector('ul').appendChild(row);
  localStorage.setItem('row', row.textContent);
});</script>"""
# {port} becomes the server's own, so localhost is another origin on the same server.
ASSETS = """<title>Assets</title><base href="/assets/"><img src="z.png"><link rel="Alternate StyleSheet" href="b.css#x">
<link rel=stylesheet href="a.css"><link rel=icon href="icon.png"><link rel=preload as=style href="early.css">
<img src="/assets/gone.png"><img src="z.png#again"><img src="moved.png"><img src=""><img><img src="cookie.png">
<img src="data:image/png;base64,AA"><img src="http://localhost:{port}/assets/other.png"><img src="http://[bad">
<img src="http://u:p@127.0.0.1:{port}/assets/login.png"><img src="ftp://127.0.0.1/x.png">
<noscript><img src="noscript.png"></noscript><template><img src="template.png"></template>"""
PAGES = {
    "/assets/a.css": "p { color: red }",
    "/assets/b.css": "é",
    "/assets/z.png": "png",
    "/assets/cookie.png": "ok",
    "/hang": "<title>Hang</title>" + "".join(f'<link rel=stylesheet href="/assets/hang.css?{n}">' for n in range(3)),
    "/crowd": "<title>Crowd</title>" + "".join(f'<img src="/assets/z.png?{n}">' for n in range(100)),
    "/script": SCRIPT,
    "/store": STORE,
    "/links": '<title>Links</title><base href="/dir/"><a href="a">A\n  b</a><a>none</a>'
              '<a href="https://example.org/x">out</a>',
    "/long": "<title>Long</title><p>" + "é" * 5000 + "</p>",
    "/deep": DEEP,
    "/form": FORM,
    "/many": "<form>" + "<input name=n>" * 5000 + "</form>" + "<form></form>" * 200,
    "/controls": CONTROLS,
    "/empty": "<html><head><title></title></head><body></body></html>",
    "/wide": "<select>" + "<option>o" * 20000 + "</select>" + "<p>" + "x" * 1000 + "</p>" + "<i>y</i>" * 40000,
}


class McpHandler(cli.Handler):
    def do_GET(self):
        self.server.paths.append(self.path)
        if self.path == "/assets/cookie.png":
            self.server.sent = self.headers.get("Cookie")
        kind, body = "text/html; charset=utf-8", PAGES.get(self.path)
        if self.path == "/catalog":
            body = "<main>" + '<article><b>row</b><i>text</i><em>1</em></article>\n' * 36000 + "</main>"
        elif self.path == "/over-node-limit":
            body = "<br>" * 393217
        elif self.path == "/plain":
            kind, body = "text/plain", "1 <b> 2"
        elif self.path == "/changing":
            number = self.server.paths.count(self.path)
            body = f"<title>N{number}</title>" + f"<p id='n{number}' class='x' data-n='{number}'>{number}</p>" * number
        elif self.path == "/cookies":  # Shows what the client sent.
            kind, body = "text/plain", self.headers.get("Cookie") or "none"
        elif self.path == "/assets/moved.png":
            self.send_response(302)
            self.send_header("Location", "/assets/target.png")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        elif self.path == "/image":
            kind, body = "image/png", "png"
        if self.path == "/assets":
            body = ASSETS.replace("{port}", str(self.server.server_port))
        elif self.path.startswith("/assets/hang.css?"):
            self.server.stop.wait(30)
            return
        elif self.path.startswith("/assets/z.png?"):
            body = "png"
        if body is None:
            return super().do_GET()
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        if self.path in ("/cookies", "/assets"):
            self.send_header("Set-Cookie", "sid=1; HttpOnly")
        self.end_headers()
        self.wfile.write(data)


class Client:
    """One `ichor mcp` process, driven a line at a time."""

    def __init__(self, *args):
        self.home = tempfile.TemporaryDirectory()
        env = {"HOME": self.home.name, "PATH": "/usr/bin:/bin", "TMPDIR": self.home.name}
        self.process = subprocess.Popen([str(cli.BINARY), "mcp", *args], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        cwd=self.home.name, env=env, bufsize=0)
        self.pending = b""
        self.last = 0

    def send(self, data):
        self.process.stdin.write(data)

    def receive(self, timeout=20):
        while b"\n" not in self.pending:
            if not select.select([self.process.stdout], [], [], timeout)[0]:
                raise AssertionError("no reply")
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise AssertionError("server closed stdout")
            self.pending += chunk
        line, self.pending = self.pending.split(b"\n", 1)
        return json.loads(line)

    def raw(self, line):
        self.send(line + b"\n")
        return self.receive()

    def request(self, method, **params):
        self.last += 1
        reply = self.raw(json.dumps({"jsonrpc": "2.0", "id": self.last, "method": method, "params": params}).encode())
        assert reply["id"] == self.last and reply["jsonrpc"] == "2.0", reply
        return reply

    def finish(self):
        """Close stdin and return (exit code, unread stdout, stderr)."""
        self.process.stdin.close()
        out, err = self.process.stdout.read(), self.process.stderr.read()
        code = self.process.wait(20)
        return code, self.pending + out, err

    def stop(self):
        self.process.kill()
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
            pipe.close()
        self.home.cleanup()


class HttpServer:
    """One `ichor mcp --http` process on a free port."""

    def __init__(self, *args):
        self.home = tempfile.TemporaryDirectory()
        env = {"HOME": self.home.name, "PATH": "/usr/bin:/bin", "TMPDIR": self.home.name}
        self.process = subprocess.Popen([str(cli.BINARY), "mcp", "--http", "--port", "0", *args],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        cwd=self.home.name, env=env)
        if not select.select([self.process.stderr], [], [], 20)[0]:
            self.stop()
            raise AssertionError("server did not start")
        line = self.process.stderr.readline().decode()
        match = re.fullmatch(r"ichor: MCP listening on http://127\.0\.0\.1:(\d+)/mcp\n", line)
        if not match:
            self.stop()
            raise AssertionError(line)
        self.port = int(match[1])

    def send(self, body=b"", session=None, method="POST", path="/mcp", headers=()):
        """Return (status, headers, body). A header set to None is left out."""
        fields = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json", "Mcp-Session-Id": session,
                  "Content-Length": str(len(body)), **dict(headers)}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in fields.items():
                for item in value if isinstance(value, list) else [value]:
                    if item is not None:
                        connection.putheader(name, item)
            connection.endheaders(body)
            reply = connection.getresponse()
            return reply.status, reply.headers, reply.read()
        finally:
            connection.close()

    def stop(self):
        """End the process once and return everything it printed after the first line."""
        if self.process.stdout.closed:
            return b""
        self.process.kill()
        out, err = self.process.communicate()
        self.home.cleanup()
        return out + err


INITIALIZE = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}).encode()
PING = b'{"jsonrpc":"2.0","id":7,"method":"ping"}'


class HttpClient:
    """An initialized HTTP session with the same request() as Client."""

    def __init__(self, server):
        self.server, self.last = server, 0
        status, headers, _ = server.send(INITIALIZE)
        assert status == 200, status
        self.session = headers["Mcp-Session-Id"]

    def request(self, method, **params):
        self.last += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self.last, "method": method, "params": params}).encode()
        status, _, reply = self.server.send(body, self.session)
        assert status == 200, (status, reply)
        return json.loads(reply)


class McpCase(unittest.TestCase):
    """A fixture server, and helpers that call tools on either transport."""

    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.server = cli.Server(("127.0.0.1", 0), McpHandler)
        cls.server.paths = []
        cls.server.stop = threading.Event()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop.set()
        cls.server.shutdown()
        cls.server.server_close()

    def start(self, *args):
        client = Client(*args)
        self.addCleanup(client.stop)
        return client

    def call(self, name, /, client=None, **arguments):
        reply = (client or self.client).request("tools/call", name="browser_" + name, arguments=arguments)
        result = reply["result"]
        self.assertEqual([item["type"] for item in result["content"]], ["text"])
        return result["isError"], result["content"][0]["text"]

    def serve(self, *args):
        server = HttpServer(*args)
        self.addCleanup(server.stop)
        return server

    def clients(self, *args):
        """The same session on stdio and on HTTP."""
        return self.start(*args), HttpClient(self.serve(*args))

    def loads_page_only(self, *args):
        for client in self.clients("--allow-private-network", *args):
            self.server.paths.clear()
            self.assertFalse(self.call("navigate", client=client, url=self.base + "/assets")[0])
            self.assertEqual(self.server.paths, ["/assets"])


class McpTests(McpCase):
    def setUp(self):
        self.client = self.start("--allow-private-network")

    def ok(self, name, **arguments):
        failed, text = self.call(name, **arguments)
        self.assertFalse(failed, text)
        return text

    def fails(self, reason, name, **arguments):
        failed, text = self.call(name, **arguments)
        self.assertTrue(failed, text)
        self.assertIn(reason, text)
        self.assertNotIn(cli.SECRET, text)

    def error(self, line, code, id=None):
        reply = self.client.raw(line)
        self.assertEqual((reply["error"]["code"], reply["id"]), (code, id))

    def test_handshake_and_tool_list(self):
        for asked, want in (("2024-11-05", "2024-11-05"), ("2025-06-18", "2025-06-18"), ("1999-01-01", "2025-11-25")):
            result = self.client.request("initialize", protocolVersion=asked, capabilities={}, clientInfo={})["result"]
            self.assertEqual(result["protocolVersion"], want)
            self.assertEqual((result["capabilities"], result["serverInfo"]["name"]), ({"tools": {}}, "ichor"))
        self.client.send(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.assertEqual(self.client.request("ping")["result"], {})
        tools = self.client.request("tools/list")["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools}, TOOLS)
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertTrue(tool["description"])
        self.assertEqual(self.client.finish(), (0, b"", b""))

    def test_slim_lists_fewer_tools_but_runs_all(self):
        slim = {"browser_" + name for name in ("navigate", "snapshot", "markdown", "close", "screenshot", "wait_for")}
        for client in (self.start("--slim", "--allow-private-network"), HttpClient(self.serve("--slim", "--allow-private-network"))):
            with self.subTest(client=type(client).__name__):
                tools = client.request("tools/list")["result"]["tools"]
                self.assertEqual({tool["name"] for tool in tools}, slim)
                self.assertFalse(self.call("navigate", client=client, url=self.base + "/form")[0])
                self.assertEqual(self.call("count", client=client, selector="li.r"), (False, "2"))

    def test_http_session_lifecycle(self):
        server = self.serve()
        status, headers, body = server.send(INITIALIZE)
        self.assertEqual((status, headers["Content-Type"], headers["Cache-Control"]), (200, "application/json", "no-store"))
        self.assertIsNone(headers["Access-Control-Allow-Origin"])
        self.assertEqual(json.loads(body)["result"]["protocolVersion"], "2025-06-18")
        session = headers["Mcp-Session-Id"]
        self.assertRegex(session, r"\A[0-9a-f]{32}\Z")
        note = b'{"jsonrpc":"2.0","method":"notifications/initialized"}'
        status, _, body = server.send(note, session, headers={"MCP-Protocol-Version": "2025-06-18"})
        self.assertEqual((status, body), (202, b""))
        status, headers, body = server.send(PING, session)
        self.assertEqual((status, json.loads(body)), (200, {"jsonrpc": "2.0", "id": 7, "result": {}}))
        self.assertIsNone(headers["Mcp-Session-Id"])
        self.assertEqual(server.send(INITIALIZE, session)[0], 400)
        self.assertEqual(server.send(method="DELETE", session=session)[0], 204)
        self.assertEqual(server.send(PING, session)[0], 404)
        self.assertEqual(server.send(method="DELETE", session=session)[0], 404)

    def test_http_clients_are_isolated(self):
        server = self.serve("--allow-private-network")
        one, two = HttpClient(server), HttpClient(server)
        self.assertNotEqual(one.session, two.session)
        self.assertFalse(self.call("navigate", client=one, url=self.base + "/form")[0])
        ref = self.call("interactive_elements", client=one)[1].split(" ")[0].removeprefix("ref=")
        # The other client sees an empty page of its own.
        self.assertEqual(self.call("snapshot", client=two), (False, BLANK))
        for name, arguments in (("back", {}), ("reload", {}), ("screenshot", {}),
                                ("get_attribute", {"ref": ref, "attribute": "href"})):
            with self.subTest(name=name):
                failed, text = self.call(name, client=two, **arguments)
                self.assertTrue(failed)
                self.assertNotIn("/form", text)
        self.assertFalse(self.call("navigate", client=two, url=self.base + "/long")[0])
        self.assertIn("Title: Long", self.call("snapshot", client=two)[1])
        self.assertIn("Title: Form", self.call("snapshot", client=one)[1])
        self.call("close", client=two)
        self.assertEqual(server.send(method="DELETE", session=two.session)[0], 204)
        self.assertIn("Title: Form", self.call("snapshot", client=one)[1])
        # A new client starts empty, even on a slot another client used.
        self.assertEqual(self.call("snapshot", client=HttpClient(server)), (False, BLANK))
        # No session, a wrong one or a near miss reaches nobody's page.
        call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "browser_snapshot"}}).encode()
        near = one.session[:-1] + ("0" if one.session[-1] != "0" else "1")
        for session, want in ((None, 400), ("", 404), (near, 404), (one.session[:8], 404)):
            with self.subTest(session=session):
                status, _, body = server.send(call, session)
                self.assertEqual(status, want)
                self.assertNotIn(b"Form", body)
        self.assertNotIn(one.session.encode(), server.stop())

    def test_http_refuses_browsers_and_foreign_hosts(self):
        server = self.serve()
        session = HttpClient(server).session
        port = server.port
        for host in (f"127.0.0.1:{port}", "127.0.0.1", f"localhost:{port}", f"LOCALHOST:{port}", f"[::1]:{port}"):
            with self.subTest(host=host):
                self.assertEqual(server.send(PING, session, headers={"Host": host})[0], 200)
        for host in ("evil.test", f"evil.test:{port}", f"127.0.0.1.evil.test:{port}", f"localhost.evil.test:{port}",
                     "127.0.0.1:x", "127.0.0.1:", "user@127.0.0.1", "0.0.0.0", "", None,
                     [f"127.0.0.1:{port}", "evil.test"], ["evil.test", f"127.0.0.1:{port}"]):
            with self.subTest(host=host):
                self.assertIn(server.send(PING, session, headers={"Host": host})[0], (400, 403))
        for origin in ("https://evil.test", "null", f"http://127.0.0.1:{port}", "", "\xff"):
            for method in ("POST", "DELETE", "OPTIONS", "GET"):
                with self.subTest(origin=origin, method=method):
                    status, headers, _ = server.send(PING, session, method=method, headers={"Origin": origin})
                    self.assertEqual(status, 403)
                    self.assertIsNone(headers["Access-Control-Allow-Origin"])
        self.assertEqual(server.send(PING, session)[0], 200)

    def test_http_rejects_bad_requests(self):
        server = self.serve()
        session = HttpClient(server).session
        for want, options in ((404, {"path": "/"}), (404, {"path": "/mcp/x"}), (405, {"method": "GET"}),
                              (405, {"method": "PUT"}), (415, {"headers": {"Content-Type": "text/plain"}}),
                              (415, {"headers": {"Content-Type": None}}),
                              (200, {"headers": {"Content-Type": "Application/JSON; charset=utf-8"}}),
                              (400, {"headers": {"MCP-Protocol-Version": "1999-01-01"}}), (400, {"body": b"junk"}),
                              (400, {"session": None}), (400, {"session": None, "method": "DELETE"}),
                              (413, {"body": b" " * (1024 * 1024 + 1)})):
            with self.subTest(want=want, options=str(options)[:80]):
                self.assertEqual(server.send(**{"body": PING, "session": session, **options})[0], want)
        batch = b"[" + INITIALIZE + b"]"
        self.assertEqual(server.send(batch)[0], 400)
        self.assertEqual(server.send(PING, session)[0], 200)

    def test_http_binds_loopback_and_caps_sessions(self):
        server = self.serve()
        listing = subprocess.run(["lsof", "-nP", "-a", "-p", str(server.process.pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
                                 capture_output=True, text=True).stdout if shutil.which("lsof") else None
        if listing is not None:
            self.assertEqual([line for line in listing.splitlines() if line[0] == "n"], [f"n127.0.0.1:{server.port}"])
        clients = [HttpClient(server) for _ in range(32)]
        self.assertEqual(len({client.session for client in clients}), 32)
        self.assertEqual(server.send(INITIALIZE)[0], 503)
        self.assertEqual(clients[0].request("ping")["result"], {})
        self.assertEqual(server.send(method="DELETE", session=clients[1].session)[0], 204)
        self.assertEqual(server.send(INITIALIZE)[0], 200)

    def test_http_port_in_use(self):
        with socket.create_server(("127.0.0.1", 0)) as busy:
            port = busy.getsockname()[1]
            result = cli.execute(cli.BINARY, "mcp", "--http", "--port", str(port))
        self.assertEqual((result.returncode, result.stdout), (1, b""))
        self.assertIn(b"MCP server failed", result.stderr)

    def test_read_the_page(self):
        page = self.base + "/docs/article"
        self.assertEqual(self.ok("navigate", url=self.base + "/redirect"), f'Navigated to {page} — "Café & tea"')
        head = f"URL: {page}\nTitle: Café & tea"
        self.assertEqual(self.ok("snapshot"), head + "\n\n" + ARTICLE)
        self.assertEqual(self.ok("snapshot", max_chars=0), head)
        self.assertEqual(self.ok("markdown"), cli.EXPECTED["markdown"].rstrip("\n"))
        self.assertEqual(self.ok("search", query="BOLD", context_chars=2), '1 match(es). {"offset":36,"snippet":"A bold and"}')
        self.assertEqual(self.ok("search", query="BOLD", case_sensitive=True), 'No matches for "BOLD".')

    def test_matches_reference_text(self):
        """Exact text of the pinned reference on input unlike the coverage cases."""
        page = self.base + "/controls"
        self.assertEqual(self.ok("navigate", url=page), f'Navigated to {page} — "Tea "house""')
        rows = """a "js" role=link
input "Your name" role=textbox name="who" disabled=true required=true
input "" role=checkbox type="checkbox" name="" checked=false
a "Pic" role=link
span "Tab" role=tab selected=true
select "" role=listbox name="s"
textarea "a\\n b" role=textbox
button "More" role=button type="submit" expanded=false
input "Reset" role=button type="reset"
div "tip" role=generic
div "odd" role=generic""".splitlines()
        # Hidden controls are not listed, but they do take a number.
        rows = [f"{number} {row}" for number, row in zip((1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13), rows)]
        head = f'URL: {page}\nTitle: Tea "house"'
        text = self.ok("snapshot")
        self.assertEqual(text.split("\n\n")[0], head)
        self.assertEqual(text.split("\n\n", 1)[1].split("\n")[:11], ["ref=e1-" + row for row in rows])
        self.assertEqual("\n".join(text.split("\n\n", 1)[1].split("\n")[11:]), BODY)
        self.assertEqual(self.ok("interactive_elements").splitlines(), ["ref=e2-" + row for row in rows])
        self.assertEqual(self.ok("snapshot", max_chars=40), head + "\n\nref=e3-" + rows[0] + "\n...(10 controls omitted; "
                         f"use browser_interactive_elements)\n{BODY[:14]}\n...(truncated, {len(BODY) - 14} more chars)")
        self.assertEqual(self.ok("links").splitlines(),
                         ['{"text":"closed","href":"%s/d"}' % self.base, '{"text":"","href":"%s/x"}' % self.base])
        self.assertEqual(self.ok("search", query='no "way"'), 'No matches for "no \\"way\\"".')
        self.assertEqual(self.ok("extract", schema={"a[]": "h1", "b": "video", "c[]": "video", "d": "#n@name"}),
                         '{\n  "a": [\n    "Menu"\n  ],\n  "b": null,\n  "c": [],\n  "d": "who"\n}')
        self.assertEqual(self.ok("detect_forms"), "[]")
        self.assertEqual(self.ok("get_attribute", ref="e3-4", attribute="name", max_chars=1), "w\n...(truncated, 2 more chars)")
        empty = self.base + "/empty"
        self.assertEqual(self.ok("navigate", url=empty), f'Navigated to {empty} — ""')
        self.assertEqual(self.ok("interactive_elements"), "No interactive elements on this page.")
        self.assertEqual(self.ok("links"), "No links found.")
        self.assertEqual(self.ok("back"), f"Back to {page}")
        self.assertEqual(self.ok("forward"), f"Forward to {empty}")
        self.assertEqual(self.ok("reload"), f"Reloaded {empty}")
        for reason, name, arguments in (
                ("No forward page in history.", "forward", {}), ("Missing url parameter", "navigate", {}),
                ("Missing query parameter", "search", {}), ("Missing selector parameter", "count", {}),
                ("Missing schema object", "extract", {}), ("Element not found: video", "get_attribute",
                                                           {"selector": "video", "attribute": "src"}),
                ("Missing 'ref' or 'selector' parameter", "get_attribute", {"attribute": "src"}),
                ("unknown ref 'e3-4'; call browser_snapshot first to refresh the ref table", "get_attribute",
                 {"ref": "e3-4", "attribute": "name"})):
            with self.subTest(reason=reason):
                self.assertEqual(self.call(name, **arguments), (True, "Error: " + reason))
        self.assertEqual(self.ok("close"), "All browser tabs closed.")
        self.assertEqual(self.call("back"), (True, "Error: No previous page in history."))
        self.assertEqual(self.call("reload"), (True, "Error: Nothing to reload."))

    def test_links(self):
        self.ok("navigate", url=self.base + "/links")
        inside = {"text": "A b", "href": self.base + "/dir/a"}
        outside = {"text": "out", "href": "https://example.org/x"}
        for arguments, want in (({}, [inside, outside]), ({"limit": 1}, [inside]), ({"limit": 0}, []),
                                ({"internal_only": True}, [inside])):
            with self.subTest(arguments=arguments):
                text = self.ok("links", **arguments)
                rows = [] if text == "No links found." else text.splitlines()
                self.assertEqual([json.loads(row) for row in rows], want)

    def test_interactive_elements_and_refs(self):
        self.ok("navigate", url=self.base + "/form")
        rows = self.ok("interactive_elements").splitlines()
        self.assertEqual([row.split(" ", 1)[1] for row in rows], [
            'a "Go" role=link',
            'button "Named" role=button',
            'input "Query text" role=textbox name="q" value="v" required=true',
            'input "Pass" role=textbox type="password" name="p"',
            'input "" role=checkbox type="checkbox" name="c" checked=true',
            'select "" role=combobox name="s"',
            'textarea "hello" role=textbox name="t"',
            'button "Send" role=button',
            'input "" role=textbox name="late"',
        ])
        refs = [row.split(" ", 1)[0].removeprefix("ref=") for row in rows]
        self.assertEqual(self.ok("get_attribute", ref=refs[0], attribute="href"), "x")
        self.assertEqual(self.ok("get_attribute", ref=refs[2], attribute="NAME"), "q")
        rows = self.ok("interactive_elements", limit=1).splitlines()
        self.assertEqual(rows, ['ref=e2-1 a "Go" role=link', "[truncated, more elements follow]"])
        self.assertEqual(refs[0], "e1-1")
        self.assertEqual(self.ok("get_attribute", ref="e2-1", attribute="href"), "x")
        page = "e2"
        for ref in (refs[0], page + "-999999", page + "-", page + "-0", "e", "x"):
            with self.subTest(ref=ref):
                self.fails(f"unknown ref '{ref}'; call browser_snapshot first", "get_attribute", ref=ref, attribute="href")
        self.ok("reload")
        self.fails("unknown ref 'e2-1'", "get_attribute", ref="e2-1", attribute="href")
        self.ok("close")
        self.ok("navigate", url=self.base + "/form")
        self.fails("unknown ref 'e2-1'", "get_attribute", ref="e2-1", attribute="href")

    def assert_page(self, number, client=None):
        """Every selector tool sees version `number` of /changing and nothing of an earlier one."""
        old = number - 1
        for selector, want in ((".x", number), ("p", number), (f"#n{number}", number), (f"#n{old}", 0), ("[data-n]", number),
                               (f"[data-n='{number}']", number), (f"[data-n='{old}']", 0), ("html > body > p, body > p, p", number)):
            self.assertEqual(self.call("count", client=client, selector=selector), (False, str(want)), selector)
        self.assertEqual(self.call("get_attribute", client=client, selector="p.x", attribute="data-n"), (False, str(number)))
        self.assertTrue(self.call("get_attribute", client=client, selector=f"#n{old}", attribute="id")[0])
        got = self.call("extract", client=client, schema={"all[]": ".x", "id": "[data-n]@id", "old": f"#n{old}", "title": "title"})[1]
        self.assertEqual(json.loads(got), {"all": [str(number)] * number, "id": f"n{number}", "old": None, "title": f"N{number}"})

    def test_selectors_follow_page_changes(self):
        self.server.paths.clear()
        page = self.base + "/changing"
        self.ok("navigate", url=page)
        self.assert_page(1)
        self.ok("reload")
        self.assert_page(2)
        self.ok("navigate", url=page)
        self.assert_page(3)
        self.fails("HTTP status 404", "navigate", url=self.base + "/missing")
        self.assert_page(3)
        self.ok("back")
        self.assert_page(4)
        self.ok("forward")
        self.assert_page(5)
        self.ok("navigate", url=self.base + "/form")
        self.assertEqual(self.ok("count", selector=".x"), "0")
        self.ok("close")
        self.assertEqual(self.ok("count", selector=".x"), "0")
        self.fails("no page is open", "screenshot")

    def test_http_clients_do_not_share_parsed_pages(self):
        self.server.paths.clear()
        server = self.serve("--allow-private-network")
        clients = [HttpClient(server) for _ in range(3)]
        for client in clients:
            self.assertFalse(self.call("navigate", client=client, url=self.base + "/changing")[0])
        for _ in range(2):
            for number, client in enumerate(clients, 1):
                self.assert_page(number, client)
        self.call("close", client=clients[0])
        self.assertEqual(self.call("count", client=clients[0], selector=".x"), (False, "0"))
        self.assert_page(3, clients[2])

    def test_detect_forms(self):
        self.ok("navigate", url=self.base + "/form")
        self.assertEqual({field["ref"] for field in json.loads(self.ok("detect_forms"))[0]["fields"]}, {None})
        self.ok("snapshot")
        text = self.ok("detect_forms")
        self.assertNotIn(cli.SECRET, text)
        form, empty = json.loads(text)
        self.assertEqual([form[key] for key in ("index", "id", "name", "action", "method")],
                         [0, "f", "", self.base + "/app/go", "post"])
        self.assertEqual((empty["method"], empty["action"], empty["fields"]), ("get", self.base + "/form", []))
        fields = {field["name"] or field["tag"]: field for field in form["fields"]}
        self.assertEqual(list(fields), ["q", "p", "h", "c", "s", "t", "button", "late"])
        query = dict(fields["q"])
        self.assertEqual(self.ok("get_attribute", ref=query.pop("ref"), attribute="id"), "q")
        self.assertEqual(query, {"tag": "input", "type": "text", "name": "q", "value": "v", "checked": False,
                                 "required": True, "label": "Query text", "options": None})
        self.assertEqual((fields["p"]["value"], fields["p"]["label"]), ("", "Pass"))
        self.assertTrue(fields["c"]["checked"])
        self.assertEqual(fields["s"]["value"], "2")
        self.assertEqual(fields["s"]["options"], [{"value": "1", "text": "One"}, {"value": "2", "text": "Two"}])

    def test_selectors(self):
        self.ok("navigate", url=self.base + "/form")
        self.assertEqual(self.ok("count", selector="li.r"), "2")
        self.assertEqual(self.ok("count", selector="video"), "0")
        self.assertEqual(self.ok("count", selector="li["), "0")
        self.assertEqual(self.ok("get_attribute", selector="a", attribute="href"), "x")
        self.assertEqual(self.ok("get_attribute", selector="a", attribute="title"), "")
        self.assertEqual(self.ok("get_attribute", selector="#who", attribute="id", max_chars=3), "who")
        self.fails("Element not found: video", "get_attribute", selector="video", attribute="src")
        got = self.ok("extract", schema={"rows[]": ".r", "one": ".r", "to": "a@href", "names[]": "#f > input@name",
                                         "at": "a[href='x']", "none": "video", "empty[]": "video"})
        self.assertEqual(json.loads(got), {"rows": ["1", "2"], "one": "1", "to": "x", "names": ["q", "h", "c"],
                                           "at": "Go", "none": None, "empty": []})
        for name, arguments in (("extract", {"schema": {"a": "li["}}),
                                ("get_attribute", {"selector": "li[", "attribute": "id"})):
            with self.subTest(name=name):
                self.fails("invalid selector", name, **arguments)

    def test_extract_json_shape_and_escaping(self):
        self.ok("navigate", url=self.base + "/form")
        self.assertEqual(self.ok("extract", schema={}), "{}")
        key = 'quote"\\é\n'
        schema = {key: "title", "all[]": "li", "none": "video", "empty[]": "video"}
        want = {key: "Form", "all": ["1", "2"], "none": None, "empty": []}
        self.assertEqual(self.ok("extract", schema=schema), json.dumps(want, ensure_ascii=False, indent=2))

    def test_large_catalog_and_node_limit(self):
        self.ok("navigate", url=self.base + "/catalog")
        self.assertEqual(self.ok("count", selector="article > b"), "36000")
        self.fails("NodeLimit", "navigate", url=self.base + "/over-node-limit")
        self.assertEqual(self.ok("count", selector="article > em"), "36000")

    def test_large_pages_give_bounded_output(self):
        self.ok("navigate", url=self.base + "/many")
        text = self.ok("detect_forms")
        self.assertLess(len(text), 110_000)
        self.assertEqual(json.loads(text)[-1], {"truncated": True})
        text = self.ok("interactive_elements", limit=10**9)
        self.assertLess(len(text), 110_000)
        self.assertTrue(text.endswith("[truncated, more elements follow]"))
        self.ok("navigate", url=self.base + "/wide")
        self.assertEqual(self.ok("count", selector="i"), "40000")
        self.fails("extract output exceeds", "extract", schema={"all[]": "i"})

    def test_screenshot(self):
        self.fails("no page is open", "screenshot")
        self.ok("navigate", url=self.base + "/docs/article")
        for arguments, size in (({}, (1280, 720)), ({"width": 320, "height": 200}, (320, 200))):
            with self.subTest(arguments=arguments):
                result = self.client.request("tools/call", name="browser_screenshot", arguments=arguments)["result"]
                self.assertFalse(result["isError"], result)
                (image,) = result["content"]
                self.assertEqual((image["type"], image["mimeType"]), ("image", "image/png"))
                data = base64.b64decode(image["data"], validate=True)
                self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(struct.unpack(">II", data[16:24]), size)
        for arguments in ({"width": 0}, {"height": 32769}, {"width": 32768, "height": 32768}, {"width": 2**64 - 1}):
            with self.subTest(arguments=arguments):
                self.fails("width and height must be", "screenshot", **arguments)

    def test_truncation_counts_characters(self):
        self.ok("navigate", url=self.base + "/long")
        self.assertEqual(self.ok("markdown").count("é"), 4000)
        self.assertEqual(self.ok("snapshot", max_chars=7).count("é"), 7)
        self.assertEqual(self.ok("markdown", max_chars=5000), "é" * 5000)

    def test_text_and_binary_responses(self):
        self.ok("navigate", url=self.base + "/plain")
        self.assertTrue(self.ok("snapshot").endswith("\n\n1 <b> 2"))
        self.fails("page is not text", "navigate", url=self.base + "/image")

    def test_history_reload_and_close(self):
        self.assertEqual(self.ok("snapshot"), BLANK)
        self.assertEqual(self.ok("tab_list"), '* tab-1  about:blank  ""')
        self.assertEqual(self.call("reload"), (True, "Error: Nothing to reload."))
        self.fails("No previous page in history.", "back")
        for path in ("/links", "/long", "/docs/article"):
            self.ok("navigate", url=self.base + path)
        self.assertIn("/long", self.ok("back"))
        self.assertIn("/links", self.ok("back"))
        self.fails("No previous page in history.", "back")
        self.assertIn("/long", self.ok("forward"))
        before = self.server.paths.count("/long")
        self.assertEqual(self.ok("reload"), f"Reloaded {self.base}/long")
        self.assertIn("Title: Long", self.ok("snapshot"))
        self.assertEqual(self.server.paths.count("/long"), before + 1)
        self.ok("navigate", url=self.base + "/docs/empty")
        self.fails("No forward page in history.", "forward")
        self.assertIn("/long", self.ok("back"))
        self.assertEqual(self.ok("close"), "All browser tabs closed.")
        self.assertEqual(self.ok("markdown"), "")
        self.fails("No previous page in history.", "back")

    def test_tabs(self):
        """Each transport drives the same browser: tabs have their own page and history, and IDs are never reused."""
        links, long = self.base + "/links", self.base + "/long"
        for client in (self.client, HttpClient(self.serve("--allow-private-network"))):
            with self.subTest(client=type(client).__name__):
                call = lambda tool, /, **arguments: self.call(tool, client=client, **arguments)
                self.assertEqual(call("tab_list"), (False, "No tabs open."))
                self.assertEqual(call("tab_close"), (True, "Error: No tab to close"))
                self.assertFalse(call("navigate", url=links)[0])
                self.assertEqual(call("tab_new", url=long), (False, f"Opened tab-2 and navigated to {long}"))
                self.assertEqual(call("tab_list")[1], f'  tab-1  {links}  "Links"\n* tab-2  {long}  "Long"')
                self.assertEqual(call("back"), (True, "Error: No previous page in history."))
                self.assertFalse(call("navigate", url=self.base + "/form")[0])
                self.assertEqual(call("tab_switch", tab_id="tab-1"), (False, "Active tab: tab-1"))
                self.assertIn("Title: Links", call("snapshot")[1])
                self.assertEqual(call("back"), (True, "Error: No previous page in history."))
                self.assertEqual(call("get_attribute", ref="e1-1", attribute="href"), (False, "a"))
                self.assertEqual(call("tab_new"), (False, "Opened tab-3 (about:blank)."))
                self.assertTrue(call("get_attribute", ref="e1-1", attribute="href")[0])
                self.assertEqual(call("snapshot")[1].rstrip(), "URL: about:blank\nTitle:")
                self.assertEqual(call("count", selector="*"), (False, "0"))
                self.assertEqual(call("reload"), (True, "Error: Nothing to reload."))
                self.assertEqual(call("tab_close", tab_id="tab-1"), (False, "Closed tab-1. Active tab now tab-3."))
                self.assertEqual(call("tab_close"), (False, "Closed tab-3. Active tab now tab-2."))
                self.assertEqual(call("back"), (False, f"Back to {long}"))
                self.assertEqual(call("tab_close"), (False, "Closed tab-2. No tabs remain."))
                self.assertFalse(call("navigate", url=links)[0])
                self.assertEqual(call("tab_list")[1], f'* tab-4  {links}  "Links"')
                self.assertEqual(call("close"), (False, "All browser tabs closed."))
                self.assertEqual(call("tab_list"), (False, "No tabs open."))

    def test_tab_arguments_and_failures(self):
        self.ok("navigate", url=self.base + "/links")
        for name, arguments, reason in (("tab_switch", {}, "Missing tab_id parameter"),
                                        ("tab_switch", {"tab_id": 1}, "tab_id must be"),
                                        ("tab_switch", {"tab_id": "nope"}, "No such tab: nope"),
                                        ("tab_close", {"tab_id": "tab-01"}, "No such tab: tab-01"),
                                        ("tab_new", {"url": 5}, "url must be"),
                                        ("tab_new", {"url": f"file:///{cli.SECRET}"}, "invalid HTTP or HTTPS URL")):
            with self.subTest(name=name, arguments=arguments):
                self.fails(reason, name, **arguments)
        # The tab stays open when its page fails to load.
        self.assertEqual(self.ok("tab_list"), f'  tab-1  {self.base}/links  "Links"\n* tab-2  about:blank  ""')
        for _ in range(14):
            self.ok("tab_new")
        self.fails("too many tabs", "tab_new")
        self.ok("tab_close")
        self.ok("tab_new", url="about:blank")

    def test_cookies_follow_the_session(self):
        """Tabs of one client share cookies, other clients never see them, and closing tabs keeps them."""
        page = self.base + "/cookies"
        server = self.serve("--allow-private-network")
        other = HttpClient(server)
        for client in (self.client, HttpClient(server)):
            with self.subTest(client=type(client).__name__):
                call = lambda tool, /, **arguments: self.call(tool, client=client, **arguments)
                self.assertEqual(call("get_cookies"), (False, "No cookies."))
                self.assertFalse(call("set_cookie", name="a", value="b", domain="127.0.0.1")[0])
                self.assertFalse(call("tab_new", url=page)[0])
                self.assertTrue(call("snapshot")[1].endswith("\na=b"))
                self.assertFalse(call("tab_new", url=page)[0])
                self.assertEqual(set(call("snapshot")[1].split("\n")[-1].split("; ")), {"a=b", "sid=1"})
                state = json.loads(call("storage_state")[1])
                self.assertEqual({cookie["name"] for cookie in state["cookies"]}, {"a", "sid"})
                self.assertFalse(call("close")[0])
                self.assertIn('"sid"', call("get_cookies")[1])
                self.assertFalse(call("clear_cookies")[0])
                self.assertFalse(call("navigate", url=page)[0])
                self.assertTrue(call("snapshot")[1].endswith("\nnone"))
                self.assertFalse(call("clear_cookies")[0])
                self.assertFalse(call("set_storage_state", state=state)[0])
                self.assertFalse(call("reload")[0])
                self.assertEqual(set(call("snapshot")[1].split("\n")[-1].split("; ")), {"a=b", "sid=1"})
        self.assertEqual(self.call("get_cookies", client=other), (False, "No cookies."))
        self.assertFalse(self.call("navigate", client=other, url=page)[0])
        self.assertTrue(self.call("snapshot", client=other)[1].endswith("\nnone"))

    def test_pdf(self):
        self.fails("no page is open", "pdf")
        for client in (self.client, HttpClient(self.serve("--allow-private-network"))):
            with self.subTest(client=type(client).__name__):
                self.assertFalse(self.call("navigate", client=client, url=self.base + "/links")[0])
                result = client.request("tools/call", name="browser_pdf", arguments={"landscape": True})["result"]
                self.assertFalse(result["isError"])
                (item,) = result["content"]
                self.assertEqual((item["type"], item["resource"]["mimeType"]), ("resource", "application/pdf"))
                self.assertTrue(base64.b64decode(item["resource"]["blob"], validate=True).startswith(b"%PDF-"))

    def test_http_clients_do_not_share_tabs(self):
        server = self.serve("--allow-private-network")
        first, second = HttpClient(server), HttpClient(server)
        self.assertFalse(self.call("navigate", client=first, url=self.base + "/links")[0])
        self.assertEqual(self.call("tab_list", client=second), (False, "No tabs open."))
        self.assertTrue(self.call("tab_switch", client=second, tab_id="tab-1")[0])

    def test_history_is_bounded(self):
        for number in range(52):
            self.ok("navigate", url=f"{self.base}/docs/empty?{number}")
        for _ in range(49):
            last = self.ok("back")
        self.assertEqual(last, f"Back to {self.base}/docs/empty?2")
        self.fails("No previous page in history.", "back")

    def test_failed_navigation_keeps_the_page(self):
        with socket.create_server(("127.0.0.1", 0)) as closed:
            port = closed.getsockname()[1]
        self.ok("navigate", url=self.base + "/links")
        for url, reason in ((f"{self.base}/missing?token={cli.SECRET}", "HTTP status 404"),
                            (f"http://127.0.0.1:{port}/?token={cli.SECRET}", "connection failed"),
                            (f"http://user:{cli.SECRET}@127.0.0.1:{port}/", "invalid HTTP or HTTPS URL"),
                            (f"file:///{cli.SECRET}", "invalid HTTP or HTTPS URL"),
                            (self.base + "/deep", "HTML parse failed")):
            with self.subTest(url=url):
                self.fails(reason, "navigate", url=url)
        self.assertIn("Title: Links", self.ok("snapshot"))
        self.fails("No previous page in history.", "back")
        self.assertEqual(self.client.finish(), (0, b"", b""))

    def test_private_network_denied_before_connecting(self):
        client = self.start()
        before = self.server.connections
        for host in ("127.0.0.1", "localhost", "[::ffff:127.0.0.1]"):
            with self.subTest(host=host):
                self.fails("private network blocked", "navigate", client=client,
                           url=f"http://{host}:{self.server.server_port}/links")
        self.assertEqual(self.server.connections, before)

    def test_bad_arguments(self):
        self.fails("Missing url parameter", "navigate")
        self.fails("url must be", "navigate", url=7)
        self.fails("waitUntil must be", "navigate", url=self.base + "/links", waitUntil="idle")
        self.ok("navigate", url=self.base + "/links", waitUntil="networkidle0")
        self.ok("close")
        self.ok("navigate", url=self.base + "/links")
        for name, arguments, reason in (("snapshot", {"max_chars": -1}, "max_chars must be"),
                                        ("markdown", {"max_chars": "9"}, "max_chars must be"),
                                        ("links", {"limit": 1.5}, "limit must be"),
                                        ("links", {"internal_only": 1}, "internal_only must be"),
                                        ("search", {}, "Missing query parameter"),
                                        ("search", {"query": ""}, "query must be"),
                                        ("search", {"query": "a", "context_chars": 1001}, "context_chars must be"),
                                        ("count", {}, "Missing selector parameter"),
                                        ("get_attribute", {"selector": "a"}, "Missing attribute parameter"),
                                        ("get_attribute", {"attribute": "id"}, "Missing 'ref' or 'selector' parameter"),
                                        ("get_attribute", {"attribute": "id", "ref": "e1-1", "selector": "a"}, "not both"),
                                        ("extract", {}, "Missing schema object"),
                                        ("extract", {"schema": []}, "schema must be"),
                                        ("extract", {"schema": {"a": 3}}, "schema values must be"),
                                        ("extract", {"schema": {"a": "a", "a[]": "a"}}, "repeats a field"),
                                        ("extract", {"schema": {str(n): "a" for n in range(101)}}, "at most 100"),
                                        ("screenshot", {"width": "9"}, "width must be")):
            with self.subTest(name=name, arguments=arguments):
                self.fails(reason, name, **arguments)

    def test_protocol_errors_do_not_stop_the_server(self):
        self.error(b"garbage", -32700)
        self.error(b'{"jsonrpc":"2.0","id":1,"method":"\xff"}', -32700)
        self.error(b"[" * 100_000, -32700)
        self.error(b"7", -32600)
        self.error(b"[]", -32600)
        self.error(b'{"id":1,"method":"ping"}', -32600)
        self.error(b'{"jsonrpc":"2.0","id":4}', -32600, 4)
        self.error(b'{"jsonrpc":"2.0","id":null,"method":"ping"}', -32600)
        self.error(b'{"jsonrpc":"2.0","id":"a\\"b","method":"nope"}', -32601, 'a"b')
        self.error(b'{"jsonrpc":"2.0","id":5,"method":"tools/call"}', -32602, 5)
        self.error(b'{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"browser_nope"}}', -32602, 6)
        self.error(b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"browser_close","arguments":[]}}',
                   -32602, 7)
        big = 2**64 + 1
        self.assertEqual(self.client.raw(b'{"jsonrpc":"2.0","id":%d,"method":"ping"}\r' % big)["id"], big)

    def test_notifications_and_responses_get_no_reply(self):
        before = len(self.server.paths)
        self.client.send(b'\n{"jsonrpc":"2.0","id":9,"result":{}}\n{"jsonrpc":"2.0","method":"nope"}\n'
                         + json.dumps({"jsonrpc": "2.0", "method": "tools/call", "params": {
                             "name": "browser_navigate", "arguments": {"url": self.base + "/links"}}}).encode() + b"\n")
        self.assertEqual(self.client.request("ping")["result"], {})
        self.assertEqual(len(self.server.paths), before)

    def test_batches(self):
        ping = {"jsonrpc": "2.0", "method": "ping"}
        replies = self.client.raw(json.dumps([{**ping, "id": 1}, ping, 3, {**ping, "id": 2}]).encode())
        self.assertEqual([reply["id"] for reply in replies], [1, None, 2])
        self.error(json.dumps([{**ping, "id": 1}] * 65).encode(), -32600)

    def test_oversized_message_ends_the_session(self):
        def feed():
            try:
                self.client.process.stdin.write(b" " * (1024 * 1024 + 1) + b"\n")
            except BrokenPipeError:
                pass
        writer = threading.Thread(target=feed)
        writer.start()
        self.assertEqual(self.client.receive()["error"]["code"], -32600)
        self.assertEqual(self.client.process.wait(20), 1)
        writer.join()

    def test_client_closing_stdout_is_a_clean_exit(self):
        self.client.process.stdout.close()
        self.client.send(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        self.assertEqual(self.client.process.wait(20), 0)

    def test_pages_load_no_assets_by_default(self):
        self.loads_page_only()


class McpStaticTests(McpCase):
    live = False  # scripts/gate.py runs this on the normal build only.

    def test_page_scripts_need_the_v8_build(self):
        for args in ((), ("--http", "--port", "0")):
            code, out, err = self.start(*args, "--allow-private-network", "--trusted-origin", self.base).finish()
            self.assertEqual((code, out), (2, b""))
            self.assertIn(b"needs the opt-in V8 build", err)


class McpScriptTests(McpCase):
    live = True  # And this on the V8 build only.

    def setUp(self):
        self.trusted = ("--allow-private-network", "--trusted-origin", self.base)

    def test_scripts_run_only_on_the_trusted_origin(self):
        for client in self.clients(*self.trusted):
            title = f'Navigated to {self.base}/script — "Ran"'
            self.assertEqual(self.call("navigate", client=client, url=self.base + "/script"), (False, title))
            self.assertIn("\nran", self.call("snapshot", client=client)[1])
            tools = {tool["name"] for tool in client.request("tools/list")["result"]["tools"]}
            self.assertLessEqual({"browser_click", "browser_evaluate"} | TOOLS, tools)
        for client in self.clients("--allow-private-network", "--trusted-origin", "http://127.0.0.1:1"):
            self.assertIn('"Old"', self.call("navigate", client=client, url=self.base + "/script")[1])
            self.assertIn("static", self.call("snapshot", client=client)[1])

    def test_tools_drive_the_page(self):
        for client in self.clients(*self.trusted):
            call = lambda tool, /, **arguments: self.call(tool, client=client, **arguments)
            value = lambda expression: call("evaluate", expression=expression)
            self.assertFalse(call("navigate", url=self.base + "/store")[0])
            self.assertEqual(call("console_messages"), (False, "[log] ready"))
            ref = call("interactive_elements")[1].split(" ")[0].removeprefix("ref=")
            self.assertEqual(call("fill", ref=ref, value="tea")[0], False)
            self.assertEqual(call("click", selector="#save")[0], False)
            # Reading tools see what the scripts did.
            self.assertEqual(call("count", selector="li"), (False, "1"))
            self.assertEqual(call("extract", schema={"row": "li"}), (False, '{\n  "row": "tea"\n}'))
            self.assertEqual(value("localStorage.getItem('row')"), (False, "tea"))
            # A ref does not survive a switch of tabs, and tabs do not share scripts.
            self.assertFalse(call("tab_new", url=self.base + "/store")[0])
            self.assertTrue(call("fill", ref=ref, value="x")[0])
            self.assertEqual(value("document.querySelectorAll('li').length")[0], False)
            self.assertEqual(call("count", selector="li"), (False, "0"))
            self.assertFalse(call("tab_switch", tab_id="tab-1")[0])
            self.assertEqual(call("count", selector="li"), (False, "1"))

    def test_storage_state_covers_open_pages(self):
        for client in self.clients(*self.trusted):
            call = lambda tool, /, **arguments: self.call(tool, client=client, **arguments)
            value = lambda expression: call("evaluate", expression=expression)
            self.assertFalse(call("navigate", url=self.base + "/store")[0])
            self.assertFalse(value("localStorage.setItem('a', '1'); sessionStorage.setItem('b', '2')")[0])
            self.assertFalse(call("tab_new")[0])
            # The page is in a background tab now.
            state = json.loads(call("storage_state")[1])
            self.assertEqual(state["origins"], [{"origin": self.base, "localStorage": [["a", "1"]], "sessionStorage": [["b", "2"]]}])
            state["origins"][0]["localStorage"] = [["a", "9"]]
            self.assertFalse(call("set_storage_state", state=state)[0])
            self.assertEqual(call("tab_list")[1].split("\n")[1], '* tab-2  about:blank  ""')
            self.assertFalse(call("tab_switch", tab_id="tab-1")[0])
            self.assertEqual(value("localStorage.getItem('a')"), (False, "9"))
            self.assertFalse(call("close")[0])
            self.assertFalse(call("navigate", url=self.base + "/store")[0])
            self.assertEqual(value("localStorage.getItem('a')"), (False, "9"))

    def test_trusted_pages_load_stylesheets_and_images(self):
        for client in self.clients(*self.trusted):
            self.server.paths.clear()
            self.assertFalse(self.call("navigate", client=client, url=self.base + "/assets")[0])
            wanted = ["/assets", "/assets/b.css", "/assets/a.css", "/assets/cookie.png", "/assets/gone.png", "/assets/moved.png", "/assets/z.png"]
            self.assertEqual(self.server.paths, wanted)
            self.assertEqual(self.server.sent, "sid=1")
            rows = self.call("network_requests", client=client)[1].splitlines()
            self.assertEqual([row.split(" (")[0].replace(self.base, "") for row in rows],
                             [f"[{ {'/assets/gone.png': 404, '/assets/moved.png': 302}.get(path, 200)}] GET {path}" for path in wanted])
            self.assertTrue(rows[1].endswith("(2B)") and rows[2].endswith("(16B)") and rows[6].endswith("(3B)"), rows)
            # One page starts a limited number of them.
            self.server.paths.clear()
            self.assertFalse(self.call("navigate", client=client, url=self.base + "/crowd")[0])
            self.assertEqual(len(self.server.paths), 33)

    def test_hanging_assets_share_one_deadline(self):
        client = self.clients(*self.trusted)[0]
        began = time.monotonic()
        self.assertFalse(self.call("navigate", client=client, url=self.base + "/hang")[0])
        self.assertLess(time.monotonic() - began, 15)
        self.assertEqual(len(self.call("network_requests", client=client)[1].splitlines()), 1)

    def test_pages_of_other_origins_load_no_assets(self):
        self.loads_page_only("--trusted-origin", "http://127.0.0.1:1")

    def test_storage_state_keeps_refs(self):
        for client in self.clients(*self.trusted):
            call = lambda tool, /, **arguments: self.call(tool, client=client, **arguments)
            # Two tabs with different elements. The refs belong to the second.
            self.assertFalse(call("navigate", url=self.base + "/script")[0])
            self.assertFalse(call("tab_new", url=self.base + "/store")[0])
            refs = [line.split(" ")[0].removeprefix("ref=") for line in call("interactive_elements")[1].splitlines()]
            state = json.loads(call("storage_state")[1])
            self.assertFalse(call("fill", ref=refs[0], value="tea")[0])
            self.assertFalse(call("set_storage_state", state=state)[0])
            self.assertFalse(call("click", ref=refs[1])[0])
            self.assertEqual(call("extract", schema={"row": "li"}), (False, '{\n  "row": "tea"\n}'))

    def test_closed_pages_free_their_scripts(self):
        """The engine allows 64 open pages, so more than that must fit one after another."""
        page = self.base + "/script"
        for client in self.clients(*self.trusted):
            for step in range(70):
                self.assertFalse(self.call("navigate", client=client, url=page)[0], step)
            for step in range(70):
                self.assertFalse(self.call("tab_new", client=client, url=page)[0], step)
                self.assertFalse(self.call("tab_close", client=client)[0], step)
        server = self.serve(*self.trusted)
        for step in range(70):
            client = HttpClient(server)
            self.assertFalse(self.call("navigate", client=client, url=page)[0], step)
            self.assertEqual(server.send(session=client.session, method="DELETE")[0], 204)


def main():
    if not os.access(cli.BINARY, os.X_OK):
        sys.exit(f"not an executable: {cli.BINARY}")
    cases = (McpTests, McpScriptTests if "--live" in sys.argv else McpStaticTests)
    suite = unittest.TestSuite(map(unittest.defaultTestLoader.loadTestsFromTestCase, cases))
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
