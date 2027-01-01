#!/usr/bin/env python3
"""CDP and WebDriver integration tests against loopback fixtures. Set CLI_BIN to test another build.

A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import base64
import http.client
import json
import os
import pathlib
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import gate
BINARY = pathlib.Path(os.environ.get("CLI_BIN") or ROOT / "ichor").resolve()
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
DATA_URL = "data:text/html,<title>Ichor</title><h1>Ready</h1>"
LARGE_ROWS = 40_000
SLOW_SELECTOR = ",".join(["ul li:nth-child(n)"] * 80)  # Takes tens of milliseconds on the large page.
PAGES = {
    "/large": "<!DOCTYPE html><title>Large</title><ul>" + "<li>row</li>" * LARGE_ROWS + "</ul>",
    "/one": '<!DOCTYPE html><html><head><title>One &amp; 1</title></head><body><h1 id="top" class="a b">First</h1>'
            '<p>Some <b>bold</b> text</p><a href="/two">Go two</a><input disabled value="v"><script>document.title = "ran"</script></body></html>',
    "/paint": '<body style="margin:0;background:#00ff00"><div style="width:50px;height:40px;background:#ff0000"></div></body>',
    "/two": "<title>Two</title><p id=only>Second",
    "/app/start": "<script>window.initial = document.cookie; document.cookie='local=a=b';"
                  "document.cookie='wide=2; Path=/'; window.saved = document.cookie</script>",
    "/boxes": "<style>body{margin:0}</style><title>Boxes</title><div id=a style='margin:10px 20px;padding:5px;border:2px solid;width:100px;height:30px'></div>"
              "<h2 id=h>Plans</h2><form><label for=who>Name</label><input id=who required value=Ann><input type=hidden id=token value=x></form>"
              "<p id=gone hidden>secret</p><div id=tall style='height:2000px'></div>",
    "/long-scroll": '<!doctype html><body style="margin:0">' + '<div style="height:20px"></div>' * 1000
                    + '<div id="tail" style="margin-left:900px;width:100px;height:100px;background:#ff0000"></div></body>',
    "/scroll": '<!doctype html><html><body style="margin:0"><div id="start" style="height:40px"></div><div style="height:1460px"></div>'
               '<div id="box" style="height:40px;width:70px"></div><div id="hide" style="display:none">hidden</div>'
               '<div id="end" style="height:1000px"></div></body></html>',
    "/scripted": "<title>Scripted</title><p id=n class='a b'>text</p><input id=box><button id=go>Go</button><noscript><b>no</b></noscript><i id=last></i>"
                 "<script>globalThis.seen = []; const get = (id) => document.getElementById(id);"
                 "get('box').addEventListener('focus', () => seen.push('focus'));"
                 "class Shape { constructor() { this.size = 3; } get area() { return this.size ** 2; } } globalThis.shape = new Shape();</script>",
    "/loads": "<title>Loads</title><script src=/lib.js></script>",
    "/lib.js": "globalThis.lib = 1;",
}


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("User-Agent"), self.headers.get("Cookie"), self.headers.get("X-Test")))
        if self.path == "/cookie":
            self.send_response(200)
            self.send_header("Set-Cookie", "server=1; Path=/; HttpOnly")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if self.path == "/timeout":
            # The client disconnects before cleanup releases this handler.
            self.server.release.wait(10)
            return
        if self.path == "/slow":
            self.server.release.wait(10)
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/two")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        page = PAGES.get("/two" if self.path == "/slow" else self.path)
        body = (page or "missing").encode()
        self.send_response(200 if page else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def decode_png(data):
    """Return width, height and an (r, g, b) reader. Every chunk checksum and every row is checked."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("not a PNG")
    at, chunks = 8, []
    while at < len(data):
        size, = struct.unpack(">I", data[at:at + 4])
        kind, body = data[at + 4:at + 8], data[at + 8:at + 8 + size]
        if struct.unpack(">I", data[at + 8 + size:at + 12 + size])[0] != zlib.crc32(kind + body):
            raise AssertionError(f"bad checksum in {kind}")
        chunks.append((kind, body))
        at += 12 + size
    if chunks[0][0] != b"IHDR" or chunks[-1] != (b"IEND", b""):
        raise AssertionError([kind for kind, _ in chunks])
    width, height, depth, color, *rest = struct.unpack(">IIBBBBB", chunks[0][1])
    if depth != 8 or color not in (2, 6) or rest != [0, 0, 0]:
        raise AssertionError(f"unexpected PNG layout {depth, color, rest}")
    step = 3 if color == 2 else 4
    stride = width * step
    raw = zlib.decompress(b"".join(body for kind, body in chunks if kind == b"IDAT"))
    if len(raw) != height * (stride + 1):
        raise AssertionError("wrong pixel data size")
    rows, above = [], bytes(stride)
    for y in range(height):
        mode, row = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if mode > 4:
            raise AssertionError(f"bad filter {mode}")
        for i in range(stride if mode else 0):
            left, up, corner = (row[i - step], above[i], above[i - step]) if i >= step else (0, above[i], 0)
            guess = left + up - corner
            row[i] = row[i] + (0, left, up, (left + up) // 2,
                               min((left, up, corner), key=lambda value: abs(guess - value)))[mode] & 255
        rows.append(row)
        above = row
    return width, height, lambda x, y: tuple(rows[y][x * step:x * step + 3])


class Running:
    """One server process on a free port. The port comes from its first line of output."""

    def __init__(self, *args):
        self.process = subprocess.Popen([BINARY, *args, "--port", "0"], stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True)
        watchdog = threading.Timer(15, self.process.kill)
        watchdog.start()
        self.line = self.process.stderr.readline()
        watchdog.cancel()
        found = re.search(r"//127\.0\.0\.1:(\d+)", self.line)
        if not found:
            self.stop()
            raise AssertionError(f"no listening line: {self.line!r}")
        self.port = int(found[1])

    def stop(self):
        self.process.kill()
        self.process.wait()
        self.process.stderr.close()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            connection.request(method, path, body, headers or {})
            reply = connection.getresponse()
            return reply.status, reply.read()
        finally:
            connection.close()

    def json(self, method, path, body=None):
        status, raw = self.request(method, path, None if body is None else json.dumps(body))
        return status, json.loads(raw)


def encode(opcode, payload, fin=True, mask=True):
    size = len(payload)
    flag = 0x80 if mask else 0
    head = bytes([(0x80 if fin else 0) | opcode])
    if size < 126:
        head += bytes([flag | size])
    elif size < 65536:
        head += bytes([flag | 126]) + struct.pack(">H", size)
    else:
        head += bytes([flag | 127]) + struct.pack(">Q", size)
    if not mask:
        return head + payload
    key = b"\x01\x02\x03\x04"
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


class Socket:
    """A minimal WebSocket client, so the tests need no packages."""

    def __init__(self, port, path):
        self.raw = socket.create_connection(("127.0.0.1", port), timeout=15)
        self.file = self.raw.makefile("rb")
        key = base64.b64encode(b"0123456789abcdef").decode()
        self.raw.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            line = self.file.readline()
            if not line:
                break
            head += line
        self.head = head.decode()
        self.number = 0
        self.events = []

    def close(self):
        self.file.close()
        self.raw.close()

    def frame(self):
        first, second = self.file.read(2)
        size = second & 127
        if size == 126:
            size = struct.unpack(">H", self.file.read(2))[0]
        elif size == 127:
            size = struct.unpack(">Q", self.file.read(8))[0]
        return first & 15, self.file.read(size)

    def receive(self):
        opcode, payload = self.frame()
        if opcode != 1:
            raise AssertionError(f"unexpected frame {opcode}: {payload!r}")
        return json.loads(payload)

    def call(self, method, params=None, session=None):
        """Return the whole reply. Events that arrive first are kept in order."""
        self.number += 1
        message = {"id": self.number, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        self.raw.sendall(encode(1, json.dumps(message).encode()))
        while True:
            reply = self.receive()
            if reply.get("id") == self.number:
                return reply
            self.events.append(reply)

    def ok(self, method, params=None, session=None):
        reply = self.call(method, params, session)
        if "result" not in reply:
            raise AssertionError(f"{method}: {reply}")
        return reply["result"]

    def until(self, method, test=lambda params: True):
        """The first event that fits, dropping those before it."""
        while True:
            event = self.events.pop(0) if self.events else self.receive()
            if event.get("method") == method and test(event["params"]):
                return event


class ServerCase(unittest.TestCase):
    args = ()

    @classmethod
    def setUpClass(cls):
        cls.site = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        cls.site.daemon_threads = True
        cls.site.release, cls.site.seen = threading.Event(), []
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.site.server_port}"
        cls.addClassCleanup(cls.site.server_close)
        cls.addClassCleanup(cls.site.shutdown)
        cls.server = Running(*(arg.replace("SITE", cls.base) for arg in cls.args))
        cls.addClassCleanup(cls.server.stop)


class CdpCase(ServerCase):
    """What the CDP test classes share."""

    def connect(self, path=None):
        client = Socket(self.server.port, path or "/devtools/browser")
        self.addCleanup(client.close)
        self.assertIn(" 101 ", client.head.splitlines()[0])
        return client

    def page(self, url="about:blank"):
        """A browser connection with a session attached to a new page."""
        client = self.connect()
        target = client.ok("Target.createTarget", {"url": url})["targetId"]
        self.addCleanup(self.server.request, "GET", f"/json/close/{target}")
        session = client.ok("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        client.events.clear()
        return client, target, session

    def node(self, client, session, selector):
        root = client.ok("DOM.getDocument", session=session)["root"]["nodeId"]
        return client.ok("DOM.querySelector", {"nodeId": root, "selector": selector}, session)["nodeId"]

    def fails(self, client, method, params, session, code=None):
        error = client.call(method, params, session).get("error")
        self.assertIsNotNone(error, (method, params))
        if code:
            self.assertEqual(error["code"], code, (method, params, error))
        return error["message"]


class CdpServerTests(CdpCase):
    args = ("serve", "--allow-private-network")

    def test_discovery(self):
        status, version = self.server.json("GET", "/json/version")
        self.assertEqual((status, version["Protocol-Version"]), (200, "1.3"))
        self.assertRegex(version["webSocketDebuggerUrl"], rf"^ws://127\.0\.0\.1:{self.server.port}/devtools/browser/[0-9A-F]{{32}}$")
        self.assertIn(version["webSocketDebuggerUrl"], self.server.line)
        status, made = self.server.json("PUT", f"/json/new?{self.base}/one")
        self.assertEqual((status, made["title"], made["url"], made["type"]), (200, "One & 1", self.base + "/one", "page"))
        self.assertIn(made, self.server.json("GET", "/json/list")[1])
        self.assertIn(made, self.server.json("GET", "/json")[1])
        client = self.connect(made["webSocketDebuggerUrl"].partition(str(self.server.port))[2])
        self.assertEqual(client.ok("Page.getFrameTree")["frameTree"]["frame"]["url"], self.base + "/one")
        self.assertEqual(self.server.request("GET", f"/json/close/{made['id']}")[0], 200)
        self.assertEqual(self.server.request("GET", f"/json/close/{made['id']}")[0], 404)
        self.assertEqual(self.server.request("GET", "/json/new")[0], 405)
        self.assertEqual(self.server.request("GET", "/nothing")[0], 404)

    def test_foreign_hosts_and_origins_are_refused(self):
        port = self.server.port
        for host in ("localhost", f"localhost:{port}", "127.0.0.1", f"[::1]:{port}"):
            self.assertEqual(self.server.request("GET", "/json/version", headers={"Host": host})[0], 200, host)
        for headers in ({"Host": "evil.test"}, {"Host": f"localhost.evil.test:{port}"}, {"Host": "0.0.0.0"},
                        {"Origin": "https://evil.test"}, {"Origin": "null"}, {"Origin": f"http://127.0.0.1:{port}"}):
            for path in ("/json/version", "/devtools/browser"):
                with self.subTest(headers=headers, path=path):
                    self.assertEqual(self.server.request("GET", path, headers=headers)[0], 403)

    def test_only_loopback_is_bound(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("192.0.2.1", 9))  # Picks a local address and sends nothing.
            address = probe.getsockname()[0]
        except OSError:
            address = "127.0.0.1"
        finally:
            probe.close()
        if not address.startswith("127."):
            with self.assertRaises(OSError):
                socket.create_connection((address, self.server.port), timeout=2).close()

    def test_navigation_events_and_document(self):
        client, target, session = self.page()
        for method in ("Page.enable", "Runtime.enable", "Network.enable"):
            client.ok(method, session=session)
        client.ok("Page.setLifecycleEventsEnabled", {"enabled": True}, session)
        client.events.clear()
        done = client.ok("Page.navigate", {"url": self.base + "/redirect"}, session)
        self.assertEqual(done["frameId"], target)
        self.assertNotIn("errorText", done)
        seen = []
        while not seen or seen[-1]["method"] != "Page.frameStoppedLoading":
            seen.append(client.receive())
        self.assertEqual({event["sessionId"] for event in seen}, {session})
        names = [event["method"] for event in seen]
        order = ["Network.requestWillBeSent", "Network.responseReceived", "Page.frameStartedLoading", "Page.frameNavigated",
                 "Runtime.executionContextCreated", "Page.domContentEventFired", "Page.loadEventFired", "Page.frameStoppedLoading"]
        self.assertEqual([name for name in names if name in order], order)
        frame = next(e for e in seen if e["method"] == "Page.frameNavigated")["params"]["frame"]
        self.assertEqual((frame["id"], frame["url"], frame["loaderId"]), (target, self.base + "/two", done["loaderId"]))
        response = next(e for e in seen if e["method"] == "Network.responseReceived")["params"]
        self.assertEqual((response["response"]["status"], response["requestId"]), (200, done["loaderId"]))
        marks = [e["params"]["name"] for e in seen if e["method"] == "Page.lifecycleEvent"]
        self.assertEqual(marks, ["init", "commit", "DOMContentLoaded", "load", "networkAlmostIdle", "networkIdle"])
        info = client.ok("Target.getTargetInfo", {"targetId": target})["targetInfo"]
        self.assertEqual((info["title"], info["url"], info["attached"]), ("Two", self.base + "/two", True))

    def test_document_commands(self):
        client, _, session = self.page(self.base + "/one")
        root = client.ok("DOM.getDocument", {"depth": -1}, session)["root"]
        self.assertEqual((root["nodeName"], root["documentURL"]), ("#document", self.base + "/one"))
        html = root["children"][0]
        self.assertEqual([child["localName"] for child in html["children"]], ["head", "body"])
        title = html["children"][0]["children"][0]
        self.assertEqual((title["localName"], title["children"][0]["nodeValue"]), ("title", "One & 1"))
        node = client.ok("DOM.querySelector", {"nodeId": root["nodeId"], "selector": "body > h1.a#top"}, session)["nodeId"]
        self.assertEqual(client.ok("DOM.getOuterHTML", {"nodeId": node}, session)["outerHTML"], '<h1 id="top" class="a b">First</h1>')
        self.assertEqual(client.ok("DOM.getAttributes", {"nodeId": node}, session)["attributes"], ["id", "top", "class", "a b"])
        self.assertEqual(client.ok("DOM.describeNode", {"backendNodeId": node, "depth": 1}, session)["node"]["children"][0]["nodeValue"], "First")
        self.assertEqual(client.ok("DOM.querySelector", {"nodeId": node, "selector": "b"}, session)["nodeId"], 0)
        self.assertEqual(len(client.ok("DOM.querySelectorAll", {"nodeId": root["nodeId"], "selector": "b, a, p"}, session)["nodeIds"]), 3)
        self.assertIn("error", client.call("DOM.querySelector", {"nodeId": root["nodeId"], "selector": "p["}, session))
        client.ok("Page.navigate", {"url": self.base + "/two"}, session)
        self.assertIn("error", client.call("DOM.getOuterHTML", {"nodeId": node}, session))

    def test_data_url_navigation(self):
        client, target, session = self.page()
        done = client.ok("Page.navigate", {"url": DATA_URL}, session)
        self.assertNotIn("errorText", done)
        info = client.ok("Target.getTargetInfo", {"targetId": target})["targetInfo"]
        self.assertEqual((info["title"], info["url"]), ("Ichor", DATA_URL))
        root = client.ok("DOM.getDocument", session=session)["root"]["nodeId"]
        node = client.ok("DOM.querySelector", {"nodeId": root, "selector": "h1"}, session)["nodeId"]
        self.assertEqual(client.ok("DOM.getOuterHTML", {"nodeId": node}, session)["outerHTML"], "<h1>Ready</h1>")
        encoded = "data:text/html;base64," + base64.b64encode("<title>Café</title>".encode()).decode()
        client.ok("Page.navigate", {"url": encoded.replace("text/html", "text/html;charset=utf-8")}, session)
        self.assertEqual(client.ok("Target.getTargetInfo", {"targetId": target})["targetInfo"]["title"], "Café")
        for bad in ("data:text/html", "data:text/html;base64,***", "data:image/png;base64,AAAA"):
            self.assertIn("errorText", client.ok("Page.navigate", {"url": bad}, session), bad)

    def test_capture_screenshot(self):
        client, _, session = self.page(self.base + "/paint")

        def capture(**params):
            data = client.ok("Page.captureScreenshot", params, session)["data"]
            return decode_png(base64.b64decode(data, validate=True))

        for size in ((320, 200), (200, 320)):
            client.ok("Emulation.setDeviceMetricsOverride", {"width": size[0], "height": size[1], "deviceScaleFactor": 1, "mobile": False}, session)
            for params in ({}, {"format": "png", "clip": {"x": 0, "y": 0, "width": size[0], "height": size[1], "scale": 1}}):
                with self.subTest(size=size, params=params):
                    width, height, pixel = capture(**params)
                    self.assertEqual((width, height), size)
                    self.assertEqual([pixel(0, 0), pixel(49, 39), pixel(50, 39), pixel(49, 40), pixel(width - 1, height - 1)],
                                     [(255, 0, 0), (255, 0, 0), (0, 255, 0), (0, 255, 0), (0, 255, 0)])
        for params in ({"format": "jpeg"}, {"format": "webp"}, {"format": 1}, {"captureBeyondViewport": True},
                       {"clip": {"x": 1, "y": 0, "width": 200, "height": 320, "scale": 1}}, {"clip": {"x": 0, "y": 0, "width": 10, "height": 10, "scale": 1}}):
            with self.subTest(params=params):
                self.assertEqual(client.call("Page.captureScreenshot", params, session)["error"]["code"], -32602)
        for bad in ({"width": 16385, "height": 1}, {"width": 5000, "height": 5000}, {"width": -1, "height": 10}, {"width": 1 << 63, "height": 2},
                    {"width": 100}, {"width": 100, "height": 100, "deviceScaleFactor": 2}):
            with self.subTest(bad=bad):
                self.assertEqual(client.call("Emulation.setDeviceMetricsOverride", bad, session)["error"]["code"], -32602)
        self.assertEqual(capture()[:2], (200, 320))
        client.ok("Emulation.clearDeviceMetricsOverride", session=session)
        self.assertEqual(capture()[:2], (1280, 720))

    def test_screenshots_at_once_all_finish(self):
        clients = [self.page(self.base + "/paint") for _ in range(8)]
        for client, _, session in clients:
            client.raw.sendall(encode(1, json.dumps({"id": 700, "method": "Page.captureScreenshot", "sessionId": session}).encode()))
        for client, _, _ in clients:
            data = base64.b64decode(client.receive()["result"]["data"], validate=True)
            self.assertEqual(struct.unpack(">II", data[16:24]), (1280, 720))

    def test_failed_navigation_keeps_the_page(self):
        client, target, session = self.page(self.base + "/one")
        for url in (self.base + "/missing", "file:///etc/hosts", "javascript:alert(1)", "chrome://version", "nonsense"):
            with self.subTest(url=url):
                self.assertTrue(client.ok("Page.navigate", {"url": url}, session)["errorText"])
        self.assertEqual(client.ok("Target.getTargetInfo", {"targetId": target})["targetInfo"]["title"], "One & 1")

    def test_history(self):
        client, _, session = self.page(self.base + "/one")
        client.ok("Page.navigate", {"url": self.base + "/two"}, session)
        history = client.ok("Page.getNavigationHistory", session=session)
        self.assertEqual((history["currentIndex"], [e["title"] for e in history["entries"]]), (1, ["One & 1", "Two"]))
        client.ok("Page.navigateToHistoryEntry", {"entryId": history["entries"][0]["id"]}, session)
        self.assertEqual(client.ok("Page.getNavigationHistory", session=session)["currentIndex"], 0)
        client.ok("Page.reload", session=session)
        self.assertEqual(client.ok("Page.getFrameTree", session=session)["frameTree"]["frame"]["url"], self.base + "/one")
        client.ok("Page.navigate", {"url": self.base + "/redirect"}, session)
        self.assertEqual(len(client.ok("Page.getNavigationHistory", session=session)["entries"]), 2)

    def test_scripts_and_unknown_commands_are_errors(self):
        client, _, session = self.page(self.base + "/one")
        self.assertEqual(client.ok("Runtime.evaluate", {"expression": "document.title"}, session)["result"], {"type": "string", "value": "One & 1"})
        for expression in ("1 + 1", "document.title = 'x'", "fetch('/')"):
            self.assertIn("JavaScript", client.call("Runtime.evaluate", {"expression": expression}, session)["error"]["message"])
        self.assertIn("JavaScript", client.call("Page.addScriptToEvaluateOnNewDocument", {"source": "alert(1)"}, session)["error"]["message"])
        for method in ("Runtime.addBinding", "Runtime.removeBinding"):
            self.assertIn("JavaScript", self.fails(client, method, {"name": "tell"}, session, -32000))
        for method in ("Input.dispatchTouchEvent", "Input.dispatchMouseEvent", "Input.dispatchKeyEvent", "Runtime.getHeapUsage", "Nope.nope"):
            self.assertEqual(client.call(method, session=session)["error"]["code"], -32601, method)
        for method in ("Page.navigate", "Browser.close"):  # The first needs a page session.
            self.assertEqual(client.call(method)["error"]["code"], -32601, method)
        self.assertEqual(client.call("Page.enable", session="missing")["error"]["code"], -32001)

    def test_protocol_matches_dispatch(self):
        status, protocol = self.server.json("GET", "/json/protocol")
        self.assertEqual((status, protocol["version"]), (200, {"major": "1", "minor": "3"}))
        names = [f"{domain['domain']}.{command['name']}" for domain in protocol["domains"] for command in domain["commands"]]
        self.assertGreater(len(names), 130)
        # Include match arms and method guards, but not event names or the discovery table.
        command = r'"([A-Z]\w*\.\w+)"'
        choices = rf'{command}(?:\s*\|\s*{command})*'
        dispatch = re.compile(rf'\bmethod\s+(?:is|==)\s+{choices}|{choices}\s*=>')
        handlers = set()
        for path in ROOT.glob("cdp*.blood"):
            for match in dispatch.finditer(gate.production(path.read_text())):
                handlers.update(re.findall(command, match[0]))
        self.assertCountEqual(names, handlers)

        client, _, session = self.page(self.base + "/one")
        needs_scripts = {"Input.dispatchKeyEvent", "Input.dispatchMouseEvent", "Input.dispatchTouchEvent", "Input.insertText"}
        for name in sorted(names, key=lambda name: name == "Page.close"):
            with self.subTest(name=name):
                reply = client.call(name, session=session)
                self.assertEqual(reply.get("error", {}).get("code") == -32601, name in needs_scripts, reply)
                if name == "Fetch.enable":  # Later loads would wait for a decision.
                    client.ok("Fetch.disable", session=session)

    def test_object_handles(self):
        client, _, session = self.page(self.base + "/one")
        node = self.node(client, session, "h1")
        made = client.ok("DOM.resolveNode", {"nodeId": node, "objectGroup": "g"}, session)["object"]
        self.assertEqual((made["type"], made["subtype"], made["className"], made["description"]), ("object", "node", "HTMLHeadingElement", "h1#top.a.b"))
        handle = {"objectId": made["objectId"]}
        self.assertEqual(client.ok("DOM.requestNode", handle, session)["nodeId"], node)
        self.assertEqual(client.ok("DOM.describeNode", handle, session)["node"]["backendNodeId"], node)
        rows = {row["name"]: row["value"].get("value") for row in client.ok("Runtime.getProperties", handle, session)["result"]}
        self.assertEqual((rows["nodeName"], rows["id"], rows["textContent"], rows["nodeType"]), ("H1", "top", "First", 1))
        self.assertEqual(client.ok("Runtime.getProperties", {**handle, "ownProperties": True}, session)["result"], [])
        kept = client.ok("DOM.resolveNode", {"nodeId": node}, session)["object"]["objectId"]
        client.ok("Runtime.releaseObjectGroup", {"objectGroup": "g"}, session)
        self.assertIn("object", self.fails(client, "DOM.describeNode", handle, session))
        client.ok("DOM.describeNode", {"objectId": kept}, session)
        client.ok("Runtime.releaseObject", {"objectId": kept}, session)
        self.fails(client, "DOM.describeNode", {"objectId": kept}, session)
        other = client.ok("DOM.resolveNode", {"nodeId": node}, session)["object"]["objectId"]
        client.ok("Page.reload", session=session)
        self.fails(client, "DOM.describeNode", {"objectId": other}, session)

    def test_edits_change_markup_and_keep_node_ids(self):
        client, _, session = self.page(self.base + "/one")
        top, link = self.node(client, session, "h1"), self.node(client, session, "a")
        client.events.clear()
        client.ok("DOM.setAttributeValue", {"nodeId": top, "name": "title", "value": 'a"<b'}, session)
        self.assertEqual(client.until("DOM.attributeModified")["params"], {"nodeId": top, "name": "title", "value": 'a"<b'})
        self.assertEqual(client.ok("DOM.getAttributes", {"nodeId": top}, session)["attributes"][-2:], ["title", 'a"<b'])
        self.assertEqual(client.ok("DOM.getOuterHTML", {"nodeId": link}, session)["outerHTML"], '<a href="/two">Go two</a>')
        for name in ("", "a b", "a=b", "x>"):
            self.fails(client, "DOM.setAttributeValue", {"nodeId": top, "name": name, "value": ""}, session, -32602)
        client.ok("DOM.focus", {"nodeId": link}, session)
        focused = [n for n in client.ok("Accessibility.getFullAXTree", session=session)["nodes"] if any(p["name"] == "focused" for p in n["properties"])]
        self.assertEqual([n["backendDOMNodeId"] for n in focused], [link])
        self.assertIn("focusable", self.fails(client, "DOM.focus", {"nodeId": top}, session))
        client.ok("DOM.removeNode", {"nodeId": top}, session)
        client.until("DOM.documentUpdated")
        self.assertEqual(self.node(client, session, "h1"), 0)
        self.fails(client, "DOM.getAttributes", {"nodeId": link}, session)
        self.assertTrue(self.node(client, session, "a"))

    def test_search(self):
        client, _, session = self.page(self.base + "/one")
        for query, names in (("bold", ["#text"]), ("h1", ["H1"]), ("first", ["#text"]), ("top", ["H1"]), ("/two", None), ("body > a", ["A"]), ("absent", [])):
            with self.subTest(query=query):
                if names is None:
                    self.fails(client, "DOM.performSearch", {"query": query}, session, -32602)
                    continue
                found = client.ok("DOM.performSearch", {"query": query}, session)
                self.assertEqual(found["resultCount"], len(names))
                if names:
                    ids = client.ok("DOM.getSearchResults", {"searchId": found["searchId"], "fromIndex": 0, "toIndex": len(names)}, session)["nodeIds"]
                    self.assertEqual([client.ok("DOM.describeNode", {"nodeId": i}, session)["node"]["nodeName"] for i in ids], names)
                client.ok("DOM.discardSearchResults", {"searchId": found["searchId"]}, session)
                self.fails(client, "DOM.getSearchResults", {"searchId": found["searchId"], "fromIndex": 0, "toIndex": 1}, session)

    def test_scroll_to_last_box(self):
        client, _, session = self.page(self.base + "/long-scroll")
        client.ok("Emulation.setDeviceMetricsOverride", {"width": 500, "height": 400}, session)
        tail = {"nodeId": self.node(client, session, "#tail")}
        self.assertEqual(client.ok("DOM.getContentQuads", tail, session)["quads"][0][:2], [900, 20000])
        client.ok("DOM.scrollIntoViewIfNeeded", tail, session)
        viewport = client.ok("Page.getLayoutMetrics", session=session)["layoutViewport"]
        self.assertEqual((viewport["pageX"], viewport["pageY"]), (500, 19700))
        snapshot = client.ok("DOMSnapshot.captureSnapshot", {"computedStyles": []}, session)["documents"][0]
        self.assertEqual((snapshot["scrollOffsetX"], snapshot["scrollOffsetY"]), (500, 19700))
        self.assertEqual(client.ok("DOM.getContentQuads", tail, session)["quads"][0][:2], [400, 300])
        self.assertEqual(client.ok("DOM.getNodeForLocation", {"x": 450, "y": 350}, session)["nodeId"], tail["nodeId"])
        client.ok("Page.startScreencast", {"format": "png"}, session)
        frame = client.until("Page.screencastFrame")["params"]
        self.assertEqual((frame["metadata"]["scrollOffsetX"], frame["metadata"]["scrollOffsetY"]), (500, 19700))
        self.assertEqual(decode_png(base64.b64decode(frame["data"]))[2](450, 350), (255, 0, 0))
        client.ok("Emulation.setDeviceMetricsOverride", {"width": 1000, "height": 600}, session)
        self.assertEqual(client.ok("DOM.getContentQuads", tail, session)["quads"][0][:2], [900, 500])

    def test_geometry(self):
        client, target, session = self.page(self.base + "/boxes")
        client.ok("Emulation.setDeviceMetricsOverride", {"width": 400, "height": 300, "deviceScaleFactor": 1, "mobile": False}, session)
        node = {"nodeId": self.node(client, session, "#a")}
        model = client.ok("DOM.getBoxModel", node, session)["model"]
        self.assertEqual((model["border"], model["width"], model["height"]), ([20, 10, 134, 10, 134, 54, 20, 54], 114, 44))
        self.assertEqual((model["padding"][:2], model["content"], model["margin"]), ([22, 12], [27, 17, 127, 17, 127, 47, 27, 47], [0, 0, 154, 0, 154, 64, 0, 64]))
        self.assertEqual(client.ok("DOM.getContentQuads", node, session)["quads"], [model["border"]])
        client.ok("DOM.scrollIntoViewIfNeeded", node, session)
        self.assertEqual(client.ok("DOM.getNodeForLocation", {"x": 60, "y": 30}, session), {"backendNodeId": node["nodeId"], "nodeId": node["nodeId"], "frameId": target})
        self.fails(client, "DOM.getNodeForLocation", {"x": 500, "y": 30}, session)
        hidden = {"nodeId": self.node(client, session, "#gone")}
        for method in ("DOM.getBoxModel", "DOM.getContentQuads", "DOM.scrollIntoViewIfNeeded"):
            self.fails(client, method, hidden, session, -32000)
        metrics = client.ok("Page.getLayoutMetrics", session=session)
        self.assertEqual((metrics["cssLayoutViewport"]["clientWidth"], metrics["cssLayoutViewport"]["clientHeight"]), (400, 300))
        self.assertGreater(metrics["cssContentSize"]["height"], 2000)

    def test_accessibility_snapshot_and_markdown(self):
        client, target, session = self.page(self.base + "/boxes")
        nodes = client.ok("Accessibility.getFullAXTree", session=session)["nodes"]
        self.assertEqual((nodes[0]["role"]["value"], nodes[0]["name"]["value"]), ("RootWebArea", "Boxes"))
        rows = {(n["role"]["value"], n.get("name", {}).get("value")) for n in nodes}
        self.assertIn("form", [n["role"]["value"] for n in nodes])
        self.assertTrue({("heading", "Plans"), ("textbox", "Name"), ("StaticText", "Plans")} <= rows, rows)
        self.assertNotIn("secret", json.dumps(nodes))
        by_id = {n["nodeId"]: n for n in nodes}
        for n in nodes:
            for child in n["childIds"]:
                self.assertEqual(by_id[child]["parentId"], n["nodeId"])
        shot = client.ok("DOMSnapshot.captureSnapshot", {"computedStyles": []}, session)
        page, strings = shot["documents"][0], shot["strings"]
        self.assertEqual((strings[page["title"]], strings[page["frameId"]]), ("Boxes", target))
        names = [strings[i] for i in page["nodes"]["nodeName"]]
        at = names.index("H2")
        self.assertEqual(names[page["nodes"]["parentIndex"][at]], "BODY")
        self.assertIn(at, page["layout"]["nodeIndex"])
        self.assertEqual(len({len(column) for column in page["nodes"].values()}), 1)
        self.fails(client, "DOMSnapshot.captureSnapshot", {"computedStyles": ["color"]}, session, -32602)
        self.assertIn("## Plans", client.ok("LP.getMarkdown", session=session)["markdown"])

    def test_pdf_and_streams(self):
        client, _, session = self.page(self.base + "/one")
        whole = base64.b64decode(client.ok("Page.printToPDF", {"landscape": True}, session)["data"], validate=True)
        self.assertTrue(whole.startswith(b"%PDF-"))
        stream = client.ok("Page.printToPDF", {"landscape": True, "transferMode": "ReturnAsStream"}, session)["stream"]
        got, done = b"", False
        while not done:
            part = client.ok("IO.read", {"handle": stream, "size": 1000}, session)
            got, done = got + base64.b64decode(part["data"]), part["eof"]
        self.assertEqual(got, whole)
        client.ok("IO.close", {"handle": stream}, session)
        self.fails(client, "IO.read", {"handle": stream}, session)
        self.fails(client, "Page.printToPDF", {"scale": 50}, session)

    def test_cookies_belong_to_one_context(self):
        client = self.connect()
        tabs = []
        for _ in range(2):
            context = client.ok("Target.createBrowserContext", {"disposeOnDetach": True})["browserContextId"]
            target = client.ok("Target.createTarget", {"url": self.base + "/cookie", "browserContextId": context})["targetId"]
            tabs.append((context, client.ok("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]))
        (first, one), (second, two) = tabs
        cookie, = client.ok("Network.getCookies", session=one)["cookies"]
        self.assertEqual((cookie["name"], cookie["domain"], cookie["httpOnly"], cookie["session"], cookie["expires"]), ("server", "127.0.0.1", True, True, -1))
        self.assertTrue(client.ok("Network.setCookie", {"name": "mine", "value": "2", "url": self.base + "/"}, one)["success"])
        client.ok("Storage.setCookies", {"browserContextId": second, "cookies": [{"name": "theirs", "value": "3", "domain": "127.0.0.1", "path": "/", "expires": time.time() + 60}]})
        for session, want in ((one, {"server=1", "mine=2"}), (two, {"server=1", "theirs=3"})):
            client.ok("Page.navigate", {"url": self.base + "/two"}, session)
            self.assertEqual(set(self.site.seen[-1][2].split("; ")), want)
        client.ok("Network.deleteCookies", {"name": "server", "url": self.base + "/"}, one)
        self.assertEqual([c["name"] for c in client.ok("Network.getAllCookies", session=one)["cookies"]], ["mine"])
        client.ok("Network.clearBrowserCookies", session=one)
        self.assertEqual(client.ok("Storage.getCookies", {"browserContextId": first})["cookies"], [])
        self.assertEqual(len(client.ok("Storage.getCookies", {"browserContextId": second})["cookies"]), 2)
        self.assertEqual(client.ok("Network.getCookies", {"urls": ["http://other.test/"]}, two)["cookies"], [])
        for bad in ({"name": "a", "value": "b"}, {"name": "a;b", "value": "", "domain": "a.test"}, {"name": "a", "value": "b", "domain": "a.test/x"}):
            self.fails(client, "Storage.setCookies", {"cookies": [{"name": "ok", "value": "1", "domain": "a.test"}, bad]}, None, -32602)
        self.assertNotIn("a.test", json.dumps(client.ok("Storage.getCookies")))

    def test_user_agent_blocking_and_response_body(self):
        client, _, session = self.page()
        client.ok("Network.setUserAgentOverride", {"userAgent": "Test/9"}, session)
        loader = client.ok("Page.navigate", {"url": self.base + "/two"}, session)["loaderId"]
        self.assertEqual(self.site.seen[-1][1], "Test/9")
        self.assertEqual(client.ok("Network.getResponseBody", {"requestId": loader}, session), {"body": PAGES["/two"], "base64Encoded": False})
        self.fails(client, "Network.getResponseBody", {"requestId": "other"}, session)
        self.fails(client, "Emulation.setUserAgentOverride", {"userAgent": "a\r\nX: y"}, session, -32602)
        client.ok("Network.setExtraHTTPHeaders", {"headers": {"X-Test": "yes"}}, session)
        client.ok("Page.navigate", {"url": self.base + "/two"}, session)
        self.assertEqual(self.site.seen[-1][3], "yes")
        for bad in ({"X-Test": 1}, {"X-Test": "a\r\nY: b"}, {"Cookie": "a=b"}):
            self.fails(client, "Network.setExtraHTTPHeaders", {"headers": bad}, session, -32602)
        client.ok("Network.setExtraHTTPHeaders", {"headers": {}}, session)
        client.ok("Page.navigate", {"url": self.base + "/two"}, session)
        self.assertIsNone(self.site.seen[-1][3])
        client.ok("Network.setBlockedURLs", {"urls": ["/on*"]}, session)
        count = len(self.site.seen)
        self.assertIn("BLOCKED", client.ok("Page.navigate", {"url": self.base + "/one"}, session)["errorText"])
        self.assertEqual(len(self.site.seen), count)
        client.ok("Network.setBlockedURLs", {"urls": []}, session)
        self.assertNotIn("errorText", client.ok("Page.navigate", {"url": self.base + "/one"}, session))

    def test_interception(self):
        client, target, session = self.page()
        client.ok("Fetch.enable", {"patterns": [{"urlPattern": "*/two"}]}, session)

        def start(path):
            client.number += 1
            client.raw.sendall(encode(1, json.dumps({"id": client.number, "method": "Page.navigate", "params": {"url": self.base + path}, "sessionId": session}).encode()))
            return client.number, client.until("Fetch.requestPaused")["params"]

        def reply(number):
            while (got := client.receive()).get("id") != number:
                pass
            return got["result"]

        count = len(self.site.seen)
        number, paused = start("/two")
        self.assertEqual((paused["request"]["url"], paused["frameId"], paused["resourceType"]), (self.base + "/two", target, "Document"))
        self.assertEqual(len(self.site.seen), count)
        client.ok("Fetch.fulfillRequest", {"requestId": paused["requestId"], "responseCode": 200, "responseHeaders": [{"name": "Content-Type", "value": "text/html"}],
                                           "body": base64.b64encode(b"<title>Made</title>").decode()}, session)
        self.assertNotIn("errorText", reply(number))
        info = client.ok("Target.getTargetInfo", {"targetId": target})["targetInfo"]
        self.assertEqual((info["title"], info["url"], len(self.site.seen)), ("Made", self.base + "/two", count))
        number, paused = start("/two")
        client.ok("Fetch.failRequest", {"requestId": paused["requestId"], "errorReason": "TimedOut"}, session)
        self.assertEqual(reply(number)["errorText"], "net::ERR_TIMED_OUT")
        self.fails(client, "Fetch.continueRequest", {"requestId": paused["requestId"]}, session, -32602)
        number, paused = start("/two")
        self.fails(client, "Fetch.continueRequest", {"requestId": paused["requestId"], "method": "POST"}, session, -32602)
        client.ok("Fetch.continueRequest", {"requestId": paused["requestId"], "url": self.base + "/one"}, session)
        self.assertNotIn("errorText", reply(number))
        self.assertEqual(client.ok("Target.getTargetInfo", {"targetId": target})["targetInfo"]["title"], "One & 1")
        first, _ = start("/two")
        client.number += 1
        client.raw.sendall(encode(1, json.dumps({"id": client.number, "method": "Page.navigate", "params": {"url": self.base + "/two"}, "sessionId": session}).encode()))
        second = client.number
        self.assertIn("ABORTED", reply(first)["errorText"])
        client.until("Fetch.requestPaused")
        client.ok("Fetch.disable", session=session)
        self.assertNotIn("errorText", reply(second))
        self.assertNotIn("errorText", client.ok("Page.navigate", {"url": self.base + "/two"}, session))

    def test_windows_history_and_screencast(self):
        client, target, session = self.page(self.base + "/paint")
        window = client.ok("Browser.getWindowForTarget", {"targetId": target})
        self.assertEqual((window["bounds"]["width"], window["bounds"]["height"]), (1280, 720))
        client.ok("Browser.setWindowBounds", {"windowId": window["windowId"], "bounds": {"left": 5, "width": 320, "height": 200}})
        self.assertEqual(client.ok("Browser.getWindowBounds", {"windowId": window["windowId"]})["bounds"], {"left": 5, "top": 0, "width": 320, "height": 200, "windowState": "normal"})
        for bad in ({"width": 0}, {"width": 99999}, {"windowState": "minimized"}):
            self.fails(client, "Browser.setWindowBounds", {"windowId": window["windowId"], "bounds": bad}, None, -32602)
        self.fails(client, "Browser.getWindowBounds", {"windowId": 99}, None)
        client.events.clear()
        client.ok("Page.startScreencast", {"format": "png"}, session)
        frame = client.until("Page.screencastFrame")["params"]
        self.assertEqual(decode_png(base64.b64decode(frame["data"]))[:2], (320, 200))
        for path in ("/one", "/two"):  # Both change the page while the first frame is unacknowledged.
            client.ok("Page.navigate", {"url": self.base + path}, session)
        client.ok("Page.getFrameTree", session=session)
        self.assertNotIn("Page.screencastFrame", [e["method"] for e in client.events])
        client.ok("Page.screencastFrameAck", {"sessionId": frame["sessionId"]}, session)
        self.assertEqual(client.until("Page.screencastFrame")["params"]["sessionId"], frame["sessionId"] + 1)
        client.ok("Page.stopScreencast", session=session)
        client.ok("Page.resetNavigationHistory", session=session)
        history = client.ok("Page.getNavigationHistory", session=session)
        self.assertEqual((history["currentIndex"], [e["title"] for e in history["entries"]]), (0, ["Two"]))

    def test_targets_contexts_and_auto_attach(self):
        client = self.connect()
        client.ok("Target.setDiscoverTargets", {"discover": True})
        client.ok("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True})
        context = client.ok("Target.createBrowserContext", {"disposeOnDetach": True})["browserContextId"]
        client.events.clear()
        target = client.ok("Target.createTarget", {"url": self.base + "/one", "browserContextId": context})["targetId"]
        attached = client.until("Target.attachedToTarget")["params"]
        self.assertEqual((attached["targetInfo"]["targetId"], attached["targetInfo"]["browserContextId"]), (target, context))
        self.assertTrue(client.ok("Target.closeTarget", {"targetId": target})["success"])
        self.assertEqual(client.until("Target.detachedFromTarget")["params"]["sessionId"], attached["sessionId"])
        self.assertEqual(client.until("Target.targetDestroyed")["params"]["targetId"], target)
        self.assertIn("error", client.call("Page.enable", session=attached["sessionId"]))
        kept = client.ok("Target.createTarget", {"url": "about:blank", "browserContextId": context})["targetId"]
        client.close()
        deadline = time.monotonic() + 5  # The context goes away with its connection.
        while kept in {row["id"] for row in self.server.json("GET", "/json/list")[1]}:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

    def test_slow_page_does_not_block_other_clients(self):
        slow, _, session = self.page()
        self.site.release.clear()
        self.addCleanup(self.site.release.set)
        slow.raw.sendall(encode(1, json.dumps({"id": 900, "method": "Page.navigate", "params": {"url": self.base + "/slow"}, "sessionId": session}).encode()))
        self.assertTrue(self.connect().ok("Browser.getVersion")["product"])
        self.assertEqual(self.server.request("GET", "/json/list")[0], 200)
        self.site.release.set()
        self.assertNotIn("errorText", slow.receive()["result"])

    def test_slow_read_does_not_block_other_pages(self):
        slow, target, session = self.page(self.base + "/large")
        other, _, view = self.page(self.base + "/one")
        root = slow.ok("DOM.getDocument", {"depth": 0}, session)["root"]["nodeId"]
        params = {"nodeId": root, "selector": SLOW_SELECTOR}
        slow.raw.sendall(encode(1, json.dumps({"id": 900, "method": "DOM.querySelectorAll", "params": params, "sessionId": session}).encode()))
        replies = 0
        while not select.select([slow.raw], [], [], 0)[0]:
            self.assertEqual(other.ok("DOM.getDocument", session=view)["root"]["documentURL"], self.base + "/one")
            self.assertIn(target, {row["id"] for row in self.server.json("GET", "/json/list")[1]})
            replies += 1
        self.assertGreater(replies, 5, "other pages waited for the slow read")
        self.assertEqual(len(slow.receive()["result"]["nodeIds"]), LARGE_ROWS)
        self.assertEqual(slow.ok("DOM.getDocument", session=session)["root"]["nodeId"], root)

    def test_navigation_during_a_read_keeps_the_new_page(self):
        slow, target, session = self.page(self.base + "/large")
        root = slow.ok("DOM.getDocument", {"depth": 0}, session)["root"]["nodeId"]
        params = {"nodeId": root, "selector": SLOW_SELECTOR}
        other = self.connect()
        other_session = other.ok("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        slow.raw.sendall(encode(1, json.dumps({"id": 902, "method": "DOM.querySelectorAll", "params": params, "sessionId": session}).encode()))
        other.ok("Page.navigate", {"url": self.base + "/two"}, other_session)
        reply = slow.receive()
        if "error" not in reply:  # On a busy machine the read can start after the navigation, when its node is gone.
            self.assertEqual(len(reply["result"]["nodeIds"]), LARGE_ROWS)
        self.assertEqual(slow.ok("DOM.getDocument", session=session)["root"]["documentURL"], self.base + "/two")
        self.assertIn("error", slow.call("DOM.querySelector", params, session))

    def test_clients_can_read_one_page_at_once(self):
        first, target, session = self.page(self.base + "/large")
        clients = [(first, session)]
        for _ in range(5):
            client = self.connect()
            clients.append((client, client.ok("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]))
        for client, session in clients:
            client.events.clear()
            client.raw.sendall(encode(1, json.dumps({"id": 901, "method": "DOM.getDocument", "params": {"depth": -1}, "sessionId": session}).encode()))
        replies = [client.receive()["result"] for client, _ in clients]
        self.assertEqual(json.dumps(replies[0]).count('"localName": "li"'), LARGE_ROWS)
        self.assertTrue(all(reply == replies[0] for reply in replies))

    def test_websocket_framing(self):
        client = self.connect()
        client.raw.sendall(encode(1, b'{"id":1,"method":', fin=False) + encode(9, b"hi") + encode(0, b'"Browser.getVersion"}'))
        self.assertEqual(client.frame(), (10, b"hi"))
        self.assertEqual(client.receive()["id"], 1)
        client.raw.sendall(encode(1, b"not json"))
        self.assertEqual(client.receive()["error"]["code"], -32700)
        client.raw.sendall(encode(8, struct.pack(">H", 1000)))
        self.assertEqual(client.frame(), (8, struct.pack(">H", 1000)))
        oversized = b"\x81\xff" + struct.pack(">Q", 1 << 40)
        for bad, code in ((encode(1, b"{}", mask=False), 1002), (encode(0, b"{}"), 1002), (encode(2, b"{}"), 1003), (oversized, 1009)):
            with self.subTest(code=code, bad=bad):
                other = self.connect()
                other.raw.sendall(bad)
                self.assertEqual(other.frame(), (8, struct.pack(">H", code)))
        self.assertEqual(self.server.request("GET", "/devtools/browser")[0], 400)
        self.assertEqual(self.server.request("GET", "/devtools/page/none")[0], 404)


class CdpLiveTests(CdpCase):
    """Remote objects and DOM commands on a page whose scripts run."""

    live = True
    args = ("serve", "--allow-private-network", "--trusted-origin", "SITE")

    def setUp(self):
        self.client, self.target, self.session = self.page(self.base + "/scripted")

    def ok(self, method, params=None):
        return self.client.ok(method, params, self.session)

    def evaluate(self, expression, **params):
        return self.ok("Runtime.evaluate", {"expression": expression, **params})

    def call(self, function, *args, **params):
        return self.ok("Runtime.callFunctionOn", {"functionDeclaration": function, "arguments": list(args), **params})

    def test_scroll_into_view_if_needed(self):
        self.ok("Page.navigate", {"url": self.base + "/scroll"})

        def resize(height):
            self.ok("Emulation.setDeviceMetricsOverride", {"width": 500, "height": height, "deviceScaleFactor": 1, "mobile": False})

        def node(selector):
            return self.node(self.client, self.session, selector)

        def check(y, height):
            metrics = self.ok("Page.getLayoutMetrics")
            pos = self.evaluate("[innerHeight,scrollY,pageYOffset,document.documentElement.scrollTop,"
                                "document.getElementById('box').getBoundingClientRect().top]", returnByValue=True)
            self.assertEqual(pos["result"]["value"], [height, y, y, y, 1500 - y])
            for key in ("layoutViewport", "visualViewport", "cssLayoutViewport", "cssVisualViewport"):
                self.assertEqual((metrics[key]["pageY"], metrics[key]["clientHeight"]), (y, height))
            self.assertEqual(self.ok("DOM.getContentQuads", box)["quads"][0][1], 1500 - y)
            self.assertEqual(self.ok("DOM.getBoxModel", box)["model"]["border"][1], 1500 - y)

        resize(400)
        box = {"nodeId": node("#box")}
        scroll = "DOM.scrollIntoViewIfNeeded"
        check(0, 400)
        self.ok(scroll, box)
        check(1320, 400)
        resize(300)
        self.ok(scroll, box)
        check(1320, 300)
        resize(200)
        self.ok(scroll, box)
        check(1420, 200)
        for bad in (node("#hide"), 999999):
            self.fails(self.client, scroll, {"nodeId": bad}, self.session, -32000)
        self.fails(self.client, scroll, {**box, "rect": {"x": 0}}, self.session, -32602)
        check(1420, 200)
        end = self.ok("DOM.resolveNode", {"nodeId": node("#end")})["object"]["objectId"]
        self.ok(scroll, {"objectId": end})
        check(1940, 200)
        self.ok(scroll, {"objectId": end, "rect": {"x": 0, "y": 900, "width": 5, "height": 5}})
        check(2340, 200)
        resize(900)
        check(1640, 900)
        self.evaluate("scrollTo(0, 1100)")
        check(1100, 900)
        self.ok("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": 10, "y": 410, "deltaX": 0, "deltaY": 30})
        check(1130, 900)
        self.ok(scroll, box)
        check(1130, 900)
        self.ok(scroll, {"backendNodeId": node("#start")})
        check(0, 900)

    def test_results_describe_every_kind_of_value(self):
        for expression, want in (
                ("undefined", {"type": "undefined"}), ("null", {"type": "object", "subtype": "null", "value": None}), ("'a'", {"type": "string", "value": "a"}),
                ("1.5", {"type": "number", "value": 1.5, "description": "1.5"}), ("-0", {"type": "number", "unserializableValue": "-0", "description": "-0"}),
                ("NaN", {"type": "number", "unserializableValue": "NaN", "description": "NaN"}), ("10n", {"type": "bigint", "unserializableValue": "10n", "description": "10n"}),
                ("[1, 2]", {"type": "object", "subtype": "array", "className": "Array", "description": "Array(2)"}), ("new Map([[1, 2]])", {"type": "object", "subtype": "map", "className": "Map", "description": "Map(1)"}),
                ("/a/g", {"type": "object", "subtype": "regexp", "className": "RegExp", "description": "/a/g"}), ("shape", {"type": "object", "className": "Shape", "description": "Shape"}),
                ("document.getElementById('go')", {"type": "object", "subtype": "node", "className": "HTMLButtonElement", "description": "button#go"}),
                ("Promise.resolve(1)", {"type": "object", "subtype": "promise", "className": "Promise", "description": "Promise"}), ("(a) => a", {"type": "function", "className": "Function", "description": "(a) => a"})):
            with self.subTest(expression=expression):
                got = self.evaluate(expression)["result"]
                self.assertEqual("objectId" in got, want["type"] == "function" or "className" in want)
                got.pop("objectId", None)
                self.assertEqual(got, want)
        self.assertEqual(self.evaluate("[1, {a: 2}]", returnByValue=True)["result"]["value"], [1, {"a": 2}])
        self.assertEqual(self.evaluate("Promise.resolve(1n)", returnByValue=True, awaitPromise=True)["result"]["unserializableValue"], "1n")
        rejected = self.evaluate("Promise.reject('why')", awaitPromise=True)["exceptionDetails"]["exception"]
        self.assertEqual((rejected["type"], rejected["value"], rejected["description"]), ("string", "why", "why"))
        self.fails(self.client, "Runtime.evaluate", {"expression": "const a = {}; a.a = a; a", "returnByValue": True}, self.session, -32000)

    def test_calls_take_handles_and_values(self):
        shape = self.evaluate("shape")["result"]["objectId"]
        self.assertEqual(self.call("function (n) { this.size = n; return this.area; }", {"value": 5}, objectId=shape)["result"]["value"], 25)
        self.assertIs(self.call("(a, b) => a === shape && Object.is(b, -0)", {"objectId": shape}, {"unserializableValue": "-0"})["result"]["value"], True)
        self.assertEqual(self.call("async (n) => { await null; return [n]; }", {"value": 4}, awaitPromise=True, returnByValue=True)["result"]["value"], [4])
        self.assertIs(self.call("function () { return this === globalThis; }")["result"]["value"], True)
        thrown = self.call("() => { throw new TypeError('bad'); }")["exceptionDetails"]["exception"]
        self.assertEqual((thrown["subtype"], thrown["className"]), ("error", "TypeError"))
        self.assertTrue(thrown["description"].startswith("TypeError: bad"))
        self.assertEqual(self.ok("Runtime.getExceptionDetails", {"errorObjectId": thrown["objectId"]})["exceptionDetails"]["exception"]["className"], "TypeError")
        self.assertIn("does not evaluate to a function", self.fails(self.client, "Runtime.callFunctionOn", {"functionDeclaration": "1"}, self.session))
        self.assertIn("exceptionDetails", self.call("not code"))
        self.fails(self.client, "Runtime.callFunctionOn", {"functionDeclaration": "() => 1", "objectId": "nope"}, self.session, -32000)

    def test_properties(self):
        shape = self.evaluate("shape")["result"]["objectId"]
        own = self.ok("Runtime.getProperties", {"objectId": shape, "ownProperties": True})
        self.assertEqual([(row["name"], row["value"]["value"], row["isOwn"]) for row in own["result"]], [("size", 3, True)])
        self.assertEqual(own["internalProperties"][0]["name"], "[[Prototype]]")
        every = {row["name"]: row for row in self.ok("Runtime.getProperties", {"objectId": shape})["result"]}
        self.assertEqual((every["area"]["get"]["type"], every["area"]["isOwn"], "toString" in every), ("function", False, True))
        self.assertNotIn("size", [row["name"] for row in self.ok("Runtime.getProperties", {"objectId": shape, "accessorPropertiesOnly": True})["result"]])

    def test_handles_end_with_release_group_and_navigation(self):
        one, two, three = (self.evaluate("({})", objectGroup=group)["result"]["objectId"] for group in ("a", "a", "b"))
        alive = lambda handle: "result" in self.client.call("Runtime.getProperties", {"objectId": handle, "ownProperties": True}, self.session)
        self.ok("Runtime.releaseObject", {"objectId": one})
        self.assertEqual([alive(h) for h in (one, two, three)], [False, True, True])
        self.ok("Runtime.releaseObjectGroup", {"objectGroup": "a"})
        self.assertEqual([alive(h) for h in (two, three)], [False, True])
        self.ok("Page.reload")
        self.assertFalse(alive(three))

    def test_nodes_and_handles_match(self):
        for selector in ("#n", "#last", "body"):  # #last follows markup that parsers read differently.
            with self.subTest(selector=selector):
                handle = self.evaluate(f"document.querySelector('{selector}')")["result"]["objectId"]
                node = self.ok("DOM.requestNode", {"objectId": handle})["nodeId"]
                self.assertEqual(node, self.node(self.client, self.session, selector))
                self.assertEqual(self.ok("DOM.describeNode", {"objectId": handle})["node"]["backendNodeId"], node)
                back = self.ok("DOM.resolveNode", {"backendNodeId": node})["object"]["objectId"]
                self.assertIs(self.call("(a, b) => a === b", {"objectId": handle}, {"objectId": back})["result"]["value"], True)
        root = self.evaluate("document")["result"]["objectId"]
        self.assertEqual(self.ok("DOM.describeNode", {"objectId": root})["node"]["nodeName"], "#document")
        loose = self.evaluate("document.createElement('p')")["result"]["objectId"]
        self.assertIn("not in the document", self.fails(self.client, "DOM.describeNode", {"objectId": loose}, self.session))
        self.fails(self.client, "DOM.describeNode", {"objectId": self.evaluate("shape")["result"]["objectId"]}, self.session)
        box = self.evaluate("document.getElementById('go')")["result"]["objectId"]
        quad, = self.ok("DOM.getContentQuads", {"objectId": box})["quads"]
        rect = self.evaluate("(() => { const r = document.getElementById('go').getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })()", returnByValue=True)["result"]["value"]
        self.assertEqual(quad[:2] + quad[4:6], rect)

    def test_edits_reach_the_page(self):
        node, last = self.node(self.client, self.session, "#n"), self.node(self.client, self.session, "#last")
        self.ok("DOM.setAttributeValue", {"nodeId": node, "name": "data-x", "value": "1"})
        self.assertEqual(self.evaluate("get('n').dataset?.x ?? get('n').getAttribute('data-x')")["result"]["value"], "1")
        self.assertIn("data-x", self.ok("DOM.getAttributes", {"nodeId": node})["attributes"])
        self.assertEqual(self.ok("DOM.getAttributes", {"nodeId": last})["attributes"], ["id", "last"])
        self.ok("DOM.focus", {"nodeId": self.node(self.client, self.session, "#box")})
        self.assertEqual(self.evaluate("seen", returnByValue=True)["result"]["value"], ["focus"])
        self.fails(self.client, "DOM.focus", {"nodeId": node}, self.session, -32000)
        self.ok("DOM.removeNode", {"nodeId": node})
        self.assertIsNone(self.evaluate("get('n')")["result"]["value"])

    def test_page_code_cannot_forge_a_client_error(self):
        done = self.call("() => { throw Object.assign(new Error('mine'), { host: true, failed: 'x' }); }")
        self.assertTrue(done["exceptionDetails"]["exception"]["description"].startswith("Error: mine"))
        self.assertEqual(self.evaluate("({ failed: 'x' })", returnByValue=True)["result"]["value"], {"failed": "x"})

    def go(self, path):
        self.ok("Page.enable")
        self.client.events.clear()
        return self.ok("Page.navigate", {"url": self.base + path})

    def value(self, expression):
        return self.evaluate(expression, returnByValue=True, awaitPromise=True)["result"].get("value")

    def told(self):
        """Every event so far. Events follow the reply to their command, so one more command collects them."""
        self.ok("Page.getFrameTree")
        events = self.client.events[:]
        self.client.events.clear()
        return events

    def test_document_cookies_follow_the_context(self):
        self.ok("Network.clearBrowserCookies")
        self.addCleanup(self.ok, "Network.clearBrowserCookies")
        self.ok("Network.setCookie", {"name": "seed", "value": "1", "url": self.base})
        self.go("/app/start")
        self.assertEqual(self.value("initial"), "seed=1")
        self.assertEqual(self.value("saved"), "local=a=b; seed=1; wide=2")
        self.assertEqual({c["name"]: c["path"] for c in self.ok("Network.getCookies")["cookies"]},
                         {"seed": "/", "local": "/app", "wide": "/"})
        self.ok("Network.deleteCookies", {"name": "seed", "url": self.base})
        self.assertEqual(self.value("document.cookie = 'wide=3; Path=/'; document.cookie"), "local=a=b; wide=3")
        self.go("/two")
        self.assertTrue(self.site.seen[-1][2] == "wide=3")
        self.assertEqual(self.value("document.cookie"), "wide=3")
        self.assertEqual(self.value("document.cookie = 'wide=; Max-Age=0'; document.cookie"), "")
        self.assertEqual(self.ok("Network.getCookies")["cookies"], [])

    def test_document_cookies_respect_protected_entries(self):
        self.ok("Network.clearBrowserCookies")
        self.addCleanup(self.ok, "Network.clearBrowserCookies")
        self.go("/cookie")
        self.go("/two")
        self.ok("Network.setCookie", {"name": "tls", "value": "yes", "domain": "127.0.0.1", "secure": True})
        self.assertEqual(self.value("""for (const row of ['server=changed', 'server=; Max-Age=0',
            'fake=1; hTtPoNlY', 'tls=no', 'new=1; Secure', 'foreign=1; Domain=other.test',
            'old=1; Expires=Thu, 01 Jan 1970 00:00:00 GMT']) document.cookie = row;
            document.cookie"""), "")
        self.assertEqual({c["name"]: c["value"] for c in self.ok("Network.getAllCookies")["cookies"]},
                         {"server": "1", "tls": "yes"})
        self.assertEqual(self.value("""for (let i = 0; i < 80; i++) document.cookie = 'pair' + i + '=v';
            document.cookie.split('; ').length"""), 48)
        rows = self.ok("Network.getAllCookies")["cookies"]
        self.assertEqual(len(rows), 50)
        self.assertTrue(any(c["name"] == "server" and c["httpOnly"] for c in rows))

    def test_console_calls_are_events(self):
        self.evaluate("console.log('early', 1)")
        self.ok("Runtime.enable")
        self.evaluate("console.warn({ a: 1 }); console.assert(true, 'no'); console.assert(false, 'yes')")
        events = self.told()
        calls = [e["params"] for e in events if e["method"] == "Runtime.consoleAPICalled"]
        self.assertEqual([c["type"] for c in calls], ["log", "warning", "assert"])
        self.assertEqual([a["value"] for a in calls[0]["args"]], ["early", 1])
        self.assertEqual(calls[2]["args"][0]["value"], "yes")
        context = next(e["params"]["context"]["id"] for e in events if e["method"] == "Runtime.executionContextCreated")
        self.assertEqual({c["executionContextId"] for c in calls}, {context})
        self.assertEqual(self.ok("Runtime.getProperties", {"objectId": calls[1]["args"][0]["objectId"], "ownProperties": True})["result"][0]["name"], "a")
        self.evaluate("1")
        self.assertEqual(self.told(), [])  # Nothing is told twice.
        self.ok("Runtime.disable")
        self.evaluate("console.log('unheard')")
        self.assertEqual(self.told(), [])

    def console_calls(self):
        return [e["params"] for e in self.told() if e["method"] == "Runtime.consoleAPICalled"]

    def test_console_counts_reset_on_clear_and_discard(self):
        self.ok("Runtime.enable")
        self.evaluate("console.count(); console.count(); console.clear(); console.count()")
        self.assertEqual([c["args"][0]["value"] for c in self.console_calls()],
                         ["default: 1", "default: 2", "console.clear", "default: 1"])
        self.ok("Runtime.discardConsoleEntries")
        self.evaluate("console.count()")
        self.assertEqual([c["args"][0]["value"] for c in self.console_calls()], ["default: 1"])

    def test_console_discard_before_enable(self):
        self.evaluate("console.log('discarded')")
        self.ok("Runtime.discardConsoleEntries")
        self.ok("Runtime.discardConsoleEntries")
        self.evaluate("console.warn('kept')")
        self.ok("Runtime.enable")
        self.assertEqual([c["args"][0]["value"] for c in self.console_calls()], ["kept"])
        self.ok("Runtime.enable")
        self.assertEqual(self.console_calls(), [])

    def test_console_replay_is_per_session(self):
        self.ok("Runtime.enable")
        self.evaluate("console.log('first')")
        first, = self.console_calls()
        self.ok("Runtime.disable")
        self.evaluate("console.log('second')")
        self.assertEqual(self.console_calls(), [])
        other = self.client.ok("Target.attachToTarget", {"targetId": self.target, "flatten": True})["sessionId"]
        for session in (other, self.session):
            self.client.ok("Runtime.enable", session=session)
            events = self.told()
            context = next(e["params"]["context"]["id"] for e in events if e["method"] == "Runtime.executionContextCreated")
            calls = [e for e in events if e["method"] == "Runtime.consoleAPICalled"]
            self.assertEqual([e["params"]["args"][0]["value"] for e in calls], ["first", "second"])
            self.assertEqual(calls[0]["params"]["timestamp"], first["timestamp"])
            self.assertEqual({(e["sessionId"], e["params"]["executionContextId"]) for e in calls}, {(session, context)})

    def test_console_clear_preserves_live_events_and_bindings(self):
        self.ok("Runtime.enable")
        self.ok("Runtime.addBinding", {"name": "tell"})
        self.evaluate("console.log('before'); tell('once'); console.clear(); console.info('after')")
        events = self.told()
        self.assertEqual([e["params"].get("type", e["params"].get("payload")) for e in events
                          if e["method"] in ("Runtime.consoleAPICalled", "Runtime.bindingCalled")], ["log", "once", "clear", "info"])
        self.ok("Runtime.disable")
        self.ok("Runtime.enable")
        replay = self.told()
        self.assertFalse(any(e["method"] == "Runtime.bindingCalled" for e in replay))
        self.assertEqual([e["params"]["args"][0]["value"] for e in replay
                          if e["method"] == "Runtime.consoleAPICalled"], ["console.clear", "after"])

    def test_console_discard_releases_only_console_objects(self):
        self.ok("Runtime.enable")
        other = self.evaluate("({kept: 1})", objectGroup="other")["result"]["objectId"]
        self.evaluate("console.log({a: 1})")
        obj = self.console_calls()[0]["args"][0]["objectId"]
        direct = self.connect(f"/devtools/page/{self.target}")
        direct.ok("Runtime.enable")
        replay = direct.until("Runtime.consoleAPICalled")["params"]["args"][0]["objectId"]
        self.ok("Runtime.disable")
        self.ok("Runtime.getProperties", {"objectId": obj, "ownProperties": True})
        self.ok("Runtime.discardConsoleEntries")
        self.fails(self.client, "Runtime.getProperties", {"objectId": obj}, self.session, -32000)
        self.fails(direct, "Runtime.getProperties", {"objectId": replay}, None, -32000)
        self.ok("Runtime.getProperties", {"objectId": other, "ownProperties": True})
        self.ok("Runtime.enable")
        self.assertEqual(self.console_calls(), [])

    def test_console_buffer_is_bounded_and_page_local(self):
        client, _, session = self.page(self.base + "/scripted")
        client.ok("Runtime.evaluate", {"expression": "console.log('other')"}, session)
        self.evaluate("for (let i = 0; i < 2500; i++) console.log(i)")
        self.ok("Runtime.enable")
        self.assertEqual([c["args"][0]["value"] for c in self.console_calls()], list(range(1500, 2500)))
        self.ok("Runtime.disable")
        self.ok("Runtime.discardConsoleEntries")
        client.ok("Runtime.enable", session=session)
        self.assertEqual([e["params"]["args"][0]["value"] for e in client.events
                          if e["method"] == "Runtime.consoleAPICalled"], ["other"])
        self.evaluate("console.log('before reload')")
        self.ok("Page.reload")
        self.ok("Runtime.enable")
        self.assertEqual(self.console_calls(), [])

    def test_console_live_batch_exceeds_replay_limit(self):
        self.ok("Runtime.enable")
        self.evaluate("for (let i = 0; i < 2500; i++) console.log(i)")
        self.assertEqual([c["args"][0]["value"] for c in self.console_calls()], list(range(2500)))
        self.ok("Runtime.disable")
        self.ok("Runtime.enable")
        self.assertEqual([c["args"][0]["value"] for c in self.console_calls()], list(range(1500, 2500)))

    def test_console_methods_and_empty_arguments(self):
        self.ok("Runtime.enable")
        self.evaluate("console.log(); console.warn(); console.assert(false); console.trace(); console.group();"
                      "console.groupCollapsed('abc'); console.groupEnd(); console.dirxml(3);"
                      "console.count('x'); console.count('x'); console.countReset('x'); console.count('x')")
        self.assertEqual([(c["type"], [a["value"] for a in c["args"]]) for c in self.console_calls()],
                         [("assert", ["console.assert"]), ("trace", ["console.trace"]), ("startGroup", ["console.group"]),
                          ("startGroupCollapsed", ["abc"]), ("endGroup", ["console.groupEnd"]), ("dirxml", [3]),
                          ("count", ["x: 1"]), ("count", ["x: 2"]), ("count", ["x: 1"])])

    def test_console_timers(self):
        self.ok("Runtime.enable")
        self.evaluate("console.time('t'); console.timeLog('t', 2); console.timeEnd('t'); console.timeEnd('t')")
        calls = self.console_calls()
        self.assertEqual([c["type"] for c in calls], ["log", "timeEnd", "warning"])
        self.assertEqual(calls[0]["args"][1]["value"], 2)
        for c in calls[:2]:
            self.assertRegex(c["args"][0]["value"], r"^t: [0-9.]+ ms$")

    def test_bindings_report_their_calls(self):
        self.ok("Runtime.enable")
        for method in ("Runtime.addBinding", "Runtime.removeBinding"):
            self.fails(self.client, method, {"name": ""}, self.session, -32602)
        self.ok("Runtime.addBinding", {"name": "tell"})
        for step in ("now", "after a load"):
            with self.subTest(step=step):
                self.client.events.clear()
                self.evaluate(f"tell({json.dumps(step)})")
                called = self.client.until("Runtime.bindingCalled")["params"]
                self.assertEqual((called["name"], called["payload"]), ("tell", step))
                self.go("/scripted")
        self.assertIn("one string", self.evaluate("tell(1)")["exceptionDetails"]["exception"]["description"])
        self.ok("Runtime.removeBinding", {"name": "tell"})
        self.told()
        self.evaluate("tell('late')")
        self.assertEqual(self.value("typeof tell"), "function")
        self.assertNotIn("Runtime.bindingCalled", [e["method"] for e in self.told()])

    def test_new_document_scripts_run_first(self):
        script = self.ok("Page.addScriptToEvaluateOnNewDocument", {"source": "globalThis.early = document.readyState + typeof globalThis.shape"})["identifier"]
        self.assertEqual(self.value("typeof early"), "undefined")
        self.go("/scripted")
        self.assertEqual(self.value("early"), "loadingundefined")
        self.ok("Page.removeScriptToEvaluateOnNewDocument", {"identifier": script})
        self.go("/scripted")
        self.assertEqual(self.value("typeof early"), "undefined")
        self.assertIn("isolated", self.fails(self.client, "Page.addScriptToEvaluateOnNewDocument", {"source": "1", "worldName": "w"}, self.session))

    def test_emulated_media(self):
        self.evaluate("globalThis.dark = matchMedia('(prefers-color-scheme: dark)'); globalThis.told = []; dark.addEventListener('change', (e) => told.push(e.matches))")
        self.ok("Emulation.setEmulatedMedia", {"media": "print", "features": [{"name": "prefers-color-scheme", "value": "dark"}]})
        self.ok("Emulation.setDeviceMetricsOverride", {"width": 400, "height": 700, "deviceScaleFactor": 1, "mobile": False})
        for query, want in (("(prefers-color-scheme: dark)", True), ("print", True), ("screen", False), ("not screen", True), ("(max-width: 25em) and (orientation: portrait)", True),
                            ("(min-width: 401px)", False), ("screen, (width: 400px)", True), ("print and (min-width: 1px)", True), ("(nonsense)", False), ("not (nonsense)", False), ("", True)):
            with self.subTest(query=query):
                self.assertIs(self.value(f"matchMedia({json.dumps(query)}).matches"), want)
        self.ok("Emulation.setEmulatedMedia", {})
        self.assertEqual(self.value("told"), [True, False])

    def test_script_requests_carry_the_clients_settings(self):
        self.ok("Network.setExtraHTTPHeaders", {"headers": {"X-Test": "yes"}})
        self.ok("Network.setUserAgentOverride", {"userAgent": "custom/2"})
        self.assertEqual(self.value("navigator.userAgent"), "custom/2")
        self.site.seen.clear()
        self.go("/loads")
        self.assertEqual(self.value("fetch('/two').then((r) => r.status)"), 200)
        self.assertEqual([(path, agent, extra) for path, agent, _, extra in self.site.seen], [(path, "custom/2", "yes") for path in ("/loads", "/lib.js", "/two")])
        self.assertEqual(self.value("navigator.userAgent + lib"), "custom/21")
        self.assertIn("cannot be set", self.fails(self.client, "Network.setExtraHTTPHeaders", {"headers": {"Host": "x"}}, self.session, -32602))
        self.ok("Network.setExtraHTTPHeaders", {"headers": {}})
        self.ok("Network.setUserAgentOverride", {"userAgent": ""})
        self.site.seen.clear()
        self.value("fetch('/two').then(() => 1)")
        self.assertEqual(self.site.seen, [("/two", "ichor/0.1.0", None, None)])

    def test_blocked_script_requests(self):
        self.ok("Network.setBlockedURLs", {"urls": ["lib.js"]})
        self.site.seen.clear()
        self.go("/loads")
        self.assertEqual(self.value("[typeof lib, document.readyState]"), ["undefined", "complete"])
        self.assertIn("Failed to fetch", self.evaluate("fetch('/lib.js')", awaitPromise=True)["exceptionDetails"]["exception"]["description"])
        self.assertEqual([seen[0] for seen in self.site.seen], ["/loads"])

    def test_script_requests_are_intercepted(self):
        self.ok("Fetch.enable", {"patterns": [{"urlPattern": "*.js"}]})
        code = base64.b64encode(b"globalThis.lib = 'made'").decode()
        for method, params, want in (("Fetch.fulfillRequest", {"responseCode": 200, "body": code}, "made"), ("Fetch.failRequest", {"errorReason": "Failed"}, None),
                                     ("Fetch.continueRequest", {}, 1), ("Fetch.disable", None, 1)):
            with self.subTest(method=method):
                self.site.seen.clear()
                self.go("/loads")
                events = self.told()
                self.assertNotIn("Page.loadEventFired", [e["method"] for e in events])
                paused, = [e["params"] for e in events if e["method"] == "Fetch.requestPaused"]
                self.assertEqual((paused["request"]["url"], paused["resourceType"], paused["frameId"]), (self.base + "/lib.js", "Script", self.target))
                self.assertEqual([seen[0] for seen in self.site.seen], ["/loads"])
                self.ok(method, None if params is None else {"requestId": paused["requestId"], **params})
                self.client.until("Page.loadEventFired")
                self.assertEqual(self.value("globalThis.lib ?? null"), want)
                self.assertEqual(len(self.site.seen), 2 if want == 1 else 1)
                if params is not None:
                    self.fails(self.client, method, {"requestId": paused["requestId"], **params}, self.session)

    def test_a_continued_request_stays_on_its_origin(self):
        self.ok("Fetch.enable", {"patterns": [{"resourceType": "Fetch"}]})
        self.evaluate("globalThis.got = ''; fetch('/two').then(() => { got = 'loaded'; }, () => { got = 'refused'; })")
        paused = self.client.until("Fetch.requestPaused")["params"]
        self.ok("Fetch.continueRequest", {"requestId": paused["requestId"], "url": "http://127.0.0.1:1/two"})
        self.assertEqual(self.value("got"), "refused")

    def test_touches(self):
        self.evaluate("globalThis.told = []; for (const type of ['touchstart', 'touchmove', 'touchend', 'click']) get('go').addEventListener(type, (e) => told.push([type, e.touches?.length ?? -1, e.changedTouches?.length ?? -1]))")
        rect = self.value("(() => { const r = get('go').getBoundingClientRect(); return [r.x + 2, r.y + 2]; })()")
        point = {"x": rect[0], "y": rect[1]}
        self.ok("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
        self.ok("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        self.assertEqual(self.value("told"), [["touchstart", 1, 1], ["touchend", 0, 1], ["click", -1, -1]])
        self.evaluate("told.length = 0")
        self.ok("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
        self.ok("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": point["x"] + 90, "y": point["y"]}]})
        self.ok("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        self.assertEqual([row[0] for row in self.value("told")], ["touchstart", "touchmove", "touchend"])  # A drag is no tap.
        self.fails(self.client, "Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": []}, self.session, -32602)

    def test_ignored_input(self):
        event = {"type": "keyDown", "key": "a", "text": "a"}
        self.ok("DOM.focus", {"nodeId": self.node(self.client, self.session, "#box")})
        self.ok("Input.setIgnoreInputEvents", {"ignore": True})
        self.ok("Input.dispatchKeyEvent", event)
        self.ok("Input.setIgnoreInputEvents", {"ignore": False})
        self.ok("Input.dispatchKeyEvent", event)
        self.assertEqual(self.evaluate("get('box').value")["result"]["value"], "a")


class PrivateNetworkServerTests(ServerCase):
    args = ("serve",)

    def test_private_pages_are_blocked_by_default(self):
        status, reply = self.server.json("PUT", f"/json/new?{self.base}/one")
        self.assertEqual(status, 500)
        self.assertIn("private network blocked", reply["error"])

    def test_a_taken_port_is_an_error(self):
        done = subprocess.run([BINARY, "serve", "--port", str(self.server.port)], capture_output=True, text=True, timeout=15)
        self.assertEqual(done.returncode, 1)
        self.assertIn("cannot listen", done.stderr)


class ServeFlagsTests(unittest.TestCase):
    def start(self, *args):
        server = Running("serve", *args)
        self.addCleanup(server.stop)
        return server

    def test_ready_file_identifies_the_bound_server(self):
        with tempfile.TemporaryDirectory() as directory:
            ready = pathlib.Path(directory) / "ready"
            target = ready.with_name("other")
            target.write_bytes(b"unchanged")
            ready.symlink_to(target)
            server = self.start("--ready-file", str(ready))
            self.assertEqual(target.read_bytes(), b"unchanged")
            info = json.loads(ready.read_bytes())
            self.assertEqual(info, {"pid": server.process.pid, "host": "127.0.0.1", "port": server.port,
                                    "websocket_path": "/devtools/browser"})
            client = Socket(info["port"], info["websocket_path"])
            self.addCleanup(client.close)
            self.assertIn("product", client.ok("Browser.getVersion"))

    def test_ready_file_errors(self):
        with tempfile.TemporaryDirectory() as directory, socket.create_server(("127.0.0.1", 0)) as busy:
            ready = pathlib.Path(directory) / "private-name"
            for port, path in [(busy.getsockname()[1], ready), (0, ready / "missing")]:
                done = subprocess.run([BINARY, "serve", "--port", str(port), "--ready-file", str(path)],
                                      capture_output=True, timeout=10)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn(b"private-name", done.stdout + done.stderr)
                self.assertNotIn(b"listening", done.stderr)
                self.assertFalse(ready.exists())

    def test_serve_only_and_invalid_values(self):
        for args in [("webdriver", "--max-connections", "1"), ("mcp", "--http", "--ready-file", "unused"),
                     ("serve", "--ready-file"), ("serve", "--max-connections"), ("serve", "--max-connections", "-1"),
                     ("serve", "--max-connections", "private-value"), ("serve", "--max-connections", str(2**64))]:
            with self.subTest(args=args):
                done = subprocess.run([BINARY, args[0], "--port", "0", *args[1:]], capture_output=True, timeout=5)
                self.assertEqual(done.returncode, 2)
                self.assertNotIn(b"private-value", done.stdout + done.stderr)

    def test_limit_counts_only_open_websockets(self):
        server = self.start("--max-connections", "1")
        self.assertEqual(server.request("GET", "/devtools/browser")[0], 400)
        first = Socket(server.port, "/devtools/browser")
        self.addCleanup(first.close)
        self.assertIn(" 101 ", first.head)
        self.assertEqual(server.json("GET", "/json/version")[0], 200)
        self.assertEqual(server.request("GET", "/devtools/browser", headers={"Origin": "null"})[0], 403)
        refused = Socket(server.port, "/devtools/browser")
        self.addCleanup(refused.close)
        self.assertIn(" 503 ", refused.head)
        self.assertTrue(refused.file.read().strip())
        self.assertIn("product", first.ok("Browser.getVersion"))
        first.close()
        deadline = time.monotonic() + 5
        while True:
            next_client = Socket(server.port, "/devtools/browser")
            self.addCleanup(next_client.close)
            if " 101 " in next_client.head:
                break
            next_client.close()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertIn("product", next_client.ok("Browser.getVersion"))

    def test_zero_and_large_limits(self):
        for limit in (0, 65):
            with self.subTest(limit=limit):
                server = self.start("--max-connections", str(limit))
                for _ in range(limit):
                    client = Socket(server.port, "/devtools/browser")
                    self.addCleanup(client.close)
                    self.assertIn(" 101 ", client.head)
                extra = Socket(server.port, "/devtools/browser")
                self.addCleanup(extra.close)
                self.assertIn(" 503 ", extra.head)
                self.assertEqual(server.json("GET", "/json/version")[0], 200)


class DefaultBuildServerTests(unittest.TestCase):
    live = False  # scripts/gate.py runs this on the normal build only.

    def test_trusted_origin_needs_the_v8_build(self):
        args = ["serve", "--port", "0", "--allow-private-network", "--trusted-origin", "http://127.0.0.1:8080"]
        done = subprocess.run([BINARY, *args], capture_output=True, text=True, timeout=15)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("V8 build", done.stderr)


class WebDriverServerTests(ServerCase):
    args = ("webdriver", "--allow-private-network")

    def session(self, capabilities=None):
        status, reply = self.server.json("POST", "/session", {"capabilities": capabilities or {}})
        self.assertEqual(status, 200, reply)
        path = "/session/" + reply["value"]["sessionId"]
        self.addCleanup(self.server.request, "DELETE", path)
        return path

    def value(self, method, path, body=None):
        status, reply = self.server.json(method, path, body)
        self.assertEqual(status, 200, reply)
        return reply["value"]

    def error(self, method, path, body=None):
        status, reply = self.server.json(method, path, body)
        return status, reply["value"]["error"]

    def test_session_lifecycle(self):
        self.assertTrue(self.value("GET", "/status")["ready"])
        path = self.session({"alwaysMatch": {"pageLoadStrategy": "normal", "timeouts": {"pageLoad": 5000}}, "firstMatch": [{"browserName": "other"}, {"browserName": "ichor"}]})
        self.assertEqual(self.value("GET", path + "/timeouts"), {"script": 30000, "pageLoad": 5000, "implicit": 0})
        self.value("POST", path + "/timeouts", {"implicit": 10, "script": None})
        self.assertEqual(self.value("GET", path + "/timeouts"), {"script": None, "pageLoad": 5000, "implicit": 10})
        self.assertEqual(self.error("POST", path + "/timeouts", {"implicit": -1}), (400, "invalid argument"))
        handle = self.value("GET", path + "/window")
        self.assertEqual(self.value("GET", path + "/window/handles"), [handle])
        self.value("DELETE", path)
        self.assertEqual(self.error("GET", path + "/title"), (404, "invalid session id"))
        self.assertEqual(self.error("POST", "/session", {"capabilities": {"alwaysMatch": {"browserName": "chrome"}}}), (500, "session not created"))
        self.assertEqual(self.error("POST", "/session", {}), (400, "invalid argument"))

    def test_navigation(self):
        path = self.session()
        self.value("POST", path + "/url", {"url": self.base + "/one"})
        self.assertEqual(self.value("GET", path + "/title"), "One & 1")
        self.assertIn('<h1 id="top" class="a b">First</h1>', self.value("GET", path + "/source"))
        self.value("POST", path + "/url", {"url": self.base + "/redirect"})
        self.assertEqual(self.value("GET", path + "/url"), self.base + "/two")
        self.value("POST", path + "/back", {})
        self.assertEqual(self.value("GET", path + "/url"), self.base + "/one")
        self.value("POST", path + "/forward", {})
        self.value("POST", path + "/refresh", {})
        self.assertEqual(self.value("GET", path + "/title"), "Two")
        self.assertEqual(self.error("POST", path + "/url", {"url": self.base + "/missing"}), (500, "unknown error"))
        self.assertEqual(self.error("POST", path + "/url", {"url": "nonsense"}), (400, "invalid argument"))
        self.assertEqual(self.value("GET", path + "/title"), "Two")
        self.value("POST", path + "/url", {"url": DATA_URL})
        self.assertEqual(self.value("GET", path + "/title"), "Ichor")

    def test_page_load_timeout(self):
        path = self.session({"alwaysMatch": {"timeouts": {"pageLoad": 1000}}})
        self.site.release.clear()
        self.addCleanup(self.site.release.set)
        self.assertEqual(self.error("POST", path + "/url", {"url": self.base + "/timeout"}), (500, "timeout"))

    def test_elements(self):
        path = self.session()
        self.value("POST", path + "/url", {"url": self.base + "/one"})
        body = self.value("POST", path + "/element", {"using": "tag name", "value": "body"})[ELEMENT]
        self.assertEqual(self.value("GET", f"{path}/element/{body}/text"), "First\nSome bold text\nGo two")
        link = self.value("POST", f"{path}/element/{body}/element", {"using": "link text", "value": "Go two"})[ELEMENT]
        self.assertEqual(self.value("GET", f"{path}/element/{link}/attribute/href"), "/two")
        self.assertEqual(self.value("GET", f"{path}/element/{link}/name"), "a")
        field = self.value("POST", path + "/element", {"using": "css selector", "value": '[value="v"]'})[ELEMENT]
        self.assertEqual(self.value("GET", f"{path}/element/{field}/attribute/disabled"), "true")
        self.assertIsNone(self.value("GET", f"{path}/element/{field}/attribute/checked"))
        self.assertEqual(self.value("POST", path + "/elements", {"using": "css selector", "value": "table"}), [])
        self.assertEqual(self.error("POST", path + "/element", {"using": "css selector", "value": "table"}), (404, "no such element"))
        self.assertEqual(self.error("POST", path + "/element", {"using": "css selector", "value": "a["}), (400, "invalid selector"))
        self.value("POST", path + "/refresh", {})
        self.assertEqual(self.error("GET", f"{path}/element/{link}/text"), (404, "stale element reference"))

    def test_screenshot(self):
        path = self.session()
        self.value("POST", path + "/url", {"url": self.base + "/paint"})
        width, height, pixel = decode_png(base64.b64decode(self.value("GET", path + "/screenshot"), validate=True))
        self.assertEqual((width, height), (1280, 720))
        self.assertEqual([pixel(10, 10), pixel(1279, 719)], [(255, 0, 0), (0, 255, 0)])
        self.assertEqual(self.error("POST", path + "/screenshot", {}), (405, "unknown method"))

    def test_unsupported_commands_are_errors(self):
        path = self.session()
        for method, command in (("POST", "/execute/sync"), ("GET", "/element/x/screenshot"), ("GET", "/cookie"), ("POST", "/element/x/click"), ("POST", "/actions")):
            self.assertEqual(self.error(method, path + command, {} if method == "POST" else None), (500, "unsupported operation"), command)
        self.assertEqual(self.error("GET", path + "/nothing"), (404, "unknown command"))
        self.assertEqual(self.error("GET", "/json/version"), (404, "unknown command"))
        self.assertEqual(self.error("DELETE", path + "/title"), (405, "unknown method"))
        status, raw = self.server.request("POST", path + "/url", "not json")
        self.assertEqual((status, json.loads(raw)["value"]["error"]), (400, "invalid argument"))
        self.assertEqual(self.server.request("GET", "/status", headers={"Host": "evil.test"})[0], 403)
        self.assertEqual(self.server.request("POST", "/session", "{}", {"Origin": "https://evil.test"})[0], 403)


def main():
    if not os.access(BINARY, os.X_OK):
        sys.exit(f"not an executable: {BINARY}")
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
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
