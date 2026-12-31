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
}


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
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
        cls.site.release = threading.Event()
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.site.server_port}"
        cls.addClassCleanup(cls.site.server_close)
        cls.addClassCleanup(cls.site.shutdown)
        cls.server = Running(*cls.args)
        cls.addClassCleanup(cls.server.stop)


class CdpServerTests(ServerCase):
    args = ("serve", "--allow-private-network")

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
        for method in ("Page.printToPDF", "Input.dispatchMouseEvent", "Input.dispatchKeyEvent", "Fetch.enable", "Nope.nope"):
            self.assertEqual(client.call(method, session=session)["error"]["code"], -32601, method)
        for method in ("Page.navigate", "Browser.close"):  # The first needs a page session.
            self.assertEqual(client.call(method)["error"]["code"], -32601, method)
        self.assertEqual(client.call("Page.enable", session="missing")["error"]["code"], -32001)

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


class PrivateNetworkServerTests(ServerCase):
    args = ("serve",)

    def test_private_pages_are_blocked_by_default(self):
        status, reply = self.server.json("PUT", f"/json/new?{self.base}/one")
        self.assertEqual(status, 500)
        self.assertIn("private network blocked", reply["error"])

    def test_trusted_origin_needs_the_v8_build(self):
        args = ["serve", "--port", "0", "--allow-private-network", "--trusted-origin", "http://127.0.0.1:8080"]
        done = subprocess.run([BINARY, *args], capture_output=True, text=True, timeout=15)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("V8 build", done.stderr)

    def test_a_taken_port_is_an_error(self):
        done = subprocess.run([BINARY, "serve", "--port", str(self.server.port)], capture_output=True, text=True, timeout=15)
        self.assertEqual(done.returncode, 1)
        self.assertIn("cannot listen", done.stderr)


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
        self.assertEqual(self.error("POST", path + "/url", {"url": self.base + "/slow"}), (500, "timeout"))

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
